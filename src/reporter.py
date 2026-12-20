"""Generate visual HTML audit report and console summary for organization plan."""

from __future__ import annotations

import html
from collections import Counter
from pathlib import Path

from .models import DecisionItem, KiboRecord, STAT_DIMS, STAT_DIM_NAMES_ZH


def summarize_plan(records: list[KiboRecord], decisions: list[DecisionItem]) -> dict[str, int]:
    counts = Counter(d.action for d in decisions)
    cats = Counter(d.category for d in decisions)
    need_lock = sum(1 for d in decisions if d.need_lock)
    return {
        "total": len(records),
        "keep": counts.get("KEEP", 0),
        "release": counts.get("RELEASE", 0),
        "review": counts.get("REVIEW", 0),
        "need_lock": need_lock,
        "rare": cats.get("RARE", 0),
        "whitelist": cats.get("WHITELIST", 0),
        "best": cats.get("BEST", 0),
        "stage_keep": cats.get("STAGE_KEEP", 0),
        "fodder": cats.get("FODDER_TOP3", 0),
        "locked_existing": cats.get("LOCKED", 0),
        "deployed": cats.get("DEPLOYED", 0),
        "skip_box": cats.get("SKIP_BOX", 0),
        "manual_keep": cats.get("MANUAL_KEEP", 0),
    }


def format_console_summary(records: list[KiboRecord], decisions: list[DecisionItem]) -> str:
    s = summarize_plan(records, decisions)
    lock_suffix = f"（其中需新上锁：{s['need_lock']} 只）" if s["need_lock"] > 0 else ""
    lines = [
        "=" * 68,
        "  奇波自动整理方案汇总",
        "=" * 68,
        f"  扫描总数        : {s['total']} 只",
        f"  保留总数 (KEEP) : {s['keep']} 只{lock_suffix}",
        f"    - 稀有(闪/异/星): {s['rare']} 只",
        f"    - 白名单/幻兽   : {s['whitelist']} 只",
        f"    - 同系/同种最佳 : {s['best']} 只",
        f"    - 阶段保底保留  : {s['stage_keep']} 只",
        f"    - 潜能训练Top-3 : {s['fodder']} 只",
        f"    - 出战/打工中   : {s['deployed']} 只",
        f"    - 玩家已上锁    : {s['locked_existing']} 只",
    ]
    if s.get("manual_keep", 0) > 0:
        lines.append(f"    - 手动指定保留  : {s['manual_keep']} 只")
    if s.get("skip_box", 0) > 0:
        lines.append(f"    - 跳过放生箱    : {s['skip_box']} 只")
    lines += [
        f"  人工复核(REVIEW): {s['review']} 只（保守不放生）",
        f"  待放生 (RELEASE): {s['release']} 只",
        "=" * 68,
    ]
    return "\n".join(lines)


def _badge_html(text: str, cls: str) -> str:
    return f'<span class="badge {cls}">{html.escape(text)}</span>'


