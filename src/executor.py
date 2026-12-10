"""Live scanner and two-phase safe executor (Auto-Lock + Semi-Auto Release Selection).

Safety Guarantees:
  1. Scan phase is 100% read-only (only clicks slots to view detail panel and presses D to flip boxes).
  2. Execution Phase A locks ALL kept/protected/best/Top-3 Kibos FIRST (normal mode) with live verification.
  3. Execution Phase B enters Release mode, verifies EVERY target BOTH before clicking (sprite pHash,
     no lock icon, no deployed bubble) AND after clicking (live right-panel total_score match,
     unlocked, ZERO rare badges/shiny DNA). If ANY live check fails, it immediately unselects and aborts!
  4. NEVER clicks the final yellow "确认放生" button — stops for final user inspection and manual click!
"""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from .capture import ScreenCapturer, WindowRect, focus_window, is_running_as_admin
from .input_driver import EmergencyStopError, InputDriver
from .models import DecisionItem, KiboRecord
from .vision.parser import KiboBoxParser, compute_phash, imwrite_unicode, phash_distance


class SafetyAbortError(RuntimeError):
    """Raised when live double-check verification detects any unexpected mismatch."""


EventCallback = Callable[[dict[str, Any]], None]


def _emit(
    on_event: EventCallback | None,
    message: str,
    *,
    phase: str = "",
    level: str = "info",
    print_stdout: bool = True,
    **fields: Any,
) -> None:
    """Print CLI line and optionally notify GUI listener with structured progress data."""
    if print_stdout:
        print(message)
    if on_event is not None:
        payload: dict[str, Any] = {
            "ts": time.strftime("%H:%M:%S"),
            "phase": phase,
            "level": level,
            "message": message.strip(),
        }
        payload.update(fields)
        try:
            on_event(payload)
        except Exception:
            pass


def _grid_roi_fn(parser: KiboBoxParser):
    return lambda frame: parser.crop_norm(frame, [0.04, 0.08, 0.56, 0.85])


def _detail_roi_fn(parser: KiboBoxParser):
    return lambda frame: parser.crop_norm(frame, [0.60, 0.07, 0.96, 0.82])


def _box_header_roi_fn(parser: KiboBoxParser):
    return lambda frame: parser.crop_norm(frame, parser.layout["page_regions"]["box_title"])


def _switch_box(
    cap: ScreenCapturer,
    drv: InputDriver,
    parser: KiboBoxParser,
    direction: str = "next",
) -> tuple[np.ndarray, bool]:
    """Flip to the next or previous box (clicking arrow, fallback to 'd'/'a' key)."""
    before = cap.grab()
    before_grid = _grid_roi_fn(parser)(before)
    pt_key = "next_box_arrow" if direction == "next" else "prev_box_arrow"
    key = "d" if direction == "next" else "a"
    ax, ay = parser.layout["points"][pt_key]
    drv.click_norm(cap.win, ax, ay, post_delay=0.08)
    frame, changed = cap.wait_changed_then_stable(
        before_grid,
        _grid_roi_fn(parser),
        change_timeout=0.65,
        min_change=4.5,
        stable_timeout=0.45,
    )
    if not changed:
        drv.press_key(key, post_delay=0.10)
        frame, changed = cap.wait_changed_then_stable(
            before_grid,
            _grid_roi_fn(parser),
            change_timeout=0.65,
            min_change=4.5,
            stable_timeout=0.45,
        )
    return frame, changed


def _switch_next_box(
    cap: ScreenCapturer,
    drv: InputDriver,
    parser: KiboBoxParser,
) -> tuple[np.ndarray, bool]:
    return _switch_box(cap, drv, parser, direction="next")


def _navigate_to_box(
    cap: ScreenCapturer,
    drv: InputDriver,
    parser: KiboBoxParser,
    target_box_num: str,
    expected_grid_phash: str = "",
    max_hops: int = 40,
) -> np.ndarray:
    """Flip boxes until current box matches target_box_num (and expected_grid_phash if known)."""
    def _is_target(frm: np.ndarray) -> tuple[bool, str, str]:
        c_num, c_lbl = parser.parse_box_header(frm)
        if expected_grid_phash:
            c_hash = compute_phash(_grid_roi_fn(parser)(frm))
            dist = phash_distance(c_hash, expected_grid_phash)
            # Direct grid visual match works even if box_num OCR misreads (e.g. 20 -> 19)
            if dist <= 12:
                return True, c_num, c_lbl
            # If box_num matches AND grid is reasonably close (allowing minor selection glow diff)
            if c_num == target_box_num and dist <= 20:
                return True, c_num, c_lbl
            return False, c_num, c_lbl
        return (c_num == target_box_num), c_num, c_lbl

    frame = cap.wait_stable(timeout=0.5)
    ok, cur_num, cur_label = _is_target(frame)
    if ok:
        return frame

    for _ in range(max_hops):
        frame, changed = _switch_next_box(cap, drv, parser)
        ok, cur_num, cur_label = _is_target(frame)
        if ok:
            return frame
        if not changed:
            break
    raise SafetyAbortError(
        f"无法翻页定位到目标箱号 [{target_box_num}]（当前停留在 {cur_num or cur_label}），已中止操作。"
    )


