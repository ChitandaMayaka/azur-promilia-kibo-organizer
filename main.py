#!/usr/bin/env python3
"""CLI entry point for Azur Promilia Kibo Auto-Organizer.

Examples:
  # 1. Test vision parser offline on any screenshot
  python main.py test-image path/to/screenshot.jpg

  # 2. Full interactive workflow: Scan -> Plan & Report -> Confirm -> Lock & Semi-Auto Release
  python main.py run

  # 3. Scan only (100% read-only dry-run, produces report.html)
  python main.py scan --max-boxes 2

  # 4. Re-plan after editing config/protected_rules.yaml (no re-scan needed)
  python main.py plan --run-dir runs/<timestamp>

  # 5. Execute a reviewed plan (auto-lock kept + select release, stops before 确认放生)
  python main.py execute --run-dir runs/<timestamp>
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import webbrowser
from pathlib import Path

import cv2

ORGANIZER_ROOT = Path(__file__).resolve().parent
if str(ORGANIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(ORGANIZER_ROOT))

from src.capture import DEFAULT_WINDOW_KEYWORDS, find_game_window
from src.catalog_builder import (
    DEFAULT_CATALOG_OUT,
    DEFAULT_RULES_OUT,
    build_catalog,
    load_catalog,
    load_rules,
    write_default_protected_rules,
    write_shipped_default_rules,
)
from src.executor import SafetyAbortError, execute_plan, scan_all_boxes
from src.input_driver import EmergencyStopError
from src.models import DecisionItem, KiboRecord
from src.paths import get_runs_dir
from src.planner import plan_organization
from src.reporter import format_console_summary, write_html_report
from src.rules_store import load_manual_overrides
from src.vision.parser import KiboBoxParser, imread_unicode

RUNS_DIR = get_runs_dir()


def _latest_run_dir() -> Path:
    if not RUNS_DIR.exists():
        raise FileNotFoundError("尚无历史扫描记录，请先运行 `python main.py scan` 或 `python main.py run`。")
    dirs = sorted([p for p in RUNS_DIR.iterdir() if p.is_dir() and (p / "scan.json").exists()])
    if not dirs:
        raise FileNotFoundError("runs/ 目录下未找到包含 scan.json 的记录。")
    return dirs[-1]


def _load_scan(run_dir: Path) -> tuple[list[KiboRecord], dict[str, str]]:
    with open(run_dir / "scan.json", "r", encoding="utf-8") as f:
        data = json.load(f)
    recs = [KiboRecord.from_dict(r) for r in data["records"]]
    box_hashes = {
        str(b["box_num"]): str(b.get("grid_phash", ""))
        for b in (data.get("boxes") or [])
        if b.get("box_num")
    }
    return recs, box_hashes


def _save_plan(
    run_dir: Path,
    records: list[KiboRecord],
    decisions: list[DecisionItem],
    box_hashes: dict[str, str] | None = None,
    catalog: dict | None = None,
) -> Path:
    plan_path = run_dir / "plan.json"
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "planned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "box_hashes": box_hashes or {},
                "records": [r.to_dict() for r in records],
                "decisions": [d.to_dict() for d in decisions],
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    report_path = write_html_report(records, decisions, run_dir / "report.html", catalog=catalog)
    return report_path


def _load_plan(run_dir: Path) -> tuple[list[KiboRecord], list[DecisionItem], dict[str, str]]:
    with open(run_dir / "plan.json", "r", encoding="utf-8") as f:
        data = json.load(f)
    recs = [KiboRecord.from_dict(r) for r in data["records"]]
    decs = [DecisionItem.from_dict(d) for d in data["decisions"]]
    box_hashes = data.get("box_hashes") or {}
    return recs, decs, box_hashes


def cmd_build_catalog(args: argparse.Namespace) -> None:
    cat = build_catalog()
    write_shipped_default_rules(cat)
    write_default_protected_rules(cat, overwrite=args.rebuild_whitelist)
    print(f"知识库已生成: {DEFAULT_CATALOG_OUT} ({cat['meta']['codex_kibos']} 只图鉴奇波)")
    if args.rebuild_whitelist:
        print(f"默认白名单已重置: {DEFAULT_RULES_OUT}")
    else:
        print(f"白名单配置文件: {DEFAULT_RULES_OUT}（如需重置请加 --rebuild-whitelist）")


def cmd_test_image(args: argparse.Namespace) -> None:
    img_path = Path(args.image)
    frame = imread_unicode(img_path)
    if frame is None:
        raise FileNotFoundError(f"无法读取图片: {img_path}")
    cat = load_catalog()
    parser = KiboBoxParser(cat)
    mode = parser.detect_ui_mode(frame)
    bnum, blabel = parser.parse_box_header(frame)
    occ = [
        (r, c)
        for r in range(5)
        for c in range(6)
        if parser.is_slot_occupied(frame, r, c)
    ]
    rec = parser.parse_detail_panel(
        frame,
        uid=f"B{bnum or '00'}_R{args.row}_C{args.col}",
        box_index=0,
        box_num=bnum,
        box_label=blabel,
        row=args.row,
        col=args.col,
    )
    print(f"图片分辨率 : {frame.shape[1]}x{frame.shape[0]}")
    print(f"界面模式   : {mode} | 箱号: {blabel} (num={bnum}) | 非空槽位: {len(occ)}/30")
    if mode == "release":
        sel_slots = [(r, c) for r, c in occ if parser.is_slot_release_selected(frame, r, c)]
        print(f"放生已选数 : OCR={parser.parse_release_selected_count(frame)}, 视觉格子={len(sel_slots)} {sel_slots}")
    print(f"右侧详情   : id={rec.pet_id} {rec.species_name} (阶{rec.stage}, 稀阶{rec.rare_tier})")
    print(f"  匹配方式 : {rec.matched_by} (conf={rec.species_confidence}, renamed={rec.is_renamed})")
    print(f"  OCR原文  : name='{rec.raw_name_ocr}' | skill='{rec.raw_skill_ocr}'")
    print(f"  总评/等级: {rec.total_score} | Lv.{rec.level} | 已上锁={rec.is_locked}")
    print(f"  稀有状态 : 异色={rec.is_shiny} 星彩={rec.is_starcolor} 闪光={rec.is_flash} 未知徽章={rec.has_unknown_rare_badge} {rec.rare_signals}")
    print(f"  六维资质 : {rec.grade_summary()} (valid={rec.stats_valid})")
    for k, v in rec.stats.items():
        print(f"    - {k:9s}: {v.grade or '?':3s} ({v.raw_value}) [raw='{v.ocr_raw}', conf={v.confidence:.2f}]")
    if rec.parse_warnings:
        print(f"  警告     : {rec.parse_warnings}")


def _run_plan_for_dir(run_dir: Path, open_report: bool = True) -> tuple[list[KiboRecord], list[DecisionItem], Path]:
    cat = load_catalog()
    rules = load_rules()
    records, box_hashes = _load_scan(run_dir)
    overrides = load_manual_overrides(run_dir)
    decisions = plan_organization(records, cat, rules, manual_overrides=overrides)
    report_path = _save_plan(run_dir, records, decisions, box_hashes=box_hashes, catalog=cat)
    print(format_console_summary(records, decisions))
    print(f"可视化审计报告已生成: {report_path}")
    if open_report:
        try:
            webbrowser.open(report_path.as_uri())
        except Exception:
            pass
    return records, decisions, report_path


def cmd_scan(args: argparse.Namespace) -> Path:
    cat = load_catalog()
    parser = KiboBoxParser(cat)
    kws = [args.window_title] if args.window_title else DEFAULT_WINDOW_KEYWORDS
    win = find_game_window(kws)
    ts = time.strftime("%Y%m%d_%H%M%S")
    run_dir = RUNS_DIR / ts
    run_dir.mkdir(parents=True, exist_ok=True)
    scan_all_boxes(
        win,
        parser,
        run_dir,
        max_boxes=args.max_boxes,
        prescan_release=not args.skip_release_prescan,
    )
    _run_plan_for_dir(run_dir, open_report=not args.no_open_report)
    return run_dir


def cmd_plan(args: argparse.Namespace) -> None:
    run_dir = Path(args.run_dir) if args.run_dir else _latest_run_dir()
    _run_plan_for_dir(run_dir, open_report=not args.no_open_report)


def cmd_execute(args: argparse.Namespace) -> None:
    run_dir = Path(args.run_dir) if args.run_dir else _latest_run_dir()
    if not (run_dir / "plan.json").exists():
        _run_plan_for_dir(run_dir, open_report=False)
    records, decisions, box_hashes = _load_plan(run_dir)
    print(format_console_summary(records, decisions))

    # Default: do NOT auto-lock kept Kibos unless --with-lock / --lock-only is explicitly passed
    do_lock = bool(args.with_lock or args.lock_only)
    do_release = not args.lock_only

    if not args.yes:
        ans = input(
            f"\n确认开始执行？（自动上锁={do_lock}, 半自动勾选放生={do_release}，不会自动点确认放生）[y/N]: "
        ).strip().lower()
        if ans not in ("y", "yes"):
            print("已取消执行。")
            return

    cat = load_catalog()
    parser = KiboBoxParser(cat)
    kws = [args.window_title] if args.window_title else DEFAULT_WINDOW_KEYWORDS
    win = find_game_window(kws)
    execute_plan(
        win,
        parser,
        records,
        decisions,
        do_lock=do_lock,
        do_release_select=do_release,
        box_hashes=box_hashes,
    )


def cmd_run(args: argparse.Namespace) -> None:
    run_dir = cmd_scan(args)
    records, decisions, box_hashes = _load_plan(run_dir)

    do_lock = bool(args.with_lock or args.lock_only)
    do_release = not args.lock_only
    action_desc = (
        "自动给保留奇波上锁 + 进入放生模式勾选待放生奇波（停在确认放生前）"
        if (do_lock and do_release)
        else ("仅自动给保留奇波上锁" if do_lock else "进入放生模式勾选待放生奇波（停在确认放生前，不改动保留奇波锁状态）")
    )

    ans = input(f"\n请先在浏览器打开的 report.html 中核对保留/放生清单。\n确认执行「{action_desc}」吗？[y/N]: ").strip().lower()
    if ans not in ("y", "yes"):
        print(f"已取消执行。你可以随时编辑 {DEFAULT_RULES_OUT} 后运行:")
        print(f"  python main.py plan --run-dir \"{run_dir}\"")
        print(f"  python main.py execute --run-dir \"{run_dir}\"")
        return

    cat = load_catalog()
    parser = KiboBoxParser(cat)
    kws = [args.window_title] if args.window_title else DEFAULT_WINDOW_KEYWORDS
    win = find_game_window(kws)
    execute_plan(
        win,
        parser,
        records,
        decisions,
        do_lock=do_lock,
        do_release_select=do_release,
        box_hashes=box_hashes,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="《蓝色星原：旅谣》基于视觉的奇波自动整理脚本")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_bc = sub.add_parser("build-catalog", help="从 kibo_data 重新构建物种知识库与默认白名单")
    sp_bc.add_argument("--rebuild-whitelist", action="store_true", help="强制覆盖重置 config/protected_rules.yaml")
    sp_bc.set_defaults(func=cmd_build_catalog)

    sp_ti = sub.add_parser("test-image", help="离线测试单张游戏截图的视觉识别效果")
    sp_ti.add_argument("image", help="截图文件路径")
    sp_ti.add_argument("--row", type=int, default=0, help="当前选中槽位行号 (0-4)")
    sp_ti.add_argument("--col", type=int, default=0, help="当前选中槽位列号 (0-5)")
    sp_ti.set_defaults(func=cmd_test_image)

    sp_sc = sub.add_parser("scan", help="仅扫描全箱奇波并生成审计报告（只读 Dry-Run，不修改游戏）")
    sp_sc.add_argument("--max-boxes", type=int, default=50, help="最多扫描箱数（默认 50，循环回起点自动停）")
    sp_sc.add_argument("--window-title", default="", help="自定义游戏窗口标题关键字")
    sp_sc.add_argument("--no-open-report", action="store_true", help="不自动在浏览器打开 report.html")
    sp_sc.add_argument("--skip-release-prescan", action="store_true", help="跳过放生模式下的家园/出战状态预扫")
    sp_sc.set_defaults(func=cmd_scan)

    sp_pl = sub.add_parser("plan", help="基于已扫描数据与最新 protected_rules.yaml 重新生成整理方案与报告")
    sp_pl.add_argument("--run-dir", default="", help="扫描目录路径（默认最新一次扫描）")
    sp_pl.add_argument("--no-open-report", action="store_true", help="不自动打开 report.html")
    sp_pl.set_defaults(func=cmd_plan)

    sp_ex = sub.add_parser("execute", help="执行半自动勾选放生（默认不对保留奇波上锁，停在最终【确认放生】前）")
    sp_ex.add_argument("--run-dir", default="", help="扫描目录路径（默认最新一次扫描）")
    sp_ex.add_argument("--window-title", default="", help="自定义游戏窗口标题关键字")
    sp_ex.add_argument("--with-lock", action="store_true", help="同时为保留奇波自动上锁（需配合配置开启）")
    sp_ex.add_argument("--lock-only", action="store_true", help="仅给保留奇波上锁，不进入放生模式")
    sp_ex.add_argument("-y", "--yes", action="store_true", help="跳过终端二次确认提示")
    sp_ex.set_defaults(func=cmd_execute)

    sp_run = sub.add_parser("run", help="一键全流程：全箱扫描 -> 审计报告复核 -> 半自动勾选放生（停在确认放生前）")
    sp_run.add_argument("--max-boxes", type=int, default=50, help="最多扫描箱数")
    sp_run.add_argument("--window-title", default="", help="自定义游戏窗口标题关键字")
    sp_run.add_argument("--no-open-report", action="store_true", help="不自动打开 report.html")
    sp_run.add_argument("--skip-release-prescan", action="store_true", help="跳过放生模式下的家园/出战状态预扫")
    sp_run.add_argument("--with-lock", action="store_true", help="同时为保留奇波自动上锁")
    sp_run.add_argument("--lock-only", action="store_true", help="仅上锁不勾选放生")
    sp_run.set_defaults(func=cmd_run)

    return p


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except EmergencyStopError as e:
        print(f"\n[急停] {e}")
        sys.exit(130)
    except SafetyAbortError as e:
        print(f"\n{e}")
        sys.exit(2)
    except KeyboardInterrupt:
        print("\n[中断] 用户手动中止。")
        sys.exit(130)


if __name__ == "__main__":
    main()
