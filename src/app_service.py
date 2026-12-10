"""UI-agnostic backend service layer for Desktop GUI (pywebview) and HTTP/CLI clients.

Provides a thread-safe, JSON-serializable API covering:
  - Environment & game-window diagnostics + UAC relaunch
  - Strategy presets, live offline rule preview, and editable whitelist CRUD
  - Run history listing, audit detail retrieval, per-Kibo manual overrides, cleanup
  - Asynchronous background scan / execute jobs with live progress, log streaming,
    window hide/restore hooks, and cooperative cancellation
  - Offline single-screenshot vision diagnostics
"""

from __future__ import annotations

import copy
import json
import shutil
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Any, Callable

import cv2

from .capture import (
    DEFAULT_WINDOW_KEYWORDS,
    find_game_window,
    get_window_status,
    is_running_as_admin,
    relaunch_as_admin,
)
from .catalog_builder import load_catalog
from .executor import SafetyAbortError, execute_plan, scan_all_boxes
from .input_driver import EmergencyStopError
from .models import DecisionItem, KiboRecord
from .paths import (
    APP_VERSION,
    get_app_dir,
    get_default_rules_path,
    get_pixel_icons_dir,
    get_runs_dir,
    get_user_rules_path,
    is_frozen,
)
from .planner import plan_organization
from .reporter import summarize_plan, write_html_report
from .rules_store import (
    STRATEGY_PRESETS,
    apply_preset_to_rules,
    build_default_rules_from_catalog,
    detect_active_preset,
    load_effective_rules,
    load_manual_overrides,
    load_yaml_file,
    merge_rules,
    sanitize_rules,
    save_manual_overrides,
    save_user_rules,
)
from .vision.parser import KiboBoxParser, imread_unicode


def _safe_run_dir(run_id: str) -> Path:
    """Resolve `runs/<run_id>` while strictly rejecting path traversal."""
    rid = str(run_id or "").strip()
    if not rid or "/" in rid or "\\" in rid or rid in (".", "..") or ".." in rid:
        raise ValueError(f"非法的扫描记录 ID: {run_id!r}")
    runs_root = get_runs_dir().resolve()
    target = (runs_root / rid).resolve()
    if target.parent != runs_root:
        raise ValueError(f"非法的扫描目录路径: {run_id!r}")
    return target


def _load_scan_file(run_dir: Path) -> tuple[list[KiboRecord], dict[str, str], str]:
    scan_fp = run_dir / "scan.json"
    if not scan_fp.exists():
        raise FileNotFoundError(f"未找到扫描数据文件: {scan_fp}")
    data = json.loads(scan_fp.read_text(encoding="utf-8"))
    records = [KiboRecord.from_dict(r) for r in (data.get("records") or [])]
    box_hashes = {
        str(b["box_num"]): str(b.get("grid_phash", ""))
        for b in (data.get("boxes") or [])
        if b.get("box_num")
    }
    scanned_at = str(data.get("scanned_at") or "")
    return records, box_hashes, scanned_at


def _save_plan_files(
    run_dir: Path,
    records: list[KiboRecord],
    decisions: list[DecisionItem],
    box_hashes: dict[str, str],
    catalog: dict[str, Any],
) -> tuple[Path, Path, str]:
    planned_at = time.strftime("%Y-%m-%d %H:%M:%S")
    plan_fp = run_dir / "plan.json"
    tmp_fp = run_dir / "plan.json.tmp"
    payload = {
        "planned_at": planned_at,
        "box_hashes": box_hashes,
        "records": [r.to_dict() for r in records],
        "decisions": [d.to_dict() for d in decisions],
    }
    tmp_fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_fp.replace(plan_fp)
    report_fp = write_html_report(records, decisions, run_dir / "report.html", catalog=catalog)
    return plan_fp, report_fp, planned_at