def _check_window_ready(win: WindowRect) -> None:
    ar = win.aspect_ratio
    if abs(ar - (16.0 / 9.0)) > 0.08:
        print(
            f"[警告] 检测到游戏窗口宽高比为 {win.width}x{win.height} ({ar:.3f})，"
            "与标准 16:9 (1.778) 差异较大，建议切换为 16:9 窗口模式以确保坐标精准！"
        )
    if not is_running_as_admin():
        print("[提示] 当前终端非管理员权限；如游戏以管理员权限运行导致点击无响应，请使用管理员权限终端重启脚本。")


def _prescan_release_statuses(
    cap: ScreenCapturer,
    drv: InputDriver,
    parser: KiboBoxParser,
    max_boxes: int = 50,
    on_event: EventCallback | None = None,
) -> dict[tuple[str, int, int], str]:
    """Fast read-only pre-scan in Release Mode (~0.4s/box, 0 clicks on Kibos!).

    Detects all '家园中' / '出战中' / '编队中' bottom status banners (which are ONLY
    visible in Release Mode) and top-right character bubbles across all boxes,
    then exits cleanly back to Normal Mode on the exact starting box.
    """
    _emit(
        on_event,
        "\n[预扫-放生模式] 正在进入放生界面快速预扫全部箱子的【家园中/出战中】状态（不点击任何奇波）...",
        phase="prescan",
    )
    rx, ry = parser.layout["points"]["release_mode_btn"]
    drv.click_norm(cap.win, rx, ry, post_delay=0.25)
    frame = cap.wait_stable(timeout=0.6)
    if parser.detect_ui_mode(frame) != "release":
        _emit(
            on_event,
            "  [警告] 未能进入放生模式，将跳过家园/出战状态预扫，直接进行普通扫描。",
            phase="prescan",
            level="warn",
        )
        return {}

    status_map: dict[tuple[str, int, int], str] = {}
    start_num, start_label = parser.parse_box_header(frame)
    start_grid_hash = compute_phash(_grid_roi_fn(parser)(frame))
    seen_box_nums: set[str] = set()
    prev_box_num = ""
    wrapped_back = False
    hops_done = 0

    try:
        for box_idx in range(max_boxes):
            box_num, box_label = parser.parse_box_header(frame)
            if not box_num:
                box_num = f"{box_idx + 1:02d}"
            cur_grid_hash = compute_phash(_grid_roi_fn(parser)(frame))

            if box_idx > 0 and (
                phash_distance(cur_grid_hash, start_grid_hash) <= 8
                or (box_num == start_num and phash_distance(cur_grid_hash, start_grid_hash) <= 12)
            ):
                wrapped_back = True
                break

            if box_num in seen_box_nums:
                drv.sleep(0.20)
                frame = cap.wait_stable(timeout=0.35)
                retry_num, retry_label = parser.parse_box_header(frame)
                if retry_num and retry_num not in seen_box_nums:
                    box_num, box_label = retry_num, retry_label
                else:
                    next_int = int(prev_box_num) + 1 if prev_box_num.isdigit() else (box_idx + 1)
                    while f"{next_int:02d}" in seen_box_nums:
                        next_int += 1
                    box_num = f"{next_int:02d}"

            seen_box_nums.add(box_num)
            prev_box_num = box_num

            sx_n, sy_n = parser.layout["points"]["safe_neutral_hover"]
            drv.move_norm(cap.win, sx_n, sy_n)
            drv.sleep(0.04)
            page = cap.grab()

            found_here: list[str] = []
            for r in range(parser.layout["grid"]["rows"]):
                for c in range(parser.layout["grid"]["cols"]):
                    st = parser.detect_release_status_banner(page, r, c)
                    if not st and parser.is_slot_deployed(page, r, c):
                        st = "角色出战气泡"
                    if st:
                        status_map[(box_num, r, c)] = st
                        found_here.append(f"R{r+1}C{c+1}:{st}")

            if found_here:
                _emit(
                    on_event,
                    f"  [预扫] 箱 {box_label or box_num}: 发现 {len(found_here)} 只 ({', '.join(found_here)})",
                    phase="prescan",
                    box_num=box_num,
                    box_label=box_label,
                    box_index=box_idx + 1,
                )
            else:
                _emit(
                    on_event,
                    f"  [预扫] 箱 {box_label or box_num}: 0 只",
                    phase="prescan",
                    box_num=box_num,
                    box_label=box_label,
                    box_index=box_idx + 1,
                )

            if box_idx + 1 >= max_boxes:
                break
            frame, changed = _switch_next_box(cap, drv, parser)
            if not changed:
                break
            hops_done += 1

        # If --max-boxes stopped early before wrapping back to start box, flip back so normal scan starts on Box 01!
        if not wrapped_back and hops_done > 0:
            for _ in range(hops_done):
                _switch_box(cap, drv, parser, direction="prev")
    finally:
        # Always exit Release Mode back to Normal Mode cleanly!
        ex, ey = parser.layout["points"]["exit_release_btn"]
        drv.click_norm(cap.win, ex, ey, post_delay=0.25)
        after_exit = cap.wait_stable(timeout=0.6)
        if parser.detect_ui_mode(after_exit) != "normal":
            # Retry once
            drv.click_norm(cap.win, ex, ey, post_delay=0.30)
            cap.wait_stable(timeout=0.6)

    _emit(
        on_event,
        f"[预扫-放生模式] 完成！共识别 {len(status_map)} 只家园中/出战中奇波，已返回普通模式开始全量扫描。",
        phase="prescan",
        found_total=len(status_map),
    )
    return status_map