def write_html_report(
    records: list[KiboRecord],
    decisions: list[DecisionItem],
    out_path: Path,
    catalog: dict | None = None,
) -> Path:
    """Write a standalone visual HTML report with thumbnails & interactive filters."""
    kibo_meta = (catalog or {}).get("kibos") or {}
    s = summarize_plan(records, decisions)

    rows_html: list[str] = []
    # Sort: REVIEW first, then RELEASE, then NEED_LOCK, then KEEP
    priority = {"REVIEW": 0, "RELEASE": 1, "KEEP": 2}
    paired = sorted(
        zip(records, decisions),
        key=lambda x: (
            priority.get(x[1].action, 9),
            0 if x[1].need_lock else 1,
            x[0].species_name or "zzz",
            -x[0].total_score,
        ),
    )

    for r, d in paired:
        tags: list[str] = []
        if r.is_shiny:
            tags.append(_badge_html("异色", "b-shiny"))
        if r.is_starcolor:
            tags.append(_badge_html("星彩", "b-star"))
        if r.is_flash:
            tags.append(_badge_html("闪光", "b-flash"))
        if r.has_unknown_rare_badge:
            tags.append(_badge_html("未知稀有", "b-flash"))
        if r.is_locked:
            tags.append(_badge_html("已锁", "b-lock"))
        if r.is_deployed:
            tags.append(_badge_html(r.deploy_status or "家园/出战中", "b-deploy"))
        if r.is_renamed:
            tags.append(_badge_html("改名", "b-rename"))
        if d.need_lock:
            tags.append(_badge_html("将自动上锁", "b-autolock"))

        action_cls = {
            "KEEP": "act-keep",
            "RELEASE": "act-release",
            "REVIEW": "act-review",
        }.get(d.action, "")

        thumb_html = ""
        if r.slot_thumb_path:
            thumb_html = f'<img class="thumb" src="{html.escape(r.slot_thumb_path)}" loading="lazy" />'

        rec_dims = set((kibo_meta.get(str(r.pet_id)) or {}).get("recommended_dims") or [])
        stat_cells = []
        for dim in STAT_DIMS:
            sv = r.stats.get(dim)
            g = sv.grade if sv and sv.grade else "?"
            g_cls = f"g-{g.lower()}" if g != "?" else "g-unk"
            hl = " dim-win" if dim in d.beaten_dims else ""
            star = "★" if dim in rec_dims else ""
            tip = f"{STAT_DIM_NAMES_ZH[dim]}{'(推荐属性)' if dim in rec_dims else ''}"
            stat_cells.append(
                f'<span class="stat-pill {g_cls}{hl}" title="{tip}">'
                f'{star}{STAT_DIM_NAMES_ZH[dim][0]}:{html.escape(g)}</span>'
            )

        reason_html = "<br>".join(html.escape(x) for x in d.reasons)
        if r.detail_thumb_path:
            reason_html += (
                f'<br><a href="{html.escape(r.detail_thumb_path)}" target="_blank" '
                'style="color:#60a5fa;font-size:12px;">[查看详情面板截图]</a>'
            )
        sp_title = html.escape(r.species_name or f"未识别({r.raw_name_ocr})")
        stage_str = f"阶{r.stage}" if r.stage else ""
        data_filter = f"{d.action} {'LOCK' if d.need_lock else ''} {d.category}"

        rows_html.append(
            f'<tr class="row-{d.action.lower()}" data-tags="{html.escape(data_filter)}">'
            f"<td>{thumb_html}</td>"
            f'<td><code>{html.escape(r.box_label or r.box_num)}</code><br><small>R{r.row+1} C{r.col+1}</small></td>'
            f'<td><strong>{sp_title}</strong> <small>{stage_str} #{r.pet_id or "?"}</small><br>'
            f'<small class="muted">OCR名:{html.escape(r.raw_name_ocr)} / 技:{html.escape(r.raw_skill_ocr)}</small></td>'
            f'<td><strong>{r.total_score}</strong><br><small>Lv.{r.level}</small></td>'
            f'<td class="stats-col">{" ".join(stat_cells)}</td>'
            f'<td>{"".join(tags)}</td>'
            f'<td><span class="action-pill {action_cls}">{d.action}</span><br><small>{d.category}</small></td>'
            f'<td class="reason">{reason_html}</td>'
            f"</tr>"
        )

    lock_card_html = (
        f'  <div class="card lock"><div class="num">{s["need_lock"]}</div><div>将自动上锁</div></div>\n'
        if s["need_lock"] > 0
        else ""
    )
    lock_btn_html = (
        f'  <button onclick="flt(\'LOCK\', this)">待自动上锁 ({s["need_lock"]})</button>\n'
        if s["need_lock"] > 0
        else ""
    )

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>奇波自动整理审计报告</title>
<style>
  body {{ font-family: "Microsoft YaHei", system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 20px; }}
  h1 {{ margin: 0 0 12px; font-size: 22px; }}
  .cards {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 12px 18px; min-width: 120px; }}
  .card .num {{ font-size: 26px; font-weight: 700; }}
  .card.rel .num {{ color: #f87171; }}
  .card.keep .num {{ color: #4ade80; }}
  .card.lock .num {{ color: #fbbf24; }}
  .card.rev .num {{ color: #fb923c; }}
  .filters {{ margin-bottom: 14px; display: flex; gap: 8px; flex-wrap: wrap; }}
  .filters button {{ background: #1e293b; color: #e2e8f0; border: 1px solid #475569; padding: 6px 14px; border-radius: 8px; cursor: pointer; }}
  .filters button.active {{ background: #3b82f6; border-color: #60a5fa; }}
  table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 10px; overflow: hidden; font-size: 13px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid #334155; text-align: left; vertical-align: middle; }}
  th {{ background: #0b1220; position: sticky; top: 0; z-index: 1; }}
  .thumb {{ width: 52px; height: 52px; object-fit: contain; background: #0f172a; border-radius: 6px; }}
  .muted {{ color: #94a3b8; }}
  .badge {{ display: inline-block; padding: 2px 6px; border-radius: 5px; font-size: 11px; margin: 1px 2px; font-weight: 600; }}
  .b-shiny {{ background: #3b82f6; color: #fff; }}
  .b-star {{ background: linear-gradient(90deg, #ec4899, #8b5cf6, #06b6d4); color: #fff; }}
  .b-flash {{ background: #eab308; color: #0f172a; }}
  .b-lock {{ background: #475569; color: #fde68a; }}
  .b-deploy {{ background: #0d9488; color: #fff; }}
  .b-rename {{ background: #6366f1; color: #fff; }}
  .b-autolock {{ background: #f59e0b; color: #0f172a; }}
  .action-pill {{ display: inline-block; padding: 3px 9px; border-radius: 6px; font-weight: 700; font-size: 12px; }}
  .act-keep {{ background: #14532d; color: #86efac; }}
  .act-release {{ background: #7f1d1d; color: #fca5a5; }}
  .act-review {{ background: #7c2d12; color: #fdba74; }}
  .stat-pill {{ display: inline-block; padding: 1px 5px; border-radius: 4px; font-size: 11px; margin: 1px; background: #334155; }}
  .g-sss, .g-ss, .g-s {{ background: #854d0e; color: #fef08a; font-weight: 700; }}
  .g-a {{ background: #3730a3; color: #c7d2fe; }}
  .g-b {{ background: #1e40af; color: #bfdbfe; }}
  .g-c {{ background: #115e59; color: #99f6e4; }}
  .dim-win {{ outline: 1.5px solid #4ade80; }}
  .reason {{ max-width: 360px; line-height: 1.45; }}
</style>
</head>
<body>
<h1>奇波自动整理审计报告</h1>
<div class="cards">
  <div class="card"><div class="num">{s['total']}</div><div>扫描总数</div></div>
  <div class="card keep"><div class="num">{s['keep']}</div><div>保留 (KEEP)</div></div>
{lock_card_html}  <div class="card rel"><div class="num">{s['release']}</div><div>待放生 (RELEASE)</div></div>
  <div class="card rev"><div class="num">{s['review']}</div><div>人工复核 (不放生)</div></div>
</div>
<div class="filters">
  <button class="active" onclick="flt('ALL', this)">全部 ({s['total']})</button>
  <button onclick="flt('RELEASE', this)">待放生 ({s['release']})</button>
{lock_btn_html}  <button onclick="flt('REVIEW', this)">人工复核 ({s['review']})</button>
  <button onclick="flt('RARE', this)">稀有 ({s['rare']})</button>
  <button onclick="flt('WHITELIST', this)">白名单/幻兽 ({s['whitelist']})</button>
  <button onclick="flt('BEST', this)">同系最佳 ({s['best']})</button>
  <button onclick="flt('STAGE_KEEP', this)">阶段保底 ({s['stage_keep']})</button>
  <button onclick="flt('FODDER_TOP3', this)">潜能训练陪练 ({s['fodder']})</button>
  <button onclick="flt('DEPLOYED', this)">家园/出战/特殊 ({s['deployed']})</button>
</div>
<table>
  <thead>
    <tr>
      <th>缩略图</th><th>位置</th><th>物种 / 阶段</th><th>总评</th><th>六维资质</th><th>标签</th><th>决策</th><th>原因</th>
    </tr>
  </thead>
  <tbody id="tbody">
    {''.join(rows_html)}
  </tbody>
</table>
<script>
function flt(tag, btn) {{
  document.querySelectorAll('.filters button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('#tbody tr').forEach(tr => {{
    if (tag === 'ALL') {{ tr.style.display = ''; return; }}
    const tags = (tr.dataset.tags || '').split(' ');
    tr.style.display = tags.includes(tag) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(doc)
    return out_path
