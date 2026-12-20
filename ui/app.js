/* Azur Promilia Kibo Auto-Organizer — Desktop Web UI Controller */
(() => {
  const TOKEN = document.querySelector('meta[name="kibo-token"]')?.content || "";
  const STAT_DIMS = ["hp", "atk", "def", "brk", "crit", "overlimit"];
  const STAT_SHORT = { hp: "生", atk: "攻", def: "防", brk: "破", crit: "暴", overlimit: "超" };
  const STAT_FULL = { hp: "生命", atk: "攻击", def: "防御", brk: "破韧值", crit: "暴击率", overlimit: "超限强度" };
  const CAT_ZH = {
    RARE: "稀有保护",
    WHITELIST: "白名单",
    BEST: "同系最佳",
    STAGE_KEEP: "阶段保底",
    FODDER_TOP3: "潜能陪练",
    DEPLOYED: "家园/出战/特殊",
    LOCKED: "玩家已锁",
    SKIP_BOX: "跳过箱",
    MANUAL_KEEP: "手动保留",
    MANUAL_RELEASE: "手动放生",
    RELEASE: "可放生",
    REVIEW: "人工复核",
  };

  const state = {
    env: null,
    rules: null,
    draftRules: null,
    presets: [],
    activePreset: "plan2",
    catalog: [],
    runs: [],
    currentRunId: "",
    runDetail: null,
    auditFilter: "ALL",
    auditBox: "",
    auditSearch: "",
    auditPage: 1,
    auditShowAll: false,
    wlFilter: "ALL",
    wlSearch: "",
    jobTimer: null,
    lastSeq: 0,
    previewTimer: null,
    logExpanded: false,
  };

  const $ = (id) => document.getElementById(id);

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, kind = "") {
    const box = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  async function apiGet(path) {
    const res = await fetch(path, { cache: "no-store" });
    const data = await res.json();
    if (!res.ok && data && data.error) throw new Error(data.error);
    return data;
  }

  async function apiPost(path, body = {}) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Kibo-Token": TOKEN },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok && data && data.error) throw new Error(data.error);
    return data;
  }

  // ---- Navigation ----
  function switchTab(tabId) {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabId}`));
    if (tabId === "whitelist" && state.catalog.length === 0) loadCatalog();
    if (tabId === "history") loadRuns();
  }

  // ---- Environment & Topbar ----
  async function refreshEnv() {
    try {
      const env = await apiGet("/api/env");
      state.env = env;
      $("app-version").textContent = `v${env.app_version}`;
      const w = env.window || {};
      const wp = $("win-status-pill");
      const wt = $("win-status-text");
      if (!w.found) {
        wp.className = "status-pill st-err";
        wt.textContent = "未检测到游戏窗口（请打开《蓝色星原》）";
      } else if (!w.is_16_9) {
        wp.className = "status-pill st-warn";
        wt.textContent = `窗口非 16:9 (${w.width}×${w.height})，建议切为 16:9`;
      } else {
        wp.className = "status-pill st-ok";
        wt.textContent = `已连接：${w.width}×${w.height} (16:9)`;
      }

      const ap = $("admin-status-pill");
      const at = $("admin-status-text");
      const btnAdmin = $("btn-relaunch-admin");
      if (w.is_admin) {
        ap.className = "status-pill st-ok";
        at.textContent = "管理员权限 ✓";
        btnAdmin.classList.add("hidden");
      } else if (w.needs_elevation) {
        ap.className = "status-pill st-warn";
        at.textContent = "游戏为管理员权限（需提权）";
        btnAdmin.classList.remove("hidden");
      } else {
        ap.className = "status-pill st-neutral";
        at.textContent = "普通权限";
        btnAdmin.classList.remove("hidden");
      }
    } catch (err) {
      toast(`环境检测失败: ${err.message}`, "err");
    }
  }

  // ---- Rules & Strategy ----
  async function loadRules() {
    const res = await apiGet("/api/rules");
    state.rules = res.rules;
    state.draftRules = structuredClone(res.rules);
    state.presets = res.presets || [];
    state.activePreset = res.active_preset || "custom";
    renderStrategyPage();
    updateSidebarBadges();
    if (state.catalog.length > 0) renderWhitelistGrid();
  }

  function updateSidebarBadges() {
    const pMap = { plan1: "方案1", plan2: "方案2", plan3: "方案3", plan4: "方案4", custom: "自定义" };
    $("nav-preset-badge").textContent = pMap[state.activePreset] || "自定义";
    if (state.rules) {
      const wl = state.rules.whitelist;
      const excl = new Set(wl.exclude_names || []);
      const allProt = new Set([
        ...(wl.mythical_names || []),
        ...(wl.char_and_story_names || []),
        ...(wl.uncatchable_egg_names || []),
        ...(wl.custom_names || []),
      ]);
      excl.forEach((n) => allProt.delete(n));
      $("nav-wl-badge").textContent = String(allProt.size);
    }
  }

  function renderStrategyPage() {
    if (!state.draftRules) return;
    const st = state.draftRules.strategy;

    // Presets
    const pg = $("preset-grid");
    pg.innerHTML = state.presets
      .map(
        (p) => `
      <button class="preset-card ${state.activePreset === p.id ? "active" : ""}" data-preset="${esc(p.id)}">
        <div class="preset-name">${esc(p.name)}</div>
        <div class="preset-tag">${esc(p.tagline)}</div>
        <div class="preset-desc">${esc(p.description)}</div>
      </button>`
      )
      .join("");
    pg.querySelectorAll(".preset-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        const preset = state.presets.find((x) => x.id === btn.dataset.preset);
        if (!preset) return;
        Object.assign(state.draftRules.strategy, preset.strategy);
        state.activePreset = preset.id;
        renderStrategyPage();
        scheduleRulePreview();
      });
    });

    $("st-rec-min").value = st.recommended_fodder_min_grade ?? "A";
    $("st-rec-k").value = st.recommended_fodder_top_k ?? 3;
    $("st-nonrec-min").value = st.non_recommended_fodder_min_grade ?? "S";
    $("st-nonrec-k").value = st.non_recommended_fodder_top_k ?? 2;
    $("st-only-highest").checked = !!st.fodder_only_highest_tier;
    $("st-cover-rare").checked = !!st.cover_rare_variant_training;
    $("st-merge-stages").checked = st.merge_growth_stages !== false;
    $("st-exclude-special").checked = !!st.exclude_special_from_anchor;
    $("st-ranking-mode").value = st.best_ranking_mode || "recommended_first";
    $("st-min-rare-tier").value = String(st.protect_min_rare_tier ?? 8);
    $("st-rare-anchor").checked = !!st.rare_participates_as_anchor;
    $("st-rare-fodder").checked = !!st.rare_counts_toward_fodder_quota;
    $("st-auto-lock").checked = !!st.auto_lock_kept_kibos;

    // 20-box skip matrix
    const skipped = new Set((st.skip_release_boxes || []).map((x) => String(x).padStart(2, "0")));
    const mat = $("skip-boxes-matrix");
    let html = "";
    for (let i = 1; i <= 20; i++) {
      const bn = String(i).padStart(2, "0");
      html += `<button class="box-pill ${skipped.has(bn) ? "skipped" : ""}" data-box="${bn}">箱 ${bn}</button>`;
    }
    mat.innerHTML = html;
    mat.querySelectorAll(".box-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const bn = btn.dataset.box;
        const set = new Set((state.draftRules.strategy.skip_release_boxes || []).map((x) => String(x).padStart(2, "0")));
        if (set.has(bn)) set.delete(bn);
        else set.add(bn);
        state.draftRules.strategy.skip_release_boxes = Array.from(set).sort();
        btn.classList.toggle("skipped", set.has(bn));
        scheduleRulePreview();
      });
    });

    updateDirtyState();
  }

  function readStrategyFormToDraft() {
    if (!state.draftRules) return;
    const st = state.draftRules.strategy;
    st.recommended_fodder_min_grade = $("st-rec-min").value;
    st.recommended_fodder_top_k = Math.max(0, parseInt($("st-rec-k").value || "0", 10));
    st.non_recommended_fodder_min_grade = $("st-nonrec-min").value;
    st.non_recommended_fodder_top_k = Math.max(0, parseInt($("st-nonrec-k").value || "0", 10));
    st.fodder_only_highest_tier = $("st-only-highest").checked;
    st.cover_rare_variant_training = $("st-cover-rare").checked;
    st.merge_growth_stages = $("st-merge-stages").checked;
    st.exclude_special_from_anchor = $("st-exclude-special").checked;
    st.best_ranking_mode = $("st-ranking-mode").value;
    st.protect_min_rare_tier = parseInt($("st-min-rare-tier").value || "8", 10);
    st.rare_participates_as_anchor = $("st-rare-anchor").checked;
    st.rare_counts_toward_fodder_quota = $("st-rare-fodder").checked;
    st.auto_lock_kept_kibos = $("st-auto-lock").checked;
  }

  function isStrategyDirty() {
    return JSON.stringify(state.draftRules?.strategy) !== JSON.stringify(state.rules?.strategy);
  }

  function updateDirtyState() {
    const dirty = isStrategyDirty();
    $("preview-dirty-tag").classList.toggle("hidden", !dirty);
  }

  function scheduleRulePreview() {
    updateDirtyState();
    clearTimeout(state.previewTimer);
    if (!state.currentRunId) return;
    state.previewTimer = setTimeout(async () => {
      try {
        const res = await apiPost("/api/rules/preview", {
          patch: { strategy: state.draftRules.strategy },
          run_id: state.currentRunId,
        });
        state.activePreset = res.active_preset;
        document.querySelectorAll(".preset-card").forEach((b) =>
          b.classList.toggle("active", b.dataset.preset === state.activePreset)
        );
        const sb = res.summary_before;
        const sa = res.summary_after;
        const dr = res.delta.release;
        const df = res.delta.fodder;
        const fmtDelta = (n) => (n > 0 ? `+${n}` : `${n}`);
        $("strategy-preview-bar").classList.remove("hidden");
        $("preview-text").innerHTML =
          `基于记录 <strong>${esc(res.run_id)}</strong>：` +
          `待放生 <strong>${sb.release} → ${sa.release}</strong> 只 (${fmtDelta(dr)}) · ` +
          `潜能陪练 <strong>${sb.fodder} → ${sa.fodder}</strong> 只 (${fmtDelta(df)}) · ` +
          `保留 <strong>${sa.keep}</strong> 只`;
      } catch {
        $("strategy-preview-bar").classList.add("hidden");
      }
    }, 180);
  }

  async function saveStrategy() {
    readStrategyFormToDraft();
    try {
      const res = await apiPost("/api/rules", { patch: { strategy: state.draftRules.strategy }, save: true });
      state.rules = res.rules;
      state.draftRules = structuredClone(res.rules);
      state.activePreset = res.active_preset;
      renderStrategyPage();
      updateSidebarBadges();
      if (state.currentRunId) {
        await apiPost("/api/runs/replan", { run_id: state.currentRunId });
        await loadRunDetail(state.currentRunId);
      }
      toast("策略已保存并重新计算整理方案", "ok");
    } catch (err) {
      toast(`保存策略失败: ${err.message}`, "err");
    }
  }

  // ---- Runs & Audit Table ----
  async function loadRuns(autoSelectLatest = false) {
    try {
      const res = await apiGet("/api/runs");
      state.runs = res.runs || [];
      renderRunSelector();
      renderHistoryTable();
      if (autoSelectLatest && state.runs.length > 0 && !state.currentRunId) {
        await loadRunDetail(state.runs[0].run_id);
      } else if (state.currentRunId && !state.runs.some((r) => r.run_id === state.currentRunId)) {
        state.currentRunId = state.runs[0]?.run_id || "";
        if (state.currentRunId) await loadRunDetail(state.currentRunId);
        else {
          state.runDetail = null;
          renderWorkbenchAudit();
        }
      }
    } catch (err) {
      toast(`加载历史记录失败: ${err.message}`, "err");
    }
  }

  function renderRunSelector() {
    const sel = $("active-run-select");
    if (state.runs.length === 0) {
      sel.innerHTML = `<option value="">暂无扫描记录</option>`;
      return;
    }
    sel.innerHTML = state.runs
      .map((r) => {
        const rel = r.summary ? `放生${r.summary.release}` : "";
        return `<option value="${esc(r.run_id)}" ${r.run_id === state.currentRunId ? "selected" : ""}>${esc(r.run_id)} (${r.count}只 ${rel})</option>`;
      })
      .join("");
  }

  async function loadRunDetail(runId) {
    try {
      const res = await apiGet(`/api/runs/detail?run_id=${encodeURIComponent(runId)}`);
      state.currentRunId = res.run_id;
      state.runDetail = res;
      state.auditPage = 1;
      renderRunSelector();
      populateBoxFilter();
      renderWorkbenchAudit();
      scheduleRulePreview();
    } catch (err) {
      toast(`载入扫描详情失败: ${err.message}`, "err");
    }
  }

  function populateBoxFilter() {
    const sel = $("audit-box-filter");
    const recs = state.runDetail?.records || [];
    const boxes = new Map();
    for (const r of recs) {
      if (r.box_num && !boxes.has(r.box_num)) {
        boxes.set(r.box_num, r.box_label || r.box_num);
      }
    }
    const sorted = Array.from(boxes.entries()).sort((a, b) => a[0].localeCompare(b[0]));
    sel.innerHTML =
      `<option value="">全部箱子 (${sorted.length}箱)</option>` +
      sorted.map(([bn, lbl]) => `<option value="${esc(bn)}">${esc(lbl)}</option>`).join("");
    sel.value = state.auditBox;
  }

  function renderWorkbenchAudit() {
    const detail = state.runDetail;
    const btnExec = $("btn-start-execute");
    const safetyStrip = $("exec-safety-summary");

    if (!detail) {
      $("audit-empty").classList.remove("hidden");
      $("audit-table-wrap").classList.add("hidden");
      $("audit-run-meta").textContent = "";
      ["kpi-total", "kpi-keep", "kpi-fodder", "kpi-rare-wl", "kpi-release", "kpi-review"].forEach((id) => ($(id).textContent = "0"));
      btnExec.disabled = true;
      safetyStrip.className = "safety-strip";
      safetyStrip.textContent = "请先扫描或载入历史记录，审核下方清单后再执行勾选。";
      return;
    }

    const s = detail.summary;
    $("audit-run-meta").textContent = `记录 ${detail.run_id} · 扫描于 ${detail.scanned_at || "-"}`;
    $("kpi-total").textContent = s.total;
    $("kpi-keep").textContent = s.keep;
    $("kpi-fodder").textContent = s.fodder;
    $("kpi-rare-wl").textContent = (s.rare || 0) + (s.whitelist || 0);
    $("kpi-release").textContent = s.release;
    $("kpi-review").textContent = s.review;

    btnExec.disabled = s.release === 0 && !$("exec-with-lock").checked;
    safetyStrip.className = "safety-strip ready";
    safetyStrip.innerHTML =
      `待勾选放生 <strong>${s.release}</strong> 只 · ` +
      `稀有保护 ${s.rare} / 白名单 ${s.whitelist} / 家园出战 ${s.deployed} / 复核 ${s.review} 均<strong>绝不放生 ✓</strong>`;

    $("audit-empty").classList.add("hidden");
    $("audit-table-wrap").classList.remove("hidden");

    const decMap = new Map(detail.decisions.map((d) => [d.uid, d]));
    const recDimsMap = detail.recommended_dims_by_pid || {};
    const q = state.auditSearch.trim().toLowerCase();

    // Sort: REVIEW -> RELEASE -> KEEP (by species, score desc)
    const prio = { REVIEW: 0, RELEASE: 1, KEEP: 2 };
    let rows = detail.records.map((r) => ({ r, d: decMap.get(r.uid) })).filter((x) => x.d);

    rows = rows.filter(({ r, d }) => {
      const f = state.auditFilter;
      if (f === "KEEP" && d.action !== "KEEP") return false;
      if (f === "RELEASE" && d.action !== "RELEASE") return false;
      if (f === "REVIEW" && d.action !== "REVIEW") return false;
      if (f === "RARE_WL" && d.category !== "RARE" && d.category !== "WHITELIST") return false;
      if (["BEST", "STAGE_KEEP", "FODDER_TOP3", "RARE", "WHITELIST", "DEPLOYED", "MANUAL_KEEP"].includes(f) && d.category !== f)
        return false;
      if (state.auditBox && r.box_num !== state.auditBox) return false;
      if (q) {
        const hay = `${r.uid} ${r.box_label} ${r.species_name} ${r.raw_name_ocr} ${r.deploy_status} ${(d.reasons || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    rows.sort((a, b) => {
      const pa = prio[a.d.action] ?? 9;
      const pb = prio[b.d.action] ?? 9;
      if (pa !== pb) return pa - pb;
      const sa = a.r.species_name || "zzz";
      const sb = b.r.species_name || "zzz";
      if (sa !== sb) return sa.localeCompare(sb, "zh-CN");
      return (b.r.total_score || 0) - (a.r.total_score || 0);
    });

    const pageSize = state.auditShowAll ? Math.max(rows.length, 1) : 100;
    const totalPages = Math.max(1, Math.ceil(rows.length / pageSize));
    if (state.auditPage > totalPages) state.auditPage = totalPages;
    const start = (state.auditPage - 1) * pageSize;
    const slice = rows.slice(start, start + pageSize);

    const tbody = $("audit-tbody");
    tbody.innerHTML = slice
      .map(({ r, d }) => {
        const thumbUrl = r.slot_thumb_path ? `/runs/${encodeURIComponent(detail.run_id)}/${r.slot_thumb_path}` : "";
        const tags = [];
        if (r.is_shiny) tags.push('<span class="badge b-shiny">异色</span>');
        if (r.is_starcolor) tags.push('<span class="badge b-star">星彩</span>');
        if (r.is_flash) tags.push('<span class="badge b-flash">闪光</span>');
        if (r.has_unknown_rare_badge) tags.push('<span class="badge b-flash">未知稀有</span>');
        if (r.is_locked) tags.push('<span class="badge b-lock">已锁</span>');
        if (r.is_deployed) tags.push(`<span class="badge b-deploy">${esc(r.deploy_status || "家园/出战")}</span>`);
        if (r.is_renamed) tags.push('<span class="badge b-rename">改名</span>');
        if (d.category === "MANUAL_KEEP") tags.push('<span class="badge b-manual">手动保留</span>');
        if (d.category === "WHITELIST") tags.push('<span class="badge b-wl">白名单</span>');

        const recDims = new Set(recDimsMap[String(r.pet_id)] || []);
        const beaten = new Set(d.beaten_dims || []);
        const statPills = STAT_DIMS.map((dim) => {
          const g = r.stats?.[dim]?.grade || "?";
          const cls = `g-${g === "?" ? "unk" : g.toLowerCase()}`;
          const star = recDims.has(dim) ? "★" : "";
          const win = beaten.has(dim) ? " dim-win" : "";
          const tip = `${STAT_FULL[dim]}${recDims.has(dim) ? "(推荐属性)" : ""}`;
          return `<span class="stat-pill ${cls}${win}" title="${tip}">${star}${STAT_SHORT[dim]}:${esc(g)}</span>`;
        }).join("");

        const isHardProtected =
          r.is_shiny ||
          r.is_starcolor ||
          r.is_flash ||
          r.has_unknown_rare_badge ||
          r.is_locked ||
          r.is_deployed ||
          ["RARE", "WHITELIST", "DEPLOYED", "LOCKED", "SKIP_BOX", "REVIEW"].includes(d.category);

        let actionBtns = "";
        if (detail.overrides && detail.overrides[r.uid]) {
          actionBtns += `<button class="btn btn-secondary btn-xs" data-ov-uid="${esc(r.uid)}" data-ov-act="">恢复默认</button>`;
        } else if (d.action === "RELEASE" || d.action === "REVIEW") {
          actionBtns += `<button class="btn btn-keep-soft btn-xs" data-ov-uid="${esc(r.uid)}" data-ov-act="KEEP">改为保留</button>`;
          if (r.species_name) {
            actionBtns += `<button class="btn btn-ghost btn-xs" data-wl-add="${esc(r.species_name)}">+ 物种加白名单</button>`;
          }
        } else if (!isHardProtected) {
          actionBtns += `<button class="btn btn-ghost btn-xs" data-ov-uid="${esc(r.uid)}" data-ov-act="RELEASE">改为待放生</button>`;
        } else {
          actionBtns += `<span class="hint-xs">🔒 强制保护</span>`;
        }

        return `
          <tr class="row-${d.action.toLowerCase()}">
            <td>${thumbUrl ? `<img class="thumb" src="${thumbUrl}" loading="lazy" />` : ""}</td>
            <td>
              <div style="font-weight:600">${esc(r.box_label || r.box_num)}</div>
              <div class="hint-xs">第${r.row + 1}行 第${r.col + 1}列</div>
            </td>
            <td>
              <div><span class="sp-name">${esc(r.species_name || `未识别(${r.raw_name_ocr})`)}</span><span class="sp-stage">${r.stage ? `阶${r.stage}` : ""}</span></div>
              <div class="tag-row">${tags.join("")}</div>
            </td>
            <td style="font-weight:700">${r.total_score || 0}</td>
            <td><div class="stat-grid">${statPills}</div></td>
            <td>
              <span class="act-pill act-${d.action.toLowerCase()}">${d.action}</span>
              <div class="cat-sub">${esc(CAT_ZH[d.category] || d.category)}</div>
            </td>
            <td class="reason-cell">${(d.reasons || []).map(esc).join("<br>")}</td>
            <td><div class="action-col">${actionBtns}</div></td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll("[data-ov-uid]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await apiPost("/api/runs/override", {
            run_id: detail.run_id,
            uid: btn.dataset.ovUid,
            action: btn.dataset.ovAct,
          });
          if (!res.ok) {
            toast(res.error || "操作被拒绝", "err");
            return;
          }
          await loadRunDetail(detail.run_id);
          toast(btn.dataset.ovAct === "KEEP" ? "已将该奇波改为手动保留" : btn.dataset.ovAct === "RELEASE" ? "已改为待放生" : "已恢复默认规则判定", "ok");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    });

    tbody.querySelectorAll("[data-wl-add]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await addCustomWhitelistName(btn.dataset.wlAdd);
      });
    });

    $("audit-page-info").textContent = `显示 ${rows.length === 0 ? 0 : start + 1}-${Math.min(start + slice.length, rows.length)} / 共 ${rows.length} 条（第 ${state.auditPage}/${totalPages} 页）`;
    $("btn-page-prev").disabled = state.auditPage <= 1;
    $("btn-page-next").disabled = state.auditPage >= totalPages;
    $("btn-page-all").textContent = state.auditShowAll ? "恢复分页" : "显示全部";
  }

  // ---- Whitelist Page ----
  async function loadCatalog() {
    try {
      const res = await apiGet("/api/catalog");
      state.catalog = res.items || [];
      renderWhitelistGrid();
    } catch (err) {
      toast(`加载奇波图鉴失败: ${err.message}`, "err");
    }
  }

  async function addCustomWhitelistName(name) {
    const clean = String(name || "").trim();
    if (!clean || !state.rules) return;
    const wl = structuredClone(state.rules.whitelist);
    if (!wl.custom_names.includes(clean)) wl.custom_names.push(clean);
    wl.exclude_names = (wl.exclude_names || []).filter((x) => x !== clean);
    try {
      const res = await apiPost("/api/rules", { patch: { whitelist: wl }, save: true });
      state.rules = res.rules;
      state.draftRules = structuredClone(res.rules);
      updateSidebarBadges();
      renderWhitelistGrid();
      if (state.currentRunId) {
        await apiPost("/api/runs/replan", { run_id: state.currentRunId });
        await loadRunDetail(state.currentRunId);
      }
      toast(`已将「${clean}」加入保护白名单并重算方案`, "ok");
    } catch (err) {
      toast(`更新白名单失败: ${err.message}`, "err");
    }
  }

  async function updateWhitelistMutation(mutator, msg) {
    const wl = structuredClone(state.rules.whitelist);
    mutator(wl);
    try {
      const res = await apiPost("/api/rules", { patch: { whitelist: wl }, save: true });
      state.rules = res.rules;
      state.draftRules = structuredClone(res.rules);
      updateSidebarBadges();
      renderWhitelistGrid();
      if (state.currentRunId) {
        await apiPost("/api/runs/replan", { run_id: state.currentRunId });
        await loadRunDetail(state.currentRunId);
      }
      toast(msg, "ok");
    } catch (err) {
      toast(`更新白名单失败: ${err.message}`, "err");
    }
  }

  function renderWhitelistGrid() {
    if (!state.rules || state.catalog.length === 0) return;
    const wl = state.rules.whitelist;
    const mythSet = new Set(wl.mythical_names || []);
    const charSet = new Set(wl.char_and_story_names || []);
    const eggSet = new Set(wl.uncatchable_egg_names || []);
    const customSet = new Set(wl.custom_names || []);
    const exclSet = new Set(wl.exclude_names || []);
    const q = state.wlSearch.trim().toLowerCase();

    const items = state.catalog.filter((k) => {
      const n = k.name;
      const isMyth = mythSet.has(n);
      const isChar = charSet.has(n);
      const isEgg = eggSet.has(n);
      const isBuiltIn = isMyth || isChar || isEgg;
      const isCustom = customSet.has(n);
      const isExcl = exclSet.has(n);
      const isProtected = (isBuiltIn || isCustom) && !isExcl;

      if (state.wlFilter === "PROTECTED" && !isProtected) return false;
      if (state.wlFilter === "CUSTOM" && !isCustom) return false;
      if (state.wlFilter === "MYTHICAL" && !isMyth) return false;
      if (state.wlFilter === "EGG" && !isEgg) return false;
      if (state.wlFilter === "CHAR" && !isChar) return false;
      if (state.wlFilter === "EXCLUDED" && !isExcl) return false;
      if (q) {
        const hay = `${k.name} ${k.pet_id} ${k.evo_group_name}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const grid = $("wl-grid");
    grid.innerHTML = items
      .map((k) => {
        const n = k.name;
        const isMyth = mythSet.has(n);
        const isChar = charSet.has(n);
        const isEgg = eggSet.has(n);
        const isBuiltIn = isMyth || isChar || isEgg;
        const isCustom = customSet.has(n);
        const isExcl = exclSet.has(n);
        const isProtected = (isBuiltIn || isCustom) && !isExcl;

        let tagHtml = "";
        if (isExcl) tagHtml = '<span class="badge b-flash">已排除</span>';
        else if (isMyth) tagHtml = '<span class="badge b-shiny">幻兽</span>';
        else if (isEgg) tagHtml = '<span class="badge b-wl">蛋池限定</span>';
        else if (isChar) tagHtml = '<span class="badge b-deploy">角色/剧情</span>';
        else if (isCustom) tagHtml = '<span class="badge b-manual">自定义保护</span>';

        let btnHtml = "";
        if (isExcl) {
          btnHtml = `<button class="btn btn-keep-soft btn-xs" data-wl-restore="${esc(n)}">恢复保护</button>`;
        } else if (isCustom) {
          btnHtml = `<button class="btn btn-ghost btn-xs" data-wl-rm="${esc(n)}">移出自定义</button>`;
        } else if (isBuiltIn) {
          btnHtml = `<button class="btn btn-ghost btn-xs" data-wl-excl="${esc(n)}">排除保护</button>`;
        } else {
          btnHtml = `<button class="btn btn-secondary btn-xs" data-wl-add-card="${esc(n)}">+ 加入保护</button>`;
        }

        const iconUrl = k.pixel_icon ? `/assets/pixel_icons/${encodeURIComponent(k.pixel_icon)}` : "";
        return `
          <div class="wl-card ${isExcl ? "excluded" : isProtected ? "protected" : ""}">
            ${iconUrl ? `<img class="wl-icon" src="${iconUrl}" loading="lazy" />` : `<div class="wl-icon"></div>`}
            <div class="wl-info">
              <div class="wl-name" title="${esc(n)}">${esc(n)} <span class="sp-stage">阶${k.stage} · 稀${k.rare_tier}</span></div>
              <div class="wl-meta">${esc(k.evo_group_name || `ID ${k.pet_id}`)}</div>
              <div class="wl-actions">${tagHtml}${btnHtml}</div>
            </div>
          </div>`;
      })
      .join("");

    grid.querySelectorAll("[data-wl-add-card]").forEach((b) =>
      b.addEventListener("click", () => addCustomWhitelistName(b.dataset.wlAddCard))
    );
    grid.querySelectorAll("[data-wl-rm]").forEach((b) =>
      b.addEventListener("click", () =>
        updateWhitelistMutation(
          (w) => {
            w.custom_names = (w.custom_names || []).filter((x) => x !== b.dataset.wlRm);
          },
          `已将「${b.dataset.wlRm}」移出自定义白名单`
        )
      )
    );
    grid.querySelectorAll("[data-wl-excl]").forEach((b) =>
      b.addEventListener("click", () =>
        updateWhitelistMutation(
          (w) => {
            if (!w.exclude_names.includes(b.dataset.wlExcl)) w.exclude_names.push(b.dataset.wlExcl);
          },
          `已排除内置白名单「${b.dataset.wlExcl}」`
        )
      )
    );
    grid.querySelectorAll("[data-wl-restore]").forEach((b) =>
      b.addEventListener("click", () =>
        updateWhitelistMutation(
          (w) => {
            w.exclude_names = (w.exclude_names || []).filter((x) => x !== b.dataset.wlRestore);
          },
          `已恢复「${b.dataset.wlRestore}」的白名单保护`
        )
      )
    );
  }

  // ---- History & Diagnostics ----
  function renderHistoryTable() {
    if (state.runs.length === 0) {
      $("history-empty").classList.remove("hidden");
      $("history-table-wrap").classList.add("hidden");
      return;
    }
    $("history-empty").classList.add("hidden");
    $("history-table-wrap").classList.remove("hidden");
    $("history-tbody").innerHTML = state.runs
      .map((r) => {
        const s = r.summary;
        const statTxt = s
          ? `保留 ${s.keep} / 陪练 ${s.fodder} / <strong style="color:#dc2626">放生 ${s.release}</strong> / 复核 ${s.review}`
          : "尚未生成方案";
        return `
          <tr>
            <td style="font-weight:700">${esc(r.run_id)}${r.run_id === state.currentRunId ? ' <span class="badge b-manual">当前</span>' : ""}</td>
            <td>${esc(r.scanned_at || "-")}</td>
            <td>${r.count} 只</td>
            <td>${statTxt}</td>
            <td>${r.override_count || 0} 处</td>
            <td>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button class="btn btn-primary btn-xs" data-hist-load="${esc(r.run_id)}">载入工作台</button>
                <button class="btn btn-ghost btn-xs" data-hist-open="${esc(r.run_id)}">HTML报告</button>
                <button class="btn btn-danger-soft btn-xs" data-hist-del="${esc(r.run_id)}">删除</button>
              </div>
            </td>
          </tr>`;
      })
      .join("");

    $("history-tbody").querySelectorAll("[data-hist-load]").forEach((b) =>
      b.addEventListener("click", async () => {
        await loadRunDetail(b.dataset.histLoad);
        switchTab("workbench");
        toast(`已载入扫描记录 ${b.dataset.histLoad}`, "ok");
      })
    );
    $("history-tbody").querySelectorAll("[data-hist-open]").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          await apiPost("/api/runs/open-report", { run_id: b.dataset.histOpen });
        } catch (err) {
          toast(err.message, "err");
        }
      })
    );
    $("history-tbody").querySelectorAll("[data-hist-del]").forEach((b) =>
      b.addEventListener("click", async () => {
        const rid = b.dataset.histDel;
        if (!confirm(`确定删除本地扫描记录 ${rid}（含缩略图与报告）吗？`)) return;
        try {
          const res = await apiPost("/api/runs/delete", { run_id: rid });
          if (!res.ok) throw new Error(res.error);
          toast(`已删除记录 ${rid}`, "ok");
          await loadRuns(true);
        } catch (err) {
          toast(err.message, "err");
        }
      })
    );
  }

  // ---- Background Job Polling ----
  function startJobPolling() {
    if (state.jobTimer) clearInterval(state.jobTimer);
    state.jobTimer = setInterval(pollJobStatus, 450);
    pollJobStatus();
  }

  async function pollJobStatus() {
    try {
      const res = await apiGet(`/api/jobs/status?since_seq=${state.lastSeq}`);
      const job = res.job;
      if (!job || job.status === "idle") return;

      $("job-banner").classList.remove("hidden");
      const dot = $("job-status-dot");
      const bar = $("job-progress-bar");
      const logBox = $("job-log-box");

      if (res.events && res.events.length > 0) {
        state.lastSeq = res.next_seq;
        for (const ev of res.events) {
          const line = document.createElement("div");
          line.className = ev.level === "warn" ? "log-line-warn" : ev.level === "error" ? "log-line-error" : "";
          line.textContent = `[${ev.ts || ""}] ${ev.message || ""}`;
          logBox.appendChild(line);
        }
        logBox.scrollTop = logBox.scrollHeight;
      }

      const kindLbl = job.kind === "scan" ? "仓库扫描" : "半自动放生勾选";
      if (job.status === "running") {
        dot.className = "dot dot-run";
        $("job-title").textContent = `正在执行：${kindLbl} (${job.box_label || job.box_num || job.phase})`;
        $("btn-cancel-job").classList.remove("hidden");
        $("btn-dismiss-job").classList.add("hidden");
        $("btn-start-scan").disabled = true;
        $("btn-start-execute").disabled = true;
        if (job.total > 0) {
          const pct = Math.min(100, Math.round((job.current / job.total) * 100));
          bar.style.width = `${pct}%`;
          $("job-progress-text").textContent = `${job.current} / ${job.total} (${pct}%)`;
        } else {
          bar.style.width = "35%";
          $("job-progress-text").textContent = job.current > 0 ? `已扫描 ${job.current} 只` : "进行中...";
        }
      } else {
        clearInterval(state.jobTimer);
        state.jobTimer = null;
        $("btn-cancel-job").classList.add("hidden");
        $("btn-dismiss-job").classList.remove("hidden");
        $("btn-start-scan").disabled = false;

        if (job.status === "done") {
          dot.className = "dot dot-ok";
          bar.style.width = "100%";
          if (job.kind === "scan") {
            const s = job.result?.summary;
            $("job-title").textContent = `扫描完成！共 ${s?.total ?? 0} 只（待放生 ${s?.release ?? 0} 只）`;
            $("job-progress-text").textContent = `记录 ${job.run_id}`;
            toast("全箱扫描完成，请审核清单！", "ok");
            await loadRuns(false);
            if (job.run_id) await loadRunDetail(job.run_id);
          } else {
            const st = job.result?.stats || {};
            $("job-title").textContent = `勾选完成！脚本确认 ${st.release_selected ?? 0} 只 / 游戏界面已选 ${st.in_game_selected_count ?? "-"} 只`;
            $("job-progress-text").textContent = "请切回游戏窗口核对后手动点击【确认放生】";
            toast("勾选完成！请回到游戏核对后手动确认放生。", "ok");
            renderWorkbenchAudit();
          }
        } else if (job.status === "cancelled") {
          dot.className = "dot dot-warn";
          $("job-title").textContent = `${kindLbl}已中止`;
          $("job-progress-text").textContent = job.error || "用户已急停";
          toast(job.error || "任务已安全中止", "warn");
          renderWorkbenchAudit();
        } else {
          dot.className = "dot dot-err";
          $("job-title").textContent = `${kindLbl}失败 / 安全拦截`;
          $("job-progress-text").textContent = job.error || "发生错误";
          toast(job.error || "任务执行出错", "err");
          renderWorkbenchAudit();
        }
      }
    } catch {
      // Ignore transient poll error
    }
  }

  // ---- Wire Events ----
  function bindEvents() {
    document.querySelectorAll(".nav-item").forEach((b) =>
      b.addEventListener("click", () => switchTab(b.dataset.tab))
    );

    $("btn-refresh-env").addEventListener("click", refreshEnv);
    $("btn-relaunch-admin").addEventListener("click", async () => {
      const btn = $("btn-relaunch-admin");
      btn.disabled = true;
      try {
        const res = await apiPost("/api/relaunch-admin");
        if (res.ok && res.closing) {
          toast("已启动管理员窗口，正在自动关闭当前窗口...", "ok");
          return;
        }
        if (res.ok && res.already_admin) {
          toast("当前已处于管理员权限。", "ok");
          await refreshEnv();
          return;
        }
        if (res.ok) {
          toast("已发起管理员重启请求，新窗口打开后可关闭当前窗口。", "ok");
          return;
        }
        toast(res.error || "管理员提权请求已取消或失败。", "warn");
        btn.disabled = false;
      } catch (err) {
        toast(`管理员重启失败: ${err.message}`, "err");
        btn.disabled = false;
      }
    });

    $("active-run-select").addEventListener("change", (e) => {
      if (e.target.value) loadRunDetail(e.target.value);
    });
    $("btn-open-config-dir").addEventListener("click", () => apiPost("/api/open-folder", { target: "config" }));
    $("btn-open-runs-dir").addEventListener("click", () => apiPost("/api/open-folder", { target: "runs" }));

    // Scan
    $("btn-start-scan").addEventListener("click", async () => {
      await refreshEnv();
      if (!state.env?.window?.found) {
        toast("未检测到《蓝色星原：旅谣》游戏窗口，请先打开游戏并进入奇波小屋！", "err");
        return;
      }
      $("job-log-box").innerHTML = "";
      state.lastSeq = 0;
      const res = await apiPost("/api/jobs/scan", {
        max_boxes: parseInt($("scan-max-boxes").value || "50", 10),
        prescan_release: $("scan-prescan").checked,
      });
      if (!res.ok) {
        toast(res.error || "启动扫描失败", "err");
        return;
      }
      startJobPolling();
    });

    // Execute confirmation modal
    $("btn-start-execute").addEventListener("click", async () => {
      await refreshEnv();
      if (!state.env?.window?.found) {
        toast("未检测到游戏窗口！", "err");
        return;
      }
      const s = state.runDetail?.summary;
      if (!s) return;
      const withLock = $("exec-with-lock").checked;
      $("exec-modal-body").innerHTML =
        `<div>即将基于记录 <strong>${esc(state.currentRunId)}</strong> 执行：</div>` +
        `<ul style="margin:8px 0;padding-left:18px">` +
        `<li>待勾选放生奇波：<strong>${s.release} 只</strong>（稀有 ${s.rare} / 白名单 ${s.whitelist} / 家园出战 ${s.deployed} / 复核 ${s.review} 均受保护）</li>` +
        `<li>给保留奇波自动上锁：<strong>${withLock ? "开启" : "关闭（默认）"}</strong></li>` +
        `</ul>`;
      $("exec-modal").classList.remove("hidden");
    });

    $("btn-modal-cancel").addEventListener("click", () => $("exec-modal").classList.add("hidden"));
    $("btn-modal-confirm").addEventListener("click", async () => {
      $("exec-modal").classList.add("hidden");
      $("job-log-box").innerHTML = "";
      state.lastSeq = 0;
      const res = await apiPost("/api/jobs/execute", {
        run_id: state.currentRunId,
        do_lock: $("exec-with-lock").checked,
        do_release: true,
      });
      if (!res.ok) {
        toast(res.error || "启动勾选失败", "err");
        return;
      }
      startJobPolling();
    });

    $("btn-cancel-job").addEventListener("click", async () => {
      const res = await apiPost("/api/jobs/cancel");
      toast(res.message || "已发送停止信号", "warn");
    });
    $("btn-dismiss-job").addEventListener("click", () => $("job-banner").classList.add("hidden"));
    $("btn-toggle-log").addEventListener("click", () => {
      state.logExpanded = !state.logExpanded;
      $("job-log-box").classList.toggle("hidden", !state.logExpanded);
      $("btn-toggle-log").textContent = state.logExpanded ? "收起日志" : "展开日志";
    });

    // Workbench Audit Controls
    $("btn-replan-now").addEventListener("click", async () => {
      if (!state.currentRunId) return;
      try {
        await apiPost("/api/runs/replan", { run_id: state.currentRunId });
        await loadRunDetail(state.currentRunId);
        toast("已按最新规则重算整理方案", "ok");
      } catch (err) {
        toast(err.message, "err");
      }
    });
    $("btn-open-html-report").addEventListener("click", async () => {
      if (!state.currentRunId) return;
      try {
        await apiPost("/api/runs/open-report", { run_id: state.currentRunId });
      } catch (err) {
        toast(err.message, "err");
      }
    });

    const setAuditFilter = (f) => {
      state.auditFilter = f;
      state.auditPage = 1;
      document.querySelectorAll("#kpi-grid .kpi-card").forEach((c) => c.classList.toggle("active", c.dataset.filter === f));
      document.querySelectorAll("#audit-chips .chip").forEach((c) => c.classList.toggle("active", c.dataset.filter === f));
      renderWorkbenchAudit();
    };
    document.querySelectorAll("#kpi-grid .kpi-card").forEach((c) =>
      c.addEventListener("click", () => setAuditFilter(c.dataset.filter))
    );
    document.querySelectorAll("#audit-chips .chip").forEach((c) =>
      c.addEventListener("click", () => setAuditFilter(c.dataset.filter))
    );
    $("audit-box-filter").addEventListener("change", (e) => {
      state.auditBox = e.target.value;
      state.auditPage = 1;
      renderWorkbenchAudit();
    });
    $("audit-search").addEventListener("input", (e) => {
      state.auditSearch = e.target.value;
      state.auditPage = 1;
      renderWorkbenchAudit();
    });
    $("btn-page-prev").addEventListener("click", () => {
      if (state.auditPage > 1) {
        state.auditPage -= 1;
        renderWorkbenchAudit();
      }
    });
    $("btn-page-next").addEventListener("click", () => {
      state.auditPage += 1;
      renderWorkbenchAudit();
    });
    $("btn-page-all").addEventListener("click", () => {
      state.auditShowAll = !state.auditShowAll;
      state.auditPage = 1;
      renderWorkbenchAudit();
    });

    // Strategy form live preview listeners
    [
      "st-rec-min",
      "st-rec-k",
      "st-nonrec-min",
      "st-nonrec-k",
      "st-only-highest",
      "st-cover-rare",
      "st-merge-stages",
      "st-exclude-special",
      "st-ranking-mode",
      "st-min-rare-tier",
      "st-rare-anchor",
      "st-rare-fodder",
      "st-auto-lock",
    ].forEach((id) => {
      $(id).addEventListener("change", () => {
        readStrategyFormToDraft();
        scheduleRulePreview();
      });
    });

    $("btn-save-strategy").addEventListener("click", saveStrategy);
    $("btn-revert-strategy").addEventListener("click", () => {
      state.draftRules = structuredClone(state.rules);
      renderStrategyPage();
      scheduleRulePreview();
      toast("已放弃未保存的策略修改");
    });
    $("btn-reset-rules").addEventListener("click", async () => {
      if (!confirm("确定将策略与保护白名单恢复为软件默认配置（方案 2）吗？")) return;
      const res = await apiPost("/api/rules/reset");
      state.rules = res.rules;
      state.draftRules = structuredClone(res.rules);
      state.activePreset = res.active_preset;
      renderStrategyPage();
      updateSidebarBadges();
      if (state.currentRunId) {
        await apiPost("/api/runs/replan", { run_id: state.currentRunId });
        await loadRunDetail(state.currentRunId);
      }
      toast("已恢复默认配置（方案 2）", "ok");
    });

    // Whitelist tab
    document.querySelectorAll("#wl-chips .chip").forEach((c) =>
      c.addEventListener("click", () => {
        state.wlFilter = c.dataset.wlFilter;
        document.querySelectorAll("#wl-chips .chip").forEach((x) => x.classList.toggle("active", x === c));
        renderWhitelistGrid();
      })
    );
    $("wl-search").addEventListener("input", (e) => {
      state.wlSearch = e.target.value;
      renderWhitelistGrid();
    });
    $("btn-wl-manual-add").addEventListener("click", async () => {
      const inp = $("wl-manual-input");
      if (!inp.value.trim()) return;
      await addCustomWhitelistName(inp.value);
      inp.value = "";
    });

    // History & Diagnostics
    $("btn-refresh-runs").addEventListener("click", () => loadRuns(false));
    $("btn-pick-image").addEventListener("click", async () => {
      const res = await apiPost("/api/diag/pick-image");
      if (res.path) $("diag-img-path").value = res.path;
    });
    $("btn-run-diag").addEventListener("click", async () => {
      const imgPath = $("diag-img-path").value.trim();
      if (!imgPath) {
        toast("请先选择或输入截图文件路径", "warn");
        return;
      }
      const out = $("diag-output");
      out.classList.remove("hidden");
      out.textContent = "正在运行 OCR 与视觉识别...";
      try {
        const res = await apiPost("/api/diag/test-image", {
          image_path: imgPath,
          row: parseInt($("diag-row").value || "0", 10),
          col: parseInt($("diag-col").value || "0", 10),
        });
        out.textContent = JSON.stringify(res, null, 2);
      } catch (err) {
        out.textContent = `识别失败: ${err.message}`;
      }
    });
  }

  // ---- Bootstrap ----
  async function init() {
    bindEvents();
    await Promise.all([refreshEnv(), loadRules(), loadRuns(true)]);
    const initTab = new URLSearchParams(window.location.search).get("tab");
    if (initTab && ["workbench", "strategy", "whitelist", "history"].includes(initTab)) {
      switchTab(initTab);
      if (initTab === "strategy") scheduleRulePreview();
    }
    // Periodically refresh window status every 6 seconds when idle
    setInterval(() => {
      if (!state.jobTimer) refreshEnv();
    }, 6000);
  }

  init();
})();