def scan_all_boxes(
    win: WindowRect,
    parser: KiboBoxParser,
    run_dir: Path,
    max_boxes: int = 50,
    prescan_release: bool = True,
    on_event: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[KiboRecord]:
    """Scan all boxes in 奇波小屋 (read-only) and save thumbnails + scan.json."""
    _check_window_ready(win)
    focus_window(win.hwnd)
    thumbs_dir = run_dir / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    drv = InputDriver(cancel_event=cancel_event)
    records: list[KiboRecord] = []

    with ScreenCapturer(win) as cap:
        frame = cap.wait_stable(timeout=0.6)
        mode = parser.detect_ui_mode(frame)
        if mode == "release":
            raise RuntimeError("当前游戏处于【放生模式】，请先点击右下角 X 退出到【奇波小屋】主界面后再开始扫描！")
        if mode != "normal":
            raise RuntimeError("未检测到【奇波小屋】界面，请先打开游戏内的「奇波小屋」页面！")

        # Stage 1: Fast Release-Mode Pre-Scan to capture all '家园中' / '出战中' banners (~0.4s/box)
        release_status_map: dict[tuple[str, int, int], str] = {}
        if prescan_release:
            release_status_map = _prescan_release_statuses(
                cap, drv, parser, max_boxes=max_boxes, on_event=on_event
            )
            frame = cap.wait_stable(timeout=0.5)

        # Ensure 战斗信息 tab is active so signature skills are readable
        if not parser.is_battle_tab_active(frame):
            bx, by = parser.battle_tab_center_norm()
            drv.click_norm(cap.win, bx, by, post_delay=0.2)
            frame = cap.wait_stable(timeout=0.5)

        start_num, start_label = parser.parse_box_header(frame)
        start_grid_hash = compute_phash(_grid_roi_fn(parser)(frame))
        visited_boxes: list[dict[str, Any]] = []
        seen_box_nums: set[str] = set()
        prev_box_num: str = ""

        print(f"[扫描] 开始扫描奇波小屋（起始箱: {start_label or start_num or '未知'}），按 F12 或移鼠标至左上角可随时急停。")

        for box_idx in range(max_boxes):
            box_num, box_label = parser.parse_box_header(frame)
            if not box_num:
                box_num = f"{box_idx + 1:02d}"
            cur_grid_hash = compute_phash(_grid_roi_fn(parser)(frame))

            # Stop when wrapped back around to the starting box
            if box_idx > 0 and (
                phash_distance(cur_grid_hash, start_grid_hash) <= 8
                or (box_num == start_num and phash_distance(cur_grid_hash, start_grid_hash) <= 12)
            ):
                print(f"[扫描] 已循环回到起始箱 ({box_label})，全箱扫描结束！")
                break

            # Guard against box_num OCR collision (e.g. Box 20 misread as '19' -> duplicate UIDs!)
            if box_num in seen_box_nums:
                # Re-grab once in case box header text lagged 1 frame behind the grid flip
                drv.sleep(0.22)
                frame = cap.wait_stable(timeout=0.35)
                retry_num, retry_label = parser.parse_box_header(frame)
                if retry_num and retry_num not in seen_box_nums:
                    box_num, box_label = retry_num, retry_label
                else:
                    # Definitely a new box (different grid hash from start) with collided OCR number -> sequential fix
                    next_int = int(prev_box_num) + 1 if prev_box_num.isdigit() else (box_idx + 1)
                    while f"{next_int:02d}" in seen_box_nums:
                        next_int += 1
                    fixed_num = f"{next_int:02d}"
                    print(
                        f"  [箱号纠正] OCR读出 '{box_label}' 与已扫箱号 '{box_num}' 冲突（但格子内容不同），"
                        f"已按顺序自动纠正为箱号 {fixed_num}"
                    )
                    rest = box_label[len(box_num) :].strip() if box_label.startswith(box_num) else box_label
                    box_num = fixed_num
                    box_label = f"{fixed_num} {rest}".strip()

            seen_box_nums.add(box_num)
            prev_box_num = box_num
            _emit(
                on_event,
                f"\n[扫描] === 箱 {box_label or box_num} (第 {box_idx + 1} 页) ===",
                phase="scan",
                box_num=box_num,
                box_label=box_label,
                box_index=box_idx + 1,
                scanned_count=len(records),
            )

            # Move cursor to neutral top area first so hover doesn't obscure icons
            sx_n, sy_n = parser.layout["points"]["safe_neutral_hover"]
            drv.move_norm(cap.win, sx_n, sy_n)
            drv.sleep(0.05)
            page_clean = cap.grab()
            clean_grid_hash = compute_phash(_grid_roi_fn(parser)(page_clean))
            visited_boxes.append(
                {
                    "box_index": box_idx,
                    "box_num": box_num,
                    "box_label": box_label,
                    "grid_phash": clean_grid_hash,
                }
            )

            occ_slots = [
                (r, c)
                for r in range(parser.layout["grid"]["rows"])
                for c in range(parser.layout["grid"]["cols"])
                if parser.is_slot_occupied(page_clean, r, c)
            ]
            print(f"  检测到 {len(occ_slots)} 个非空槽位")

            consecutive_unchanged = 0
            for slot_i, (r, c) in enumerate(occ_slots):
                thumb = parser.get_slot_sprite_crop(page_clean, r, c)
                slot_pill_score = parser.parse_slot_pill_score(page_clean, r, c)

                before_detail = _detail_roi_fn(parser)(cap.grab())
                cx, cy = parser.slot_click_norm(r, c)
                drv.click_norm(cap.win, cx, cy, post_delay=0.04)

                # Wait for detail panel to switch and settle
                cur_frame, changed = cap.wait_changed_then_stable(
                    before_detail,
                    _detail_roi_fn(parser),
                    change_timeout=0.55 if slot_i > 0 else 0.30,
                    min_change=2.5,
                    stable_timeout=0.35,
                )
                if slot_i > 0 and not changed:
                    consecutive_unchanged += 1
                    if consecutive_unchanged >= 3 and not is_running_as_admin():
                        raise RuntimeError(
                            "连续多次点击奇波槽位后右侧详情未变化！\n"
                            "常见原因：游戏以【管理员权限】运行，Windows 拦截了普通终端的模拟点击。\n"
                            "请右键【以管理员身份运行】PowerShell / 终端后再重新启动脚本。"
                        )
                else:
                    consecutive_unchanged = 0

                uid = f"B{box_num}_R{r}_C{c}"
                rec = parser.parse_detail_panel(
                    cur_frame,
                    uid=uid,
                    box_index=box_idx,
                    box_num=box_num,
                    box_label=box_label,
                    row=r,
                    col=c,
                    slot_crop_override=thumb,
                )

                # Stale-frame guard: if grid slot's bottom score pill disagrees with right panel, re-click once!
                if slot_pill_score is not None and rec.total_score != slot_pill_score:
                    drv.click_norm(cap.win, cx, cy, post_delay=0.08)
                    cur_frame = cap.wait_stable(timeout=0.45)
                    rec = parser.parse_detail_panel(
                        cur_frame,
                        uid=uid,
                        box_index=box_idx,
                        box_num=box_num,
                        box_label=box_label,
                        row=r,
                        col=c,
                        slot_crop_override=thumb,
                    )

                # Retry once on transient OCR/animation glitch
                if (not rec.stats_valid) or (rec.pet_id is None) or (rec.total_score <= 0):
                    drv.sleep(0.25)
                    retry_frame = cap.wait_stable(timeout=0.4)
                    rec_retry = parser.parse_detail_panel(
                        retry_frame,
                        uid=uid,
                        box_index=box_idx,
                        box_num=box_num,
                        box_label=box_label,
                        row=r,
                        col=c,
                        slot_crop_override=thumb,
                    )
                    if (
                        (rec_retry.stats_valid and not rec.stats_valid)
                        or (rec_retry.pet_id is not None and rec.pet_id is None)
                        or (rec_retry.species_confidence > rec.species_confidence)
                    ):
                        rec = rec_retry
                        cur_frame = retry_frame

                # Save clean slot thumbnail from page_clean (without selection glow obscuring sprite)
                thumb_rel = f"thumbs/{uid}.png"
                imwrite_unicode(run_dir / thumb_rel, thumb)
                rec.slot_thumb_path = thumb_rel
                rec.slot_phash = compute_phash(thumb)
                # Combine Release-Mode pre-scan status ('家园中'/'出战中') + clean-page character bubble
                dep_st = release_status_map.get((box_num, r, c), "")
                if not dep_st and parser.is_slot_deployed(page_clean, r, c):
                    dep_st = "角色出战气泡"
                rec.deploy_status = dep_st
                rec.is_deployed = bool(dep_st)

                # Save right-panel debug crop whenever parse_warnings occurred for easy visual review
                if rec.parse_warnings:
                    dbg_dir = run_dir / "debug"
                    dbg_dir.mkdir(parents=True, exist_ok=True)
                    dbg_rel = f"debug/{uid}_detail.png"
                    dbg_crop = parser.crop_norm(cur_frame, [0.57, 0.06, 0.98, 0.84])
                    imwrite_unicode(run_dir / dbg_rel, dbg_crop)
                    rec.detail_thumb_path = dbg_rel

                rare_txt = ""
                if rec.is_rare_variant:
                    rare_txt = f" [稀有:{','.join(rec.rare_signals)}]"
                lock_txt = " [锁]" if rec.is_locked else ""
                dep_txt = f" [{rec.deploy_status or '出战/家园'}]" if rec.is_deployed else ""
                warn_txt = f" [!警告:{len(rec.parse_warnings)}]" if rec.parse_warnings else ""
                _emit(
                    on_event,
                    f"  {uid}: {rec.species_name or rec.raw_name_ocr:8s} "
                    f"总评={rec.total_score:<5d} 六维={rec.grade_summary()}{rare_txt}{lock_txt}{dep_txt}{warn_txt}",
                    phase="scan",
                    level="warn" if rec.parse_warnings else "info",
                    uid=uid,
                    box_num=box_num,
                    box_label=box_label,
                    slot_current=slot_i + 1,
                    slot_total=len(occ_slots),
                    scanned_count=len(records) + 1,
                )
                records.append(rec)

            # Advance to next box
            if box_idx + 1 >= max_boxes:
                print(f"[扫描] 已达到 --max-boxes={max_boxes} 上限，停止翻页。")
                break
            frame, changed = _switch_next_box(cap, drv, parser)
            if not changed:
                print("[扫描] 翻页无变化（可能仅有 1 个箱子），扫描结束。")
                break

    # Save scan.json (with box grid hashes for collision-proof navigation during execution)
    scan_path = run_dir / "scan.json"
    with open(scan_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "count": len(records),
                "boxes": visited_boxes,
                "records": [r.to_dict() for r in records],
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    _emit(
        on_event,
        f"\n[扫描] 完成！共扫描 {len(records)} 只奇波，已保存至: {scan_path}",
        phase="scan_done",
        scanned_count=len(records),
    )
    return records


def execute_plan(
    win: WindowRect,
    parser: KiboBoxParser,
    records: list[KiboRecord],
    decisions: list[DecisionItem],
    *,
    do_lock: bool = False,
    do_release_select: bool = True,
    box_hashes: dict[str, str] | None = None,
    on_event: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, int]:
    """Execute locking kept Kibos and semi-auto selecting release Kibos.

    NEVER clicks the final '确认放生' button!
    """
    _check_window_ready(win)
    focus_window(win.hwnd)

    rec_by_uid = {r.uid: r for r in records}
    dec_by_uid = {d.uid: d for d in decisions}
    max_phash_dist = int(parser.layout["thresholds"]["verify_phash_max_dist"])

    lock_targets = [
        (rec_by_uid[d.uid], d)
        for d in decisions
        if d.need_lock and d.action == "KEEP" and not rec_by_uid[d.uid].is_locked
    ]
    release_targets = [
        (rec_by_uid[d.uid], d)
        for d in decisions
        if d.action == "RELEASE"
    ]

    # Hard code-level safety assertion before touching the game!
    for r, d in release_targets:
        if r.is_rare_variant or r.is_locked or r.is_deployed or d.need_lock:
            raise SafetyAbortError(
                f"内部安全断言拦截：{r.uid} ({r.species_name}) 具有保护标志却出现在放生列表中！已立即中止！"
            )

    drv = InputDriver(cancel_event=cancel_event)
    stats = {
        "lock_attempted": 0,
        "lock_succeeded": 0,
        "lock_skipped": 0,
        "release_attempted": 0,
        "release_selected": 0,
        "release_skipped": 0,
        "in_game_selected_count": -1,
    }

    with ScreenCapturer(win) as cap:
        frame = cap.wait_stable(timeout=0.5)
        mode = parser.detect_ui_mode(frame)

        # ---- Phase A: Auto-Lock kept Kibos (in Normal Mode) ----
        if do_lock and lock_targets:
            if mode == "release":
                ex, ey = parser.layout["points"]["exit_release_btn"]
                drv.click_norm(cap.win, ex, ey, post_delay=0.3)
                frame = cap.wait_stable(timeout=0.5)
                mode = parser.detect_ui_mode(frame)
            if mode != "normal":
                raise SafetyAbortError("执行上锁前未检测到【奇波小屋】普通界面，已中止！")

            _emit(
                on_event,
                f"\n[执行-上锁] 准备为 {len(lock_targets)} 只保留奇波上锁（按 F12 随时急停）...",
                phase="lock",
                current=0,
                total=len(lock_targets),
            )
            by_box: dict[str, list[tuple[KiboRecord, DecisionItem]]] = defaultdict(list)
            for r, d in lock_targets:
                by_box[r.box_num].append((r, d))

            # Visit boxes in scanned box_index order
            box_order = sorted(by_box.keys(), key=lambda bn: min(r.box_index for r, _ in by_box[bn]))
            for bn in box_order:
                frame = _navigate_to_box(
                    cap, drv, parser, bn, expected_grid_phash=(box_hashes or {}).get(bn, "")
                )
                sx_n, sy_n = parser.layout["points"]["safe_neutral_hover"]
                drv.move_norm(cap.win, sx_n, sy_n)
                drv.sleep(0.05)
                clean_page = cap.grab()

                for r, d in by_box[bn]:
                    stats["lock_attempted"] += 1
                    cur_phash = parser.get_slot_phash(clean_page, r.row, r.col)
                    dist = phash_distance(cur_phash, r.slot_phash)
                    if r.slot_phash and dist > max_phash_dist:
                        print(f"  [跳过上锁] {r.uid} 格子图像变化过大(dist={dist})，跳过以防误操作。")
                        stats["lock_skipped"] += 1
                        continue

                    before_det = _detail_roi_fn(parser)(cap.grab())
                    cx, cy = parser.slot_click_norm(r.row, r.col)
                    drv.click_norm(cap.win, cx, cy, post_delay=0.04)
                    cur_frame, _ = cap.wait_changed_then_stable(
                        before_det, _detail_roi_fn(parser), change_timeout=0.45, stable_timeout=0.30
                    )

                    # Verify right-panel total score matches scan record
                    live = parser.parse_detail_panel(
                        cur_frame, r.uid, r.box_index, r.box_num, r.box_label, r.row, r.col
                    )
                    if live.total_score != r.total_score:
                        print(
                            f"  [跳过上锁] {r.uid} 实时总评({live.total_score}) != 扫描总评({r.total_score})，跳过。"
                        )
                        stats["lock_skipped"] += 1
                        continue

                    if live.is_locked:
                        print(f"  [已上锁] {r.uid} {r.species_name} 已经处于锁定状态。")
                        stats["lock_succeeded"] += 1
                        continue

                    # Click lock toggle button & verify lock turned gold!
                    lx, ly = parser.layout["points"]["lock_toggle_btn"]
                    locked_ok = False
                    for _attempt in range(2):
                        drv.click_norm(cap.win, lx, ly, post_delay=0.18)
                        after_lock = cap.wait_stable(timeout=0.4)
                        if parser.is_detail_locked(after_lock):
                            locked_ok = True
                            break
                    if locked_ok:
                        stats["lock_succeeded"] += 1
                        _emit(
                            on_event,
                            f"  [上锁成功] {r.uid} {r.species_name} ({d.category})",
                            phase="lock",
                            uid=r.uid,
                            box_num=bn,
                            current=stats["lock_attempted"],
                            total=len(lock_targets),
                        )
                    else:
                        stats["lock_skipped"] += 1
                        _emit(
                            on_event,
                            f"  [警告] {r.uid} {r.species_name} 点击锁按钮后未检测到金锁状态！",
                            phase="lock",
                            level="warn",
                            uid=r.uid,
                            box_num=bn,
                            current=stats["lock_attempted"],
                            total=len(lock_targets),
                        )

            _emit(
                on_event,
                f"[执行-上锁] 完成：成功 {stats['lock_succeeded']} / 计划 {len(lock_targets)}，跳过 {stats['lock_skipped']}。",
                phase="lock_done",
                current=len(lock_targets),
                total=len(lock_targets),
            )

        # ---- Phase B: Semi-Auto Release Selection (STOP before 确认放生!) ----
        if do_release_select and release_targets:
            frame = cap.wait_stable(timeout=0.4)
            mode = parser.detect_ui_mode(frame)
            if mode == "normal":
                rx, ry = parser.layout["points"]["release_mode_btn"]
                drv.click_norm(cap.win, rx, ry, post_delay=0.25)
                frame = cap.wait_stable(timeout=0.6)
                mode = parser.detect_ui_mode(frame)
            if mode != "release":
                raise SafetyAbortError("点击【放生】按钮后未检测到放生选择界面，已中止！")

            _emit(
                on_event,
                f"\n[执行-放生勾选] 已进入放生模式，准备勾选 {len(release_targets)} 只待放生奇波"
                "（脚本不会自动点击【确认放生】，按 F12 随时急停）...",
                phase="release",
                current=0,
                total=len(release_targets),
            )
            init_cnt = parser.parse_release_selected_count(frame)
            newly_selected = 0

            by_box_rel: dict[str, list[tuple[KiboRecord, DecisionItem]]] = defaultdict(list)
            for r, d in release_targets:
                by_box_rel[r.box_num].append((r, d))
            box_order_rel = sorted(
                by_box_rel.keys(), key=lambda bn: min(r.box_index for r, _ in by_box_rel[bn])
            )

            for bn in box_order_rel:
                frame = _navigate_to_box(
                    cap, drv, parser, bn, expected_grid_phash=(box_hashes or {}).get(bn, "")
                )
                sx_n, sy_n = parser.layout["points"]["safe_neutral_hover"]
                drv.move_norm(cap.win, sx_n, sy_n)
                drv.sleep(0.05)
                clean_page = cap.grab()

                box_planned = len(by_box_rel[bn])
                box_selected = 0
                box_skipped = 0

                for r, d in by_box_rel[bn]:
                    stats["release_attempted"] += 1

                    # --- Pre-Click Triple Safety Check ---
                    banner_st = parser.detect_release_status_banner(clean_page, r.row, r.col)
                    if banner_st:
                        print(f"  [安全跳过] {r.uid} 实时检测到状态【{banner_st}】，绝不勾选！")
                        stats["release_skipped"] += 1
                        box_skipped += 1
                        continue
                    if not parser.is_slot_occupied(clean_page, r.row, r.col):
                        print(f"  [跳过] {r.uid} 槽位已空。")
                        stats["release_skipped"] += 1
                        box_skipped += 1
                        continue
                    if parser.is_slot_locked_grid(clean_page, r.row, r.col):
                        print(f"  [安全跳过] {r.uid} 检测到格子已上锁，绝不勾选！")
                        stats["release_skipped"] += 1
                        box_skipped += 1
                        continue
                    if parser.is_slot_deployed(clean_page, r.row, r.col):
                        print(f"  [安全跳过] {r.uid} 检测到出战/打工气泡，跳过！")
                        stats["release_skipped"] += 1
                        box_skipped += 1
                        continue
                    cur_phash = parser.get_slot_phash(clean_page, r.row, r.col)
                    dist = phash_distance(cur_phash, r.slot_phash)
                    if r.slot_phash and dist > max_phash_dist:
                        raise SafetyAbortError(
                            f"[安全中止] {r.uid} 格子画面与扫描时不一致(pHash dist={dist} > {max_phash_dist})！"
                            "仓库位置可能已发生变动，为防误放生已立即停止！请重新扫描。"
                        )

                    # Read in-game ground-truth '已选：N' count BEFORE clicking
                    before_frame = cap.grab()
                    exp_now = (init_cnt + newly_selected) if init_cnt is not None else None
                    before_cnt = parser.parse_release_selected_count(before_frame, expected=exp_now)
                    # Only skip as pre-selected if game actually has >=1 selected AND full (-) template matches!
                    if (before_cnt is None or before_cnt > 0) and parser.is_slot_release_selected(
                        before_frame, r.row, r.col
                    ):
                        stats["release_selected"] += 1
                        box_selected += 1
                        print(f"  [已预先勾选] {r.uid} {r.species_name}（跳过重复点击，游戏已选：{before_cnt}）")
                        continue

                    # Click to select for release and wait for detail panel / badge to update
                    before_det = _detail_roi_fn(parser)(before_frame)
                    cx, cy = parser.slot_click_norm(r.row, r.col)
                    drv.click_norm(cap.win, cx, cy, hold_sec=0.05, post_delay=0.10)
                    after, _ = cap.wait_changed_then_stable(
                        before_det,
                        _detail_roi_fn(parser),
                        change_timeout=0.50,
                        min_change=2.0,
                        stable_timeout=0.35,
                    )
                    exp_after = (before_cnt + 1) if before_cnt is not None else (exp_now + 1 if exp_now is not None else None)
                    after_cnt = parser.parse_release_selected_count(after, expected=exp_after)
                    is_selected_now = parser.is_slot_release_selected(after, r.row, r.col)

                    # Recover if we accidentally toggled OFF a pre-selected slot (count decreased by 1)
                    toggled_back = False
                    if (
                        before_cnt is not None
                        and after_cnt is not None
                        and after_cnt == before_cnt - 1
                        and not is_selected_now
                    ):
                        drv.click_norm(cap.win, cx, cy, hold_sec=0.05, post_delay=0.16)
                        after = cap.wait_stable(timeout=0.45)
                        after_cnt = parser.parse_release_selected_count(after, expected=before_cnt)
                        is_selected_now = parser.is_slot_release_selected(after, r.row, r.col)
                        toggled_back = (after_cnt == before_cnt) or is_selected_now
                    # Retry click once if count did not increase and slot is not visually selected/locked/rare
                    elif (
                        not is_selected_now
                        and (before_cnt is None or after_cnt is None or after_cnt == before_cnt)
                        and not parser.is_detail_locked(after)
                        and not any(parser.detect_rare_badges(after)[:4])
                    ):
                        drv.click_norm(cap.win, cx, cy, hold_sec=0.06, post_delay=0.16)
                        after = cap.wait_stable(timeout=0.45)
                        after_cnt = parser.parse_release_selected_count(after, expected=exp_after)
                        is_selected_now = parser.is_slot_release_selected(after, r.row, r.col)

                    # --- Post-Click LIVE Right-Panel Safety Audit ---
                    live_locked = parser.is_detail_locked(after)
                    l_sh, l_st, l_fl, l_unk, l_sigs = parser.detect_rare_badges(after)
                    live_rec = parser.parse_detail_panel(
                        after, r.uid, r.box_index, r.box_num, r.box_label, r.row, r.col
                    )
                    # If right panel lagged 1 frame behind the click, wait briefly and re-parse once before aborting
                    if live_rec.total_score != r.total_score:
                        drv.sleep(0.22)
                        after = cap.wait_stable(timeout=0.35)
                        after_cnt = parser.parse_release_selected_count(after, expected=exp_after)
                        is_selected_now = parser.is_slot_release_selected(after, r.row, r.col)
                        live_locked = parser.is_detail_locked(after)
                        l_sh, l_st, l_fl, l_unk, l_sigs = parser.detect_rare_badges(after)
                        live_rec = parser.parse_detail_panel(
                            after, r.uid, r.box_index, r.box_num, r.box_label, r.row, r.col
                        )

                    # Determine true selection state:
                    # A single click can only change '已选：N' by {-1, 0, +1}; any larger jump
                    # (e.g. '110->11' from '111' OCR digit-drop) is an OCR glitch, so trust the
                    # template-matched (-) badge (`is_selected_now`) instead of discarding the click!
                    cnt_plausible = (
                        before_cnt is not None
                        and after_cnt is not None
                        and abs(after_cnt - before_cnt) <= 1
                    )
                    if toggled_back:
                        actually_checked = True
                    elif cnt_plausible and after_cnt == before_cnt + 1:
                        actually_checked = True
                    elif is_selected_now:
                        actually_checked = True
                    else:
                        actually_checked = False

                    unsafe_reason = ""
                    if live_locked:
                        unsafe_reason = "实时检测到已上锁"
                    elif l_sh or l_st or l_fl or l_unk or live_rec.is_rare_variant:
                        unsafe_reason = f"实时检测到稀有标志({l_sigs or live_rec.rare_signals})"
                    elif live_rec.total_score != r.total_score:
                        unsafe_reason = f"实时总评({live_rec.total_score}) != 扫描总评({r.total_score})"
                    elif r.pet_id is not None and live_rec.pet_id is not None and live_rec.pet_id != r.pet_id:
                        unsafe_reason = f"实时物种({live_rec.species_name}) != 扫描物种({r.species_name})"

                    if unsafe_reason:
                        if actually_checked or is_selected_now:
                            # Immediately uncheck!
                            drv.click_norm(cap.win, cx, cy, post_delay=0.18)
                        raise SafetyAbortError(
                            f"[安全拦截并中止] 点击 {r.uid} 后实时核验失败：{unsafe_reason}！"
                            "已自动取消该格勾选并停止后续操作，请检查仓库是否变动后重新扫描！"
                        )

                    if actually_checked:
                        stats["release_selected"] += 1
                        box_selected += 1
                        if not toggled_back:
                            newly_selected += 1
                        disp_cnt = after_cnt if (cnt_plausible and after_cnt is not None) else (
                            (init_cnt + newly_selected) if init_cnt is not None else after_cnt
                        )
                        cnt_tag = f" (已选:{disp_cnt})" if disp_cnt is not None else ""
                        _emit(
                            on_event,
                            f"  [已勾选] {r.uid} {r.species_name} 总评={r.total_score} "
                            f"六维={r.grade_summary()}{cnt_tag}",
                            phase="release",
                            uid=r.uid,
                            box_num=bn,
                            current=stats["release_attempted"],
                            total=len(release_targets),
                            selected=stats["release_selected"],
                        )
                    else:
                        # Game refused selection or click had no effect (never falsely count as selected!)
                        stats["release_skipped"] += 1
                        box_skipped += 1
                        _emit(
                            on_event,
                            f"  [未选中] {r.uid} {r.species_name} 游戏内未勾选"
                            f"（已选计数：{before_cnt}->{after_cnt}，可能出战/打工/锁定），已安全跳过。",
                            phase="release",
                            level="warn",
                            uid=r.uid,
                            box_num=bn,
                            current=stats["release_attempted"],
                            total=len(release_targets),
                            selected=stats["release_selected"],
                        )

                # Per-box reconciliation against in-game counter
                box_end = cap.wait_stable(timeout=0.30)
                exp_game_cnt = (init_cnt + newly_selected) if init_cnt is not None else stats["release_selected"]
                box_end_cnt = parser.parse_release_selected_count(box_end, expected=exp_game_cnt)
                _emit(
                    on_event,
                    f"  [箱 {bn} 完成] 本箱勾选 {box_selected}/{box_planned} 只，跳过 {box_skipped} 只"
                    f"（累计脚本:{stats['release_selected']} / 游戏已选:{box_end_cnt}）",
                    phase="release_box_done",
                    box_num=bn,
                    box_selected=box_selected,
                    box_planned=box_planned,
                    box_skipped=box_skipped,
                    in_game_count=box_end_cnt,
                    current=stats["release_attempted"],
                    total=len(release_targets),
                )
                if box_end_cnt is not None and box_end_cnt != exp_game_cnt:
                    _emit(
                        on_event,
                        f"  [警告] 箱 {bn} 结束后游戏已选({box_end_cnt})与预期({exp_game_cnt})不一致，请留意核对该箱！",
                        phase="release_box_done",
                        level="warn",
                        box_num=bn,
                    )

            final_frame = cap.wait_stable(timeout=0.4)
            final_exp = (init_cnt + newly_selected) if init_cnt is not None else stats["release_selected"]
            in_game_cnt = parser.parse_release_selected_count(final_frame, expected=final_exp)
            stats["in_game_selected_count"] = in_game_cnt if in_game_cnt is not None else -1
            _emit(
                on_event,
                f"[执行-放生勾选] 完成：已勾选 {stats['release_selected']} 只（跳过 {stats['release_skipped']} 只，游戏已选：{in_game_cnt}）",
                phase="execute_done",
                print_stdout=False,
                stats=dict(stats),
            )

            print("\n" + "=" * 68)
            print("  半自动整理执行完成！（已停留在放生确认前，未自动点击【确认放生】）")
            print(f"  - 新上锁保留奇波  : {stats['lock_succeeded']} 只")
            print(
                f"  - 已勾选待放生奇波: {stats['release_selected']} 只 "
                f"(跳过 {stats['release_skipped']} 只，游戏界面显示 已选：{in_game_cnt})"
            )
            if in_game_cnt is not None and in_game_cnt != stats["release_selected"]:
                print("  [警告] 游戏界面显示数量与脚本计数存在差异，请务必逐箱核对后再确认放生！")
            print("  >>> 请切换到游戏窗口核对无误后，手动点击右下角黄色【确认放生】按钮！ <<<")
            print("=" * 68)

    return stats