class KiboOrganizerService:
    """Thread-safe application service suitable for direct binding to pywebview js_api."""

    def __init__(
        self,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_automation_state: Callable[[bool], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._catalog: dict[str, Any] | None = None
        self._parser: KiboBoxParser | None = None
        self._external_on_event = on_event
        self._on_automation_state = on_automation_state

        # Background job tracking
        self._job_thread: threading.Thread | None = None
        self._cancel_event: threading.Event | None = None
        self._event_seq: int = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=2000)
        self._job: dict[str, Any] = {
            "job_id": 0,
            "kind": "",
            "status": "idle",  # idle | running | done | cancelled | error
            "phase": "",
            "current": 0,
            "total": 0,
            "box_num": "",
            "box_label": "",
            "run_id": "",
            "error": "",
            "result": None,
            "started_at": "",
            "finished_at": "",
        }

    # ---- Lazy loaders ----

    def _get_catalog(self) -> dict[str, Any]:
        with self._lock:
            if self._catalog is None:
                self._catalog = load_catalog()
            return self._catalog

    def _get_parser(self) -> KiboBoxParser:
        with self._lock:
            if self._parser is None:
                self._parser = KiboBoxParser(self._get_catalog())
            return self._parser

    # ---- Environment & Diagnostics ----

    def get_environment_status(self, window_title: str = "") -> dict[str, Any]:
        kws = [window_title] if window_title.strip() else DEFAULT_WINDOW_KEYWORDS
        cat = self._get_catalog()
        rules = load_effective_rules(catalog=cat)
        return {
            "app_version": APP_VERSION,
            "is_frozen": is_frozen(),
            "app_dir": str(get_app_dir()),
            "config_path": str(get_user_rules_path()),
            "runs_dir": str(get_runs_dir()),
            "catalog_codex_count": int((cat.get("meta") or {}).get("codex_kibos") or 0),
            "window": get_window_status(kws),
            "active_preset": detect_active_preset(rules["strategy"]),
            "presets": STRATEGY_PRESETS,
        }

    def relaunch_as_admin(self) -> dict[str, Any]:
        with self._lock:
            if self._job["status"] == "running":
                return {
                    "ok": False,
                    "already_admin": is_running_as_admin(),
                    "launched": False,
                    "error": "当前有任务正在运行，请先等待完成或停止后再重启。",
                }
        if is_running_as_admin():
            return {"ok": True, "already_admin": True, "launched": False}
        ok = relaunch_as_admin()
        return {
            "ok": ok,
            "already_admin": False,
            "launched": ok,
            "error": "" if ok else "管理员提权请求已取消或失败。",
        }

    # ---- Catalog & Rules ----

    def get_catalog_items(self) -> list[dict[str, Any]]:
        """Return lightweight codex Kibo list for visual whitelist search & icons."""
        cat = self._get_catalog()
        wl = cat.get("default_whitelist_groups") or {}
        wl_tag: dict[str, str] = {}
        for grp_key, label in (
            ("mythical", "mythical"),
            ("char_and_story_exclusive", "char_story"),
            ("egg_only_or_uncatchable", "egg_only"),
        ):
            for entry in wl.get(grp_key) or []:
                wl_tag[str(entry.get("name") or "")] = label

        icons_dir = get_pixel_icons_dir()
        items: list[dict[str, Any]] = []
        for k in (cat.get("kibos") or {}).values():
            if not k.get("in_codex"):
                continue
            pid = int(k["id"])
            icon_file = f"tex_icon_pet_{pid}_1.webp"
            has_icon = (icons_dir / icon_file).exists()
            items.append(
                {
                    "pet_id": pid,
                    "iconography_num": int(k.get("iconography_num") or 0),
                    "name": str(k.get("name") or ""),
                    "stage": int(k.get("stage") or 0),
                    "rare_tier": int(k.get("rare_tier") or 0),
                    "evo_group_name": str(k.get("evo_group_name") or ""),
                    "recommended_dims": list(k.get("recommended_dims") or []),
                    "is_catchable": bool(k.get("is_catchable", True)),
                    "default_whitelist_group": wl_tag.get(str(k.get("name") or ""), ""),
                    "pixel_icon": icon_file if has_icon else "",
                }
            )
        items.sort(key=lambda x: (x["iconography_num"], x["stage"], x["pet_id"]))
        return items

    def get_rules(self) -> dict[str, Any]:
        cat = self._get_catalog()
        rules = load_effective_rules(catalog=cat)
        return {
            "rules": rules,
            "active_preset": detect_active_preset(rules["strategy"]),
            "presets": STRATEGY_PRESETS,
            "default_whitelist_groups": cat.get("default_whitelist_groups") or {},
        }

    def update_rules(self, patch: dict[str, Any], save: bool = True) -> dict[str, Any]:
        """Deep-merge strategy/whitelist updates, validate, and optionally persist."""
        cat = self._get_catalog()
        current = load_effective_rules(catalog=cat)
        merged = copy.deepcopy(current)
        if "strategy" in (patch or {}) and isinstance(patch["strategy"], dict):
            merged["strategy"].update(patch["strategy"])
        if "whitelist" in (patch or {}) and isinstance(patch["whitelist"], dict):
            merged["whitelist"].update(patch["whitelist"])
        cleaned = sanitize_rules(merged)
        if save:
            save_user_rules(cleaned)
        return {
            "ok": True,
            "rules": cleaned,
            "active_preset": detect_active_preset(cleaned["strategy"]),
        }

    def apply_strategy_preset(self, preset_id: str, save: bool = True) -> dict[str, Any]:
        cat = self._get_catalog()
        current = load_effective_rules(catalog=cat)
        updated = apply_preset_to_rules(current, preset_id)
        if save:
            save_user_rules(updated)
        return {
            "ok": True,
            "rules": updated,
            "active_preset": detect_active_preset(updated["strategy"]),
        }

    def reset_rules_to_default(self) -> dict[str, Any]:
        cat = self._get_catalog()
        d_raw = load_yaml_file(get_default_rules_path())
        defaults = sanitize_rules(d_raw) if d_raw else build_default_rules_from_catalog(cat)
        save_user_rules(defaults)
        return {
            "ok": True,
            "rules": defaults,
            "active_preset": detect_active_preset(defaults["strategy"]),
        }

    def preview_rules(
        self, candidate_patch: dict[str, Any], run_id: str | None = None
    ) -> dict[str, Any]:
        """Dry-run candidate rules against a scanned warehouse without saving to disk."""
        run_dir = self._resolve_run_dir(run_id)
        records, _, _ = _load_scan_file(run_dir)
        overrides = load_manual_overrides(run_dir)
        cat = self._get_catalog()

        cur_rules = load_effective_rules(catalog=cat)
        cand_rules = copy.deepcopy(cur_rules)
        if "strategy" in (candidate_patch or {}) and isinstance(candidate_patch["strategy"], dict):
            cand_rules["strategy"].update(candidate_patch["strategy"])
        if "whitelist" in (candidate_patch or {}) and isinstance(candidate_patch["whitelist"], dict):
            cand_rules["whitelist"].update(candidate_patch["whitelist"])
        cand_rules = sanitize_rules(cand_rules)

        decs_before = plan_organization(records, cat, cur_rules, manual_overrides=overrides)
        decs_after = plan_organization(records, cat, cand_rules, manual_overrides=overrides)
        sum_before = summarize_plan(records, decs_before)
        sum_after = summarize_plan(records, decs_after)
        delta = {k: sum_after[k] - sum_before.get(k, 0) for k in sum_after}
        return {
            "ok": True,
            "run_id": run_dir.name,
            "active_preset": detect_active_preset(cand_rules["strategy"]),
            "summary_before": sum_before,
            "summary_after": sum_after,
            "delta": delta,
        }

    # ---- Run History, Planning, & Manual Overrides ----

    def _resolve_run_dir(self, run_id: str | None) -> Path:
        if run_id and str(run_id).strip():
            rd = _safe_run_dir(run_id)
            if not (rd / "scan.json").exists():
                raise FileNotFoundError(f"扫描记录 {run_id} 不存在或缺少 scan.json")
            return rd
        runs_root = get_runs_dir()
        if not runs_root.exists():
            raise FileNotFoundError("尚无历史扫描记录，请先执行扫描。")
        dirs = sorted([p for p in runs_root.iterdir() if p.is_dir() and (p / "scan.json").exists()])
        if not dirs:
            raise FileNotFoundError("runs/ 目录下暂无有效扫描记录。")
        return dirs[-1]

    def list_runs(self) -> list[dict[str, Any]]:
        runs_root = get_runs_dir()
        if not runs_root.exists():
            return []
        out: list[dict[str, Any]] = []
        for p in sorted(runs_root.iterdir(), key=lambda x: x.name, reverse=True):
            if not (p.is_dir() and (p / "scan.json").exists()):
                continue
            try:
                scan_meta = json.loads((p / "scan.json").read_text(encoding="utf-8"))
                count = int(scan_meta.get("count") or len(scan_meta.get("records") or []))
                scanned_at = str(scan_meta.get("scanned_at") or "")
            except Exception:
                continue

            planned_at = ""
            summary: dict[str, int] | None = None
            plan_fp = p / "plan.json"
            if plan_fp.exists():
                try:
                    pdata = json.loads(plan_fp.read_text(encoding="utf-8"))
                    planned_at = str(pdata.get("planned_at") or "")
                    recs = [KiboRecord.from_dict(r) for r in (pdata.get("records") or [])]
                    decs = [DecisionItem.from_dict(d) for d in (pdata.get("decisions") or [])]
                    summary = summarize_plan(recs, decs)
                except Exception:
                    summary = None

            overrides = load_manual_overrides(p)
            out.append(
                {
                    "run_id": p.name,
                    "scanned_at": scanned_at,
                    "planned_at": planned_at,
                    "count": count,
                    "summary": summary,
                    "override_count": len(overrides),
                    "has_report": (p / "report.html").exists(),
                    "report_path": str(p / "report.html"),
                }
            )
        return out

    def replan_run(self, run_id: str | None = None) -> dict[str, Any]:
        run_dir = self._resolve_run_dir(run_id)
        records, box_hashes, scanned_at = _load_scan_file(run_dir)
        overrides = load_manual_overrides(run_dir)
        cat = self._get_catalog()
        rules = load_effective_rules(catalog=cat)
        decisions = plan_organization(records, cat, rules, manual_overrides=overrides)
        _, report_fp, planned_at = _save_plan_files(run_dir, records, decisions, box_hashes, cat)
        return {
            "ok": True,
            "run_id": run_dir.name,
            "scanned_at": scanned_at,
            "planned_at": planned_at,
            "report_path": str(report_fp),
            "summary": summarize_plan(records, decisions),
            "overrides": overrides,
            "decisions": [d.to_dict() for d in decisions],
        }

    def get_run_detail(self, run_id: str | None = None) -> dict[str, Any]:
        run_dir = self._resolve_run_dir(run_id)
        records, box_hashes, scanned_at = _load_scan_file(run_dir)
        overrides = load_manual_overrides(run_dir)
        cat = self._get_catalog()
        plan_fp = run_dir / "plan.json"

        if plan_fp.exists():
            pdata = json.loads(plan_fp.read_text(encoding="utf-8"))
            planned_at = str(pdata.get("planned_at") or "")
            decisions = [DecisionItem.from_dict(d) for d in (pdata.get("decisions") or [])]
            if len(decisions) != len(records):
                res = self.replan_run(run_dir.name)
                decisions = [DecisionItem.from_dict(d) for d in res["decisions"]]
                planned_at = res["planned_at"]
        else:
            res = self.replan_run(run_dir.name)
            decisions = [DecisionItem.from_dict(d) for d in res["decisions"]]
            planned_at = res["planned_at"]

        kibo_meta = cat.get("kibos") or {}
        rec_dims_map: dict[str, list[str]] = {}
        for r in records:
            if r.pet_id is not None and str(r.pet_id) not in rec_dims_map:
                rec_dims_map[str(r.pet_id)] = list((kibo_meta.get(str(r.pet_id)) or {}).get("recommended_dims") or [])

        return {
            "ok": True,
            "run_id": run_dir.name,
            "run_dir": str(run_dir),
            "report_path": str(run_dir / "report.html"),
            "scanned_at": scanned_at,
            "planned_at": planned_at,
            "summary": summarize_plan(records, decisions),
            "overrides": overrides,
            "box_hashes": box_hashes,
            "recommended_dims_by_pid": rec_dims_map,
            "records": [r.to_dict() for r in records],
            "decisions": [d.to_dict() for d in decisions],
        }

    def set_manual_override(
        self, run_id: str, uid: str, action: str | None
    ) -> dict[str, Any]:
        """Set or clear a per-Kibo manual override ('KEEP', 'RELEASE', or '' to clear)."""
        run_dir = self._resolve_run_dir(run_id)
        records, box_hashes, scanned_at = _load_scan_file(run_dir)
        rec_by_uid = {r.uid: r for r in records}
        if uid not in rec_by_uid:
            raise ValueError(f"扫描记录 {run_dir.name} 中不存在奇波 UID: {uid}")

        cat = self._get_catalog()
        rules = load_effective_rules(catalog=cat)
        overrides = load_manual_overrides(run_dir)
        act = str(action or "").strip().upper()

        if act == "":
            overrides.pop(uid, None)
        elif act == "KEEP":
            overrides[uid] = "KEEP"
        elif act == "RELEASE":
            # Verify Rule 1 hard protection before accepting a manual RELEASE override
            base_decs = {d.uid: d for d in plan_organization(records, cat, rules)}
            base_d = base_decs[uid]
            rec = rec_by_uid[uid]
            if (
                rec.is_rare_variant
                or rec.is_locked
                or rec.is_deployed
                or base_d.category in ("RARE", "WHITELIST", "DEPLOYED", "LOCKED", "SKIP_BOX", "REVIEW")
            ):
                return {
                    "ok": False,
                    "error": f"{uid} ({rec.species_name}) 属于强制保护/复核类别（{base_d.category}），禁止手动强制放生！",
                }
            overrides[uid] = "RELEASE"
        else:
            raise ValueError(f"不支持的手动覆盖动作: {action!r}")

        save_manual_overrides(run_dir, overrides)
        decisions = plan_organization(records, cat, rules, manual_overrides=overrides)
        _, report_fp, planned_at = _save_plan_files(run_dir, records, decisions, box_hashes, cat)
        dec_map = {d.uid: d.to_dict() for d in decisions}
        return {
            "ok": True,
            "run_id": run_dir.name,
            "uid": uid,
            "planned_at": planned_at,
            "report_path": str(report_fp),
            "decision": dec_map[uid],
            "summary": summarize_plan(records, decisions),
            "overrides": overrides,
        }

    def delete_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            if self._job["status"] == "running" and self._job.get("run_id") == run_id:
                return {"ok": False, "error": "该记录正在执行任务中，无法删除。"}
        target = _safe_run_dir(run_id)
        if not target.exists():
            return {"ok": False, "error": f"记录 {run_id} 不存在。"}
        shutil.rmtree(target)
        return {"ok": True, "deleted": run_id}

    # ---- Offline Single-Image Diagnostic ----

    def test_single_image(self, image_path: str, row: int = 0, col: int = 0) -> dict[str, Any]:
        fp = Path(image_path)
        if not fp.exists():
            return {"ok": False, "error": f"图片文件不存在: {image_path}"}
        frame = imread_unicode(fp)
        if frame is None:
            return {"ok": False, "error": f"无法解码图片文件: {image_path}"}
        parser = self._get_parser()
        mode = parser.detect_ui_mode(frame)
        bnum, blabel = parser.parse_box_header(frame)
        occ = [
            [r, c]
            for r in range(5)
            for c in range(6)
            if parser.is_slot_occupied(frame, r, c)
        ]
        rec = parser.parse_detail_panel(
            frame,
            uid=f"B{bnum or '00'}_R{row}_C{col}",
            box_index=0,
            box_num=bnum,
            box_label=blabel,
            row=row,
            col=col,
        )
        res: dict[str, Any] = {
            "ok": True,
            "width": int(frame.shape[1]),
            "height": int(frame.shape[0]),
            "mode": mode,
            "box_num": bnum,
            "box_label": blabel,
            "occupied_count": len(occ),
            "record": rec.to_dict(),
        }
        if mode == "release":
            sel_slots = [[r, c] for r, c in occ if parser.is_slot_release_selected(frame, r, c)]
            banners = {
                f"R{r+1}C{c+1}": st
                for r, c in occ
                if (st := parser.detect_release_status_banner(frame, r, c))
            }
            res["release_selected_ocr"] = parser.parse_release_selected_count(frame)
            res["release_selected_slots"] = sel_slots
            res["release_status_banners"] = banners
        return res

    # ---- Background Automation Jobs (Scan / Execute) ----

    def _record_event(self, ev: dict[str, Any]) -> None:
        with self._lock:
            self._event_seq += 1
            entry = dict(ev)
            entry["seq"] = self._event_seq
            self._events.append(entry)
            if entry.get("phase"):
                self._job["phase"] = entry["phase"]
            if "current" in entry:
                self._job["current"] = int(entry["current"])
            if "total" in entry:
                self._job["total"] = int(entry["total"])
            elif "scanned_count" in entry:
                self._job["current"] = int(entry["scanned_count"])
            if entry.get("box_num"):
                self._job["box_num"] = str(entry["box_num"])
            if entry.get("box_label"):
                self._job["box_label"] = str(entry["box_label"])
        if self._external_on_event is not None:
            try:
                self._external_on_event(entry)
            except Exception:
                pass

    def _notify_automation_state(self, active: bool) -> None:
        if self._on_automation_state is not None:
            try:
                self._on_automation_state(active)
            except Exception:
                pass

    def _start_job_locked(self, kind: str, run_id: str) -> tuple[int, threading.Event]:
        if self._job["status"] == "running":
            raise RuntimeError("当前已有任务正在运行，请等待完成或先点击停止。")
        cancel_ev = threading.Event()
        self._cancel_event = cancel_ev
        job_id = int(self._job["job_id"]) + 1
        self._job = {
            "job_id": job_id,
            "kind": kind,
            "status": "running",
            "phase": "starting",
            "current": 0,
            "total": 0,
            "box_num": "",
            "box_label": "",
            "run_id": run_id,
            "error": "",
            "result": None,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "",
        }
        return job_id, cancel_ev

    def start_scan(
        self,
        max_boxes: int = 50,
        prescan_release: bool = True,
        window_title: str = "",
    ) -> dict[str, Any]:
        run_id = time.strftime("%Y%m%d_%H%M%S")
        with self._lock:
            try:
                job_id, cancel_ev = self._start_job_locked("scan", run_id)
            except RuntimeError as exc:
                return {"ok": False, "error": str(exc)}

        def _worker() -> None:
            self._notify_automation_state(True)
            try:
                cat = self._get_catalog()
                parser = self._get_parser()
                kws = [window_title] if window_title.strip() else DEFAULT_WINDOW_KEYWORDS
                win = find_game_window(kws)
                run_dir = get_runs_dir() / run_id
                run_dir.mkdir(parents=True, exist_ok=True)
                scan_all_boxes(
                    win,
                    parser,
                    run_dir,
                    max_boxes=max(1, int(max_boxes)),
                    prescan_release=bool(prescan_release),
                    on_event=self._record_event,
                    cancel_event=cancel_ev,
                )
                plan_res = self.replan_run(run_id)
                with self._lock:
                    self._job["status"] = "done"
                    self._job["phase"] = "done"
                    self._job["result"] = {
                        "run_id": run_id,
                        "summary": plan_res["summary"],
                        "report_path": plan_res["report_path"],
                    }
                    self._job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            except EmergencyStopError as exc:
                self._record_event({"ts": time.strftime("%H:%M:%S"), "phase": "cancelled", "level": "warn", "message": str(exc)})
                with self._lock:
                    self._job["status"] = "cancelled"
                    self._job["error"] = str(exc)
                    self._job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            except Exception as exc:
                self._record_event({"ts": time.strftime("%H:%M:%S"), "phase": "error", "level": "error", "message": str(exc)})
                with self._lock:
                    self._job["status"] = "error"
                    self._job["error"] = str(exc)
                    self._job["traceback"] = traceback.format_exc()
                    self._job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            finally:
                self._notify_automation_state(False)

        t = threading.Thread(target=_worker, name=f"kibo-scan-{job_id}", daemon=True)
        self._job_thread = t
        t.start()
        return {"ok": True, "job_id": job_id, "run_id": run_id}

    def start_execute(
        self,
        run_id: str | None = None,
        do_lock: bool = False,
        do_release: bool = True,
        window_title: str = "",
    ) -> dict[str, Any]:
        try:
            run_dir = self._resolve_run_dir(run_id)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        with self._lock:
            try:
                job_id, cancel_ev = self._start_job_locked("execute", run_dir.name)
            except RuntimeError as exc:
                return {"ok": False, "error": str(exc)}

        def _worker() -> None:
            self._notify_automation_state(True)
            try:
                # Re-plan right before execute to ensure latest rules & overrides are reflected
                self.replan_run(run_dir.name)
                pdata = json.loads((run_dir / "plan.json").read_text(encoding="utf-8"))
                records = [KiboRecord.from_dict(r) for r in pdata["records"]]
                decisions = [DecisionItem.from_dict(d) for d in pdata["decisions"]]
                box_hashes = pdata.get("box_hashes") or {}

                parser = self._get_parser()
                kws = [window_title] if window_title.strip() else DEFAULT_WINDOW_KEYWORDS
                win = find_game_window(kws)
                stats = execute_plan(
                    win,
                    parser,
                    records,
                    decisions,
                    do_lock=bool(do_lock),
                    do_release_select=bool(do_release),
                    box_hashes=box_hashes,
                    on_event=self._record_event,
                    cancel_event=cancel_ev,
                )
                with self._lock:
                    self._job["status"] = "done"
                    self._job["phase"] = "done"
                    self._job["result"] = {"run_id": run_dir.name, "stats": stats}
                    self._job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            except (EmergencyStopError, SafetyAbortError) as exc:
                st = "cancelled" if isinstance(exc, EmergencyStopError) else "error"
                self._record_event({"ts": time.strftime("%H:%M:%S"), "phase": st, "level": "error", "message": str(exc)})
                with self._lock:
                    self._job["status"] = st
                    self._job["error"] = str(exc)
                    self._job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            except Exception as exc:
                self._record_event({"ts": time.strftime("%H:%M:%S"), "phase": "error", "level": "error", "message": str(exc)})
                with self._lock:
                    self._job["status"] = "error"
                    self._job["error"] = str(exc)
                    self._job["traceback"] = traceback.format_exc()
                    self._job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            finally:
                self._notify_automation_state(False)

        t = threading.Thread(target=_worker, name=f"kibo-exec-{job_id}", daemon=True)
        self._job_thread = t
        t.start()
        return {"ok": True, "job_id": job_id, "run_id": run_dir.name}

    def get_job_status(self, since_seq: int = 0) -> dict[str, Any]:
        with self._lock:
            new_events = [e for e in self._events if e["seq"] > int(since_seq)]
            return {
                "job": copy.deepcopy(self._job),
                "events": new_events,
                "next_seq": self._event_seq,
            }

    def cancel_job(self) -> dict[str, Any]:
        with self._lock:
            if self._job["status"] != "running" or self._cancel_event is None:
                return {"ok": False, "message": "当前没有运行中的任务。"}
            self._cancel_event.set()
            return {"ok": True, "message": "已发送停止信号，正在安全中止..."}
