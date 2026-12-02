/**
 * CoDesk Desktop Pet & Companion Workspace UI Controller
 * Works seamlessly inside Tauri v2 (transparent always-on-top pet + expandable drawer)
 * and standalone in any desktop browser at http://127.0.0.1:8895.
 */
(() => {
  "use strict";

  const PET_CAPTIONS = {
    IDLE: "点击桌宠或下方按钮开始陪伴会话",
    COMPANION_QUIET: "安静陪伴中 · 仅在显著变化时记录",
    NOTING_DIFF: "捕捉到语义变化 · 正在整理三层胶囊",
    UNKNOWN_REST: "UNKNOWN · 画面静默或离屏，不臆测专注度",
    SPEAKING_CUE: "克制轻提示 · 可随时忽略或展开对话",
    CELEBRATE: "沉淀已确认 · 已写入今日个人知识库",
  };

  const state = {
    isTauri: Boolean(window.__TAURI__ && window.__TAURI__.core),
    backendUrl:
      window.location.protocol === "http:" || window.location.protocol === "https:"
        ? window.location.origin
        : "http://127.0.0.1:8895",
    drawerOpen: true,
    petSkin: localStorage.getItem("codesk_pet_skin") || "cat", // "cat" | "orb"
    alwaysOnTop: true,
    sessionStatus: "idle", // "idle" | "active" | "paused" | "ended"
    activeSec: 0,
    petState: "IDLE",
    dailyGoal: "",
    captureMode: "pixel_only",
    strategy: "auto",
    capsules: [],
    capsuleFilter: "all",
    traces: [],
    traceFilter: "ALL",
    chatMessages: [],
    dailyReport: null,
    ws: null,
    wsRetryMs: 1200,
    wsTimer: null,
    clockTimer: null,
    toastTimer: null,
  };

  // ================= DOM References =================
  const $ = (id) => document.getElementById(id);
  const dom = {
    body: document.body,
    petStage: $("pet-stage"),
    wsDot: $("ws-dot"),
    petStatePill: $("pet-state-pill"),
    btnPetSkin: $("btn-pet-skin"),
    btnPinTop: $("btn-pin-top"),
    btnToggleDrawer: $("btn-toggle-drawer"),
    goalChip: $("goal-chip"),
    goalChipText: $("goal-chip-text"),
    goalEditor: $("goal-editor"),
    goalInput: $("goal-input"),
    btnGoalCancel: $("btn-goal-cancel"),
    petAvatarBtn: $("pet-avatar-btn"),
    petCatSvg: $("pet-cat-svg"),
    petOrbView: $("pet-orb-view"),
    pupilLeft: $("pupil-left"),
    pupilRight: $("pupil-right"),
    orbPupil: $("orb-pupil"),
    petSpeechBubble: $("pet-speech-bubble"),
    petSpeechText: $("pet-speech-text"),
    btnSpeechDismiss: $("btn-speech-dismiss"),
    petCaption: $("pet-caption"),
    btnSessionPrimary: $("btn-session-primary"),
    btnSessionEnd: $("btn-session-end"),
    activeClock: $("active-clock"),
    selectCaptureMode: $("select-capture-mode"),
    selectStrategy: $("select-strategy"),
    badgeCapsules: $("badge-capsules"),
    badgeTrace: $("badge-trace"),
    capsulesList: $("capsules-list"),
    capsuleFilters: $("capsule-filters"),
    btnRefreshState: $("btn-refresh-state"),
    chatFeed: $("chat-feed"),
    chatQuickPrompts: $("chat-quick-prompts"),
    chatForm: $("chat-form"),
    chatInput: $("chat-input"),
    btnChatSend: $("btn-chat-send"),
    btnRefreshReport: $("btn-refresh-report"),
    reportDatePill: $("report-date-pill"),
    reportGoalText: $("report-goal-text"),
    reportProgressFill: $("report-progress-fill"),
    metricSessions: $("metric-sessions"),
    metricConfirmed: $("metric-confirmed"),
    metricPending: $("metric-pending"),
    metricActiveMin: $("metric-active-min"),
    reportLearningsList: $("report-learnings-list"),
    reportStoppointsList: $("report-stoppoints-list"),
    reportResumptionBox: $("report-resumption-box"),
    privacyForm: $("privacy-form"),
    privacyReason: $("privacy-reason"),
    privacyWindow: $("privacy-window"),
    privacyReceiptBox: $("privacy-receipt-box"),
    traceFilters: $("trace-filters"),
    traceRail: $("trace-rail"),
    btnClearTrace: $("btn-clear-trace"),
    sliceLightbox: $("slice-lightbox"),
    lightboxBackdrop: $("lightbox-backdrop"),
    lightboxClose: $("lightbox-close"),
    lightboxImg: $("lightbox-img"),
    lightboxCaption: $("lightbox-caption"),
    toast: $("toast"),
  };

  // ================= Utility Helpers =================

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatClock(totalSeconds) {
    const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    const hrs = Math.floor(sec / 3600);
    const mins = Math.floor((sec % 3600) / 60);
    const rem = sec % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return hrs > 0 ? `${pad(hrs)}:${pad(mins)}:${pad(rem)}` : `${pad(mins)}:${pad(rem)}`;
  }

  function showToast(message) {
    if (!dom.toast) return;
    dom.toast.textContent = message;
    dom.toast.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      dom.toast.classList.add("hidden");
    }, 2800);
  }

  async function apiRequest(path, options = {}) {
    const url = `${state.backendUrl.replace(/\/$/, "")}${path}`;
    const res = await fetch(url, {
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {}),
      },
      ...options,
    });
    const text = await res.text();
    let payload = {};
    try {
      payload = text ? JSON.parse(text) : {};
    } catch {
      payload = { raw: text };
    }
    if (!res.ok) {
      const err = new Error(payload.detail || payload.message || `HTTP ${res.status}`);
      err.status = res.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  async function tauriInvoke(cmd, args = {}) {
    if (!state.isTauri) return null;
    try {
      return await window.__TAURI__.core.invoke(cmd, args);
    } catch (err) {
      console.warn(`[CoDesk] Tauri invoke ${cmd} failed:`, err);
      return null;
    }
  }

  // ================= Tauri & Window Mode Integration =================

  async function initTauriBridge() {
    if (!state.isTauri) return;
    dom.body.classList.add("is-tauri");
    const backendUrl = await tauriInvoke("get_backend_url");
    if (backendUrl && typeof backendUrl === "string") {
      state.backendUrl = backendUrl;
    }
    // Start in compact pet mode when launched inside Tauri shell
    setDrawerOpen(false, true);

    if (window.__TAURI__.event && window.__TAURI__.event.listen) {
      window.__TAURI__.event.listen("codesk://toggle-drawer", () => {
        setDrawerOpen(!state.drawerOpen, true);
      });
      window.__TAURI__.event.listen("codesk://toggle-session", () => {
        handlePrimarySessionAction();
      });
      window.__TAURI__.event.listen("codesk://open-daily-report", () => {
        setDrawerOpen(true, true);
        switchTab("report");
        loadDailyReport();
      });
    }
  }

  function setDrawerOpen(open, syncTauri = true) {
    state.drawerOpen = Boolean(open);
    dom.body.classList.toggle("mode-drawer", state.drawerOpen);
    dom.body.classList.toggle("mode-pet", !state.drawerOpen);
    if (syncTauri && state.isTauri) {
      const mode = state.drawerOpen ? "drawer" : state.petSkin === "orb" ? "orb" : "pet";
      tauriInvoke("set_window_mode", { mode });
    }
  }

  function applyPetSkin(skin) {
    state.petSkin = skin === "orb" ? "orb" : "cat";
    localStorage.setItem("codesk_pet_skin", state.petSkin);
    const isOrb = state.petSkin === "orb";
    dom.petCatSvg.classList.toggle("hidden", isOrb);
    dom.petOrbView.classList.toggle("hidden", !isOrb);
    if (state.isTauri && !state.drawerOpen) {
      tauriInvoke("set_window_mode", { mode: isOrb ? "orb" : "pet" });
    }
  }

  // ================= Pet Eye Tracking & State =================

  function setupEyeTracking() {
    let targetX = 0;
    let targetY = 0;
    let currentX = 0;
    let currentY = 0;

    window.addEventListener("mousemove", (event) => {
      if (!dom.petAvatarBtn) return;
      const rect = dom.petAvatarBtn.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const dx = event.clientX - cx;
      const dy = event.clientY - cy;
      const dist = Math.hypot(dx, dy) || 1;
      const maxOffset = 4.2;
      const factor = Math.min(1, dist / 220) * maxOffset;
      targetX = (dx / dist) * factor;
      targetY = (dy / dist) * factor;
    });

    function animateEyes() {
      currentX += (targetX - currentX) * 0.16;
      currentY += (targetY - currentY) * 0.16;
      const svgTransform = `translate(${currentX.toFixed(2)}, ${currentY.toFixed(2)})`;
      if (dom.pupilLeft) dom.pupilLeft.setAttribute("transform", svgTransform);
      if (dom.pupilRight) dom.pupilRight.setAttribute("transform", svgTransform);
      if (dom.orbPupil) {
        dom.orbPupil.style.transform = `translate(${(currentX * 1.4).toFixed(2)}px, ${(currentY * 1.4).toFixed(2)}px)`;
      }
      requestAnimationFrame(animateEyes);
    }

    requestAnimationFrame(animateEyes);
  }

  function setPetState(nextState, cueText = "") {
    const normalized = String(nextState || "IDLE").toUpperCase();
    state.petState = normalized;
    dom.petStage.setAttribute("data-pet-state", normalized);
    dom.petStatePill.textContent = normalized;
    dom.petCaption.textContent = cueText || PET_CAPTIONS[normalized] || PET_CAPTIONS.IDLE;

    if (normalized === "SPEAKING_CUE" && cueText) {
      showSpeechBubble(cueText);
    }
  }

  function showSpeechBubble(text) {
    if (!text) return;
    dom.petSpeechText.textContent = text;
    dom.petSpeechBubble.classList.remove("hidden");
  }

  function hideSpeechBubble() {
    dom.petSpeechBubble.classList.add("hidden");
  }

  // ================= Session Controls & Clock =================

  function renderSessionControls() {
    dom.activeClock.textContent = formatClock(state.activeSec);
    dom.selectCaptureMode.value = state.captureMode;
    dom.selectStrategy.value = state.strategy;

    const status = String(state.sessionStatus || "idle").toLowerCase();
    if (status === "active" || status === "running") {
      dom.btnSessionPrimary.textContent = "暂停陪伴";
      dom.btnSessionEnd.classList.remove("hidden");
    } else if (status === "paused") {
      dom.btnSessionPrimary.textContent = "继续陪伴";
      dom.btnSessionEnd.classList.remove("hidden");
    } else {
      dom.btnSessionPrimary.textContent = "开始陪伴";
      dom.btnSessionEnd.classList.add("hidden");
    }

    if (state.dailyGoal) {
      dom.goalChipText.textContent = state.dailyGoal;
    } else {
      dom.goalChipText.textContent = "点击设定今日陪伴目标…";
    }
  }

  function startLocalClockTick() {
    clearInterval(state.clockTimer);
    state.clockTimer = setInterval(() => {
      const s = String(state.sessionStatus || "").toLowerCase();
      if (s === "active" || s === "running") {
        state.activeSec += 1;
        dom.activeClock.textContent = formatClock(state.activeSec);
      }
    }, 1000);
  }

  async function handlePrimarySessionAction() {
    const status = String(state.sessionStatus || "idle").toLowerCase();
    try {
      if (status === "active" || status === "running") {
        const res = await apiRequest("/api/session/pause", { method: "POST" });
        applyStateSnapshot(res);
        showToast("已暂停陪伴（暂停时段不计入活跃时钟）");
      } else if (status === "paused") {
        const res = await apiRequest("/api/session/resume", { method: "POST" });
        applyStateSnapshot(res);
        showToast("已恢复陪伴会话");
      } else {
        const res = await apiRequest("/api/session/start", {
          method: "POST",
          body: JSON.stringify({
            capture_mode: dom.selectCaptureMode.value,
            strategy: dom.selectStrategy.value,
            goal: state.dailyGoal || undefined,
          }),
        });
        applyStateSnapshot(res);
        showToast("陪伴会话已启动");
      }
    } catch (err) {
      showToast(`会话操作失败：${err.message}`);
    }
  }

  async function handleEndSession() {
    try {
      const res = await apiRequest("/api/session/end", { method: "POST" });
      applyStateSnapshot(res);
      showToast("会话已结束并生成认知沉淀");
      loadDailyReport();
    } catch (err) {
      showToast(`结束会话失败：${err.message}`);
    }
  }

  // ================= Normalization Helpers =================

  function normalizeCapsule(raw) {
    if (!raw || typeof raw !== "object") return null;
    const id = raw.capsule_id || raw.id || `cap-${Math.random().toString(36).slice(2, 8)}`;
    const isUnknown = Boolean(
      raw.is_unknown ||
        raw.epistemic_tier === "UNKNOWN" ||
        raw.tier === "UNKNOWN" ||
        String(raw.status || "").toUpperCase() === "UNKNOWN"
    );
    const confStatus = raw.conf_status || raw.confirmation_status || raw.status || "pending";
    const salience =
      raw.salience_score ?? raw.salience ?? raw.final_priority ?? raw.priority ?? null;
    const causalPath = Array.isArray(raw.obs_causal_path)
      ? raw.obs_causal_path
      : Array.isArray(raw.causal_path)
      ? raw.causal_path
      : [];
    const timestamps = Array.isArray(raw.obs_timestamps)
      ? raw.obs_timestamps
      : Array.isArray(raw.timestamps)
      ? raw.timestamps
      : [];
    const sliceSrc =
      raw.obs_slice_url ||
      raw.slice_url ||
      raw.evidence_slice_url ||
      raw.evidence_slice_b64 ||
      raw.obs_slice_path ||
      null;

    return {
      id,
      title: raw.title || raw.label || "未命名语义变化",
      isUnknown,
      confStatus: String(confStatus).toLowerCase(),
      salience: salience !== null && !Number.isNaN(Number(salience)) ? Number(salience) : null,
      causalPath,
      timestamps,
      dwellSec: raw.obs_dwell_sec ?? raw.dwell_sec ?? null,
      revisits: raw.obs_revisits ?? raw.revisits ?? raw.visit_count ?? null,
      obsSnippet: raw.obs_snippet || raw.observed_evidence || raw.obs_text || raw.obs || "",
      sliceSrc,
      infSummary: raw.inf_summary || raw.inferred_summary || raw.inf_text || raw.inf || "",
      infWhy: raw.inf_why_salient || raw.why_salient || "",
      confText: raw.conf_text || raw.confirmed_fact || raw.stop_point || "",
      confNextStep: raw.conf_next_step || raw.next_step || "",
      keyTerms: Array.isArray(raw.key_terms) ? raw.key_terms : [],
    };
  }

  function resolveSliceUrl(src) {
    if (!src) return null;
    if (src.startsWith("data:image/") || src.startsWith("http://") || src.startsWith("https://")) {
      return src;
    }
    if (src.startsWith("/")) {
      return `${state.backendUrl.replace(/\/$/, "")}${src}`;
    }
    return null;
  }

  // ================= Tab 1: Semantic Diff Capsules =================

  function upsertCapsule(raw) {
    const cap = normalizeCapsule(raw);
    if (!cap) return;
    const idx = state.capsules.findIndex((c) => c.id === cap.id);
    if (idx >= 0) {
      state.capsules[idx] = { ...state.capsules[idx], ...cap };
    } else {
      state.capsules.unshift(cap);
    }
    renderCapsules();
  }

  function renderCapsules() {
    const visible = state.capsules.filter((cap) => {
      if (cap.confStatus === "rejected" || cap.confStatus === "deleted") return false;
      if (state.capsuleFilter === "pending") return cap.confStatus === "pending";
      if (state.capsuleFilter === "confirmed") {
        return cap.confStatus === "confirmed" || cap.confStatus === "edited";
      }
      if (state.capsuleFilter === "unknown") return cap.isUnknown;
      return true;
    });

    const activeCount = state.capsules.filter(
      (c) => c.confStatus !== "rejected" && c.confStatus !== "deleted"
    ).length;
    dom.badgeCapsules.textContent = String(activeCount);

    if (visible.length === 0) {
      dom.capsulesList.innerHTML = `
        <div class="empty-state">
          <div class="empty-title">暂无符合条件的 Semantic Diff 胶囊</div>
          <p class="empty-desc">CoDesk 严格区分 OBS（屏幕观测）、INF（模型草案）、CONF（用户确认）与 UNKNOWN（静默/离屏）。</p>
        </div>
      `;
      return;
    }

    dom.capsulesList.innerHTML = visible
      .map((cap) => {
        const isConfirmed = cap.confStatus === "confirmed" || cap.confStatus === "edited";
        const cardClass = [
          "capsule-card",
          isConfirmed ? "is-confirmed" : "",
          cap.isUnknown ? "is-unknown" : "",
        ]
          .filter(Boolean)
          .join(" ");

        const tierBadges = [
          `<span class="pill pill-obs">OBS</span>`,
          cap.isUnknown
            ? `<span class="pill pill-unknown">UNKNOWN</span>`
            : `<span class="pill pill-inf">INF</span>`,
          isConfirmed ? `<span class="pill pill-conf">CONF</span>` : "",
          cap.salience !== null
            ? `<span class="salience-pill">Salience ${cap.salience.toFixed(2)}</span>`
            : "",
        ]
          .filter(Boolean)
          .join("");

        const causalHtml =
          cap.causalPath.length > 0
            ? `<div class="causal-breadcrumb">${cap.causalPath
                .map((node) => `<span class="causal-node">${escapeHtml(node)}</span>`)
                .join('<span class="causal-arrow">&rarr;</span>')}</div>`
            : "";

        const obsMetaParts = [];
        if (cap.timestamps.length > 0) obsMetaParts.push(cap.timestamps.join(" ~ "));
        if (cap.dwellSec !== null) obsMetaParts.push(`停留 ${Number(cap.dwellSec).toFixed(1)}s`);
        if (cap.revisits !== null) obsMetaParts.push(`回访 ${cap.revisits} 次`);

        const sliceUrl = resolveSliceUrl(cap.sliceSrc);
        const sliceHtml = sliceUrl
          ? `<div class="slice-preview-wrap">
               <img class="slice-thumb" src="${escapeHtml(sliceUrl)}" alt="局部高清证据切片" data-caption="${escapeHtml(cap.title)}" />
             </div>`
          : cap.sliceSrc
          ? `<div class="obs-meta">切片路径：${escapeHtml(cap.sliceSrc)}</div>`
          : "";

        const infBlock = cap.isUnknown
          ? `<div class="tier-row">
               <span class="pill pill-unknown">UNKNOWN</span>
               <div class="tier-content">画面持续静默或处于离屏状态，保留 UNKNOWN，不推断专注状态。</div>
             </div>`
          : `<div class="tier-row">
               <span class="pill pill-inf">INF</span>
               <div class="tier-content">
                 <div>${escapeHtml(cap.infSummary || "模型待补充摘要")}</div>
                 ${cap.infWhy ? `<div class="obs-meta">显著性依据：${escapeHtml(cap.infWhy)}</div>` : ""}
               </div>
             </div>`;

        const confBlock =
          cap.confText || cap.confNextStep
            ? `<div class="tier-row">
                 <span class="pill pill-conf">CONF</span>
                 <div class="tier-content">
                   ${cap.confText ? `<div><strong>停点/事实：</strong>${escapeHtml(cap.confText)}</div>` : ""}
                   ${cap.confNextStep ? `<div><strong>下一步：</strong>${escapeHtml(cap.confNextStep)}</div>` : ""}
                 </div>
               </div>`
            : "";

        return `
          <article class="${cardClass}" data-capsule-id="${escapeHtml(cap.id)}">
            <div class="capsule-header">
              <div class="capsule-title">${escapeHtml(cap.title)}</div>
              <div class="capsule-badges">${tierBadges}</div>
            </div>
            ${causalHtml}
            <div class="tier-row">
              <span class="pill pill-obs">OBS</span>
              <div class="tier-content">
                ${obsMetaParts.length ? `<div class="obs-meta">${escapeHtml(obsMetaParts.join(" · "))}</div>` : ""}
                <div>${escapeHtml(cap.obsSnippet || "已记录关键帧变化")}</div>
                ${sliceHtml}
              </div>
            </div>
            ${infBlock}
            ${confBlock}
            <div class="capsule-actions">
              <button class="btn btn-xs btn-confirm" data-action="confirm" data-id="${escapeHtml(cap.id)}">
                ${isConfirmed ? "已确认" : "确认"}
              </button>
              <button class="btn btn-xs btn-ghost" data-action="toggle-edit" data-id="${escapeHtml(cap.id)}">
                编辑停点与下一步
              </button>
              <button class="btn btn-xs btn-danger" data-action="delete" data-id="${escapeHtml(cap.id)}">
                删除
              </button>
            </div>
            <form class="capsule-editor hidden" data-editor-id="${escapeHtml(cap.id)}">
              <input
                type="text"
                class="field-input"
                name="conf_text"
                placeholder="用户确认事实 / 当前停点（例如：已完成消融表对比）"
                value="${escapeHtml(cap.confText || cap.infSummary || "")}"
              />
              <input
                type="text"
                class="field-input"
                name="conf_next_step"
                placeholder="下次回来第一步做什么（例如：补充 S2 对比图表）"
                value="${escapeHtml(cap.confNextStep || "")}"
              />
              <div class="goal-editor-actions">
                <button type="submit" class="btn btn-xs btn-primary">保存确认</button>
                <button type="button" class="btn btn-xs btn-ghost" data-action="cancel-edit" data-id="${escapeHtml(cap.id)}">取消</button>
              </div>
            </form>
          </article>
        `;
      })
      .join("");
  }

  async function confirmCapsule(capsuleId, payload) {
    try {
      const res = await apiRequest(`/api/capsule/${encodeURIComponent(capsuleId)}/confirm`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (res && res.capsule) {
        upsertCapsule(res.capsule);
      } else {
        const cap = state.capsules.find((c) => c.id === capsuleId);
        if (cap) {
          cap.confStatus = payload.status || (payload.action === "reject" ? "rejected" : "confirmed");
          if (payload.conf_text !== undefined) cap.confText = payload.conf_text;
          if (payload.conf_next_step !== undefined) cap.confNextStep = payload.conf_next_step;
          renderCapsules();
        }
      }
      if (payload.action === "reject" || payload.status === "rejected") {
        showToast("已删除该胶囊并更新认知过滤偏好");
      } else {
        setPetState("CELEBRATE", "已确认沉淀，写入今日知识库");
        showToast("已确认并写入今日知识库");
      }
    } catch (err) {
      showToast(`胶囊更新失败：${err.message}`);
    }
  }

  // ================= Tab 2: Zero-Context Companion Chat =================

  function appendChatMessage(role, content, metaLabel = "") {
    if (!content) return;
    const isUser = role === "user";
    const msgEl = document.createElement("div");
    msgEl.className = `chat-msg ${isUser ? "user" : "assistant"}`;
    msgEl.innerHTML = `
      <div class="chat-avatar">${isUser ? "我" : "Co"}</div>
      <div class="chat-bubble">
        <div class="chat-meta">${escapeHtml(metaLabel || (isUser ? "你" : "CoDesk · 零解释陪伴"))}</div>
        <div class="chat-body">${escapeHtml(content)}</div>
      </div>
    `;
    dom.chatFeed.appendChild(msgEl);
    dom.chatFeed.scrollTop = dom.chatFeed.scrollHeight;
  }

  async function sendChatMessage(text) {
    const clean = String(text || "").trim();
    if (!clean) return;
    appendChatMessage("user", clean);
    dom.chatInput.value = "";
    dom.btnChatSend.disabled = true;

    try {
      let res;
      try {
        res = await apiRequest("/api/chat", {
          method: "POST",
          body: JSON.stringify({ message: clean, text: clean }),
        });
      } catch (err) {
        if (err.status === 422) {
          res = await apiRequest("/api/chat", {
            method: "POST",
            body: JSON.stringify({ text: clean }),
          });
        } else {
          throw err;
        }
      }
      const reply =
        res.reply || res.response || res.content || res.message || res.answer || "已收到，正在结合上下文整理。";
      appendChatMessage("assistant", reply);
    } catch (err) {
      appendChatMessage("assistant", `暂时无法连接到陪伴对话服务：${err.message}`);
    } finally {
      dom.btnChatSend.disabled = false;
      dom.chatInput.focus();
    }
  }

  // ================= Tab 3: Daily Report & Privacy =================

  async function loadDailyReport() {
    try {
      const report = await apiRequest("/api/daily-report");
      state.dailyReport = report;
      renderDailyReport(report);
    } catch (err) {
      showToast(`获取今日日报失败：${err.message}`);
    }
  }

  function renderDailyReport(report) {
    if (!report || typeof report !== "object") return;
    dom.reportDatePill.textContent = report.date || report.day || "Today";

    const goalText =
      typeof report.daily_goal === "string"
        ? report.daily_goal
        : report.daily_goal?.text || report.daily_goal?.goal || report.goal || state.dailyGoal || "尚未设定今日目标";
    dom.reportGoalText.textContent = goalText;

    const confirmedList =
      report.confirmed_learnings || report.confirmed_facts || report.knowledge_entries || [];
    const stopPoints =
      report.unfinished_stoppoints || report.stop_points || report.pending_stoppoints || [];
    const progressPct =
      report.goal_progress_pct ??
      report.progress_pct ??
      (confirmedList.length + stopPoints.length > 0
        ? Math.round((confirmedList.length / (confirmedList.length + stopPoints.length)) * 100)
        : 0);

    dom.reportProgressFill.style.width = `${Math.max(0, Math.min(100, Number(progressPct) || 0))}%`;
    dom.metricSessions.textContent = String(report.session_count ?? report.sessions_count ?? 0);
    dom.metricConfirmed.textContent = String(confirmedList.length);
    dom.metricPending.textContent = String(stopPoints.length);
    const activeMin =
      report.total_active_minutes ??
      Math.round((Number(report.total_active_sec || state.activeSec) || 0) / 60);
    dom.metricActiveMin.textContent = `${activeMin}m`;

    if (confirmedList.length === 0) {
      dom.reportLearningsList.innerHTML = `<li class="report-list-empty">暂无已确认沉淀</li>`;
    } else {
      dom.reportLearningsList.innerHTML = confirmedList
        .map((item) => {
          const text =
            typeof item === "string"
              ? item
              : item.conf_text || item.summary || item.title || item.content || JSON.stringify(item);
          return `<li>${escapeHtml(text)}</li>`;
        })
        .join("");
    }

    if (stopPoints.length === 0) {
      dom.reportStoppointsList.innerHTML = `<li class="report-list-empty">暂无未完成停点</li>`;
    } else {
      dom.reportStoppointsList.innerHTML = stopPoints
        .map((item) => {
          if (typeof item === "string") return `<li>${escapeHtml(item)}</li>`;
          const title = item.title || item.stop_point || item.conf_text || "未完成停点";
          const next = item.conf_next_step || item.next_step || "";
          return `<li><strong>${escapeHtml(title)}</strong>${next ? `<br/>下一步：${escapeHtml(next)}` : ""}</li>`;
        })
        .join("");
    }

    const resumption =
      report.next_day_resumption || report.resumption_snapshot || report.resumption_summary || "";
    if (resumption) {
      dom.reportResumptionBox.textContent =
        typeof resumption === "string" ? resumption : JSON.stringify(resumption, null, 2);
      dom.reportResumptionBox.classList.remove("hidden");
    } else {
      dom.reportResumptionBox.classList.add("hidden");
    }
  }

  async function handlePrivacyRedact(event) {
    event.preventDefault();
    const reason = dom.privacyReason.value.trim();
    const windowMinutes = Number(dom.privacyWindow.value) || 15;
    try {
      const res = await apiRequest("/api/privacy/redact", {
        method: "POST",
        body: JSON.stringify({
          reason: reason || "user_manual_redaction",
          keywords: reason ? reason.split(/[,，\s]+/).filter(Boolean) : [],
          window_minutes: windowMinutes,
        }),
      });
      dom.privacyReceiptBox.textContent = JSON.stringify(res.receipt || res, null, 2);
      dom.privacyReceiptBox.classList.remove("hidden");
      showToast("隐私抹除与硬删除已执行，回执已生成");
      dom.privacyReason.value = "";
    } catch (err) {
      showToast(`隐私抹除失败：${err.message}`);
    }
  }

  // ================= Tab 4: Harness Trace (DeepSeek-style) =================

  function pushTraceSpan(span) {
    if (!span || typeof span !== "object") return;
    const id = span.span_id || span.id || `sp-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    if (state.traces.some((t) => t.span_id === id)) return;
    state.traces.unshift({
      span_id: id,
      kind: String(span.kind || "SENSING").toUpperCase(),
      title: span.title || span.stage || "Trace Span",
      summary: span.summary || "",
      clock: span.clock || new Date().toTimeString().slice(0, 8),
      duration_ms: span.duration_ms ?? 0,
      payload: span.payload ?? {},
    });
    if (state.traces.length > 200) {
      state.traces.length = 200;
    }
    renderTraces();
  }

  function renderTraces() {
    dom.badgeTrace.textContent = String(state.traces.length);
    const filtered =
      state.traceFilter === "ALL"
        ? state.traces
        : state.traces.filter((t) => t.kind === state.traceFilter);

    if (filtered.length === 0) {
      dom.traceRail.innerHTML = `
        <div class="empty-state">
          <div class="empty-title">暂无 ${escapeHtml(state.traceFilter)} Trace 事件</div>
          <p class="empty-desc">等待 AgentHarness 上下游编排实时上报 Span。</p>
        </div>
      `;
      return;
    }

    dom.traceRail.innerHTML = filtered
      .map((span) => {
        const dur = Number(span.duration_ms || 0).toFixed(1);
        const payloadText = JSON.stringify(span.payload || {}, null, 2);
        return `
          <div class="trace-item" data-kind="${escapeHtml(span.kind)}">
            <button type="button" class="trace-head" data-trace-toggle="${escapeHtml(span.span_id)}">
              <span class="trace-kind-badge">${escapeHtml(span.kind)}</span>
              <div class="trace-main">
                <div class="trace-title">${escapeHtml(span.title)}</div>
                <div class="trace-summary">${escapeHtml(span.summary)}</div>
              </div>
              <div class="trace-meta">
                <span class="trace-clock">${escapeHtml(span.clock)}</span>
                <span class="trace-duration">${dur} ms</span>
              </div>
            </button>
            <pre class="trace-payload hidden" data-trace-payload="${escapeHtml(span.span_id)}">${escapeHtml(payloadText)}</pre>
          </div>
        `;
      })
      .join("");
  }

  // ================= State Sync & WebSocket Live =================

  function applyStateSnapshot(snapshot) {
    if (!snapshot || typeof snapshot !== "object") return;
    const data = snapshot.state || snapshot;

    if (data.session_status || data.status) {
      state.sessionStatus = data.session_status || data.status;
    }
    if (data.active_sec !== undefined) {
      state.activeSec = Number(data.active_sec) || 0;
    }
    if (data.capture_mode) {
      state.captureMode = data.capture_mode;
    }
    if (data.strategy) {
      state.strategy = data.strategy;
    }
    if (data.daily_goal !== undefined) {
      state.dailyGoal =
        typeof data.daily_goal === "string"
          ? data.daily_goal
          : data.daily_goal?.text || data.daily_goal?.goal || "";
    }
    if (data.pet_state) {
      setPetState(data.pet_state, data.cue_text || "");
    }
    if (Array.isArray(data.capsules)) {
      state.capsules = data.capsules.map(normalizeCapsule).filter(Boolean);
      renderCapsules();
    }
    if (Array.isArray(data.traces)) {
      state.traces = [];
      data.traces.slice().reverse().forEach(pushTraceSpan);
      renderTraces();
    }
    renderSessionControls();
  }

  async function fetchInitialState() {
    try {
      const snapshot = await apiRequest("/api/state");
      applyStateSnapshot(snapshot);
    } catch (err) {
      console.warn("[CoDesk] Initial /api/state fetch skipped:", err.message);
    }
  }

  function connectWebSocket() {
    clearTimeout(state.wsTimer);
    const wsBase = state.backendUrl.replace(/^http/, "ws").replace(/\/$/, "");
    const wsUrl = `${wsBase}/ws/live`;

    dom.wsDot.className = "ws-dot reconnecting";
    try {
      const ws = new WebSocket(wsUrl);
      state.ws = ws;

      ws.onopen = () => {
        dom.wsDot.className = "ws-dot connected";
        state.wsRetryMs = 1200;
      };

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          handleWsMessage(msg);
        } catch (err) {
          console.warn("[CoDesk] Malformed WS payload:", err);
        }
      };

      ws.onclose = () => {
        dom.wsDot.className = "ws-dot reconnecting";
        state.wsTimer = setTimeout(connectWebSocket, state.wsRetryMs);
        state.wsRetryMs = Math.min(10000, Math.round(state.wsRetryMs * 1.6));
      };

      ws.onerror = () => {
        ws.close();
      };
    } catch {
      state.wsTimer = setTimeout(connectWebSocket, state.wsRetryMs);
    }
  }

  function handleWsMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    const type = String(msg.type || msg.event || "").toLowerCase();
    const payload = msg.data ?? msg.payload ?? msg;

    switch (type) {
      case "state":
        applyStateSnapshot(payload);
        break;
      case "pet_state":
        setPetState(
          typeof payload === "string" ? payload : payload.pet_state || payload.state,
          typeof payload === "object" ? payload.cue || payload.message || payload.caption || "" : ""
        );
        break;
      case "trace":
        pushTraceSpan(payload);
        break;
      case "capsule":
        upsertCapsule(payload);
        break;
      case "chat":
        appendChatMessage(
          payload.role || "assistant",
          payload.content || payload.message || payload.text || ""
        );
        break;
      case "cue": {
        const text =
          typeof payload === "string" ? payload : payload.text || payload.message || payload.cue || "";
        setPetState("SPEAKING_CUE", text);
        break;
      }
      default:
        break;
    }
  }

  // ================= Tabs & Event Listeners =================

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `panel-${tabName}`);
    });
    if (tabName === "report") {
      loadDailyReport();
    }
  }

  function bindEvents() {
    // Tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    // Pet skin & drawer & always-on-top
    dom.btnPetSkin.addEventListener("click", () => {
      applyPetSkin(state.petSkin === "cat" ? "orb" : "cat");
    });

    dom.btnToggleDrawer.addEventListener("click", () => {
      setDrawerOpen(!state.drawerOpen, true);
    });

    dom.btnPinTop.addEventListener("click", async () => {
      state.alwaysOnTop = !state.alwaysOnTop;
      dom.btnPinTop.setAttribute("data-active", String(state.alwaysOnTop));
      await tauriInvoke("set_always_on_top", { enabled: state.alwaysOnTop });
      showToast(state.alwaysOnTop ? "窗口已置顶" : "已取消窗口置顶");
    });

    // Browser keyboard shortcut mirror for Cmd/Ctrl+Shift+Space
    window.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.code === "Space") {
        event.preventDefault();
        setDrawerOpen(!state.drawerOpen, true);
      }
    });

    // Daily goal inline editor
    dom.goalChip.addEventListener("click", () => {
      dom.goalInput.value = state.dailyGoal || "";
      dom.goalChip.classList.add("hidden");
      dom.goalEditor.classList.remove("hidden");
      dom.goalInput.focus();
    });

    dom.btnGoalCancel.addEventListener("click", () => {
      dom.goalEditor.classList.add("hidden");
      dom.goalChip.classList.remove("hidden");
    });

    dom.goalEditor.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = dom.goalInput.value.trim();
      if (!text) return;
      try {
        try {
          await apiRequest("/api/goal", {
            method: "POST",
            body: JSON.stringify({ goal: text, text }),
          });
        } catch (err) {
          if (err.status === 422) {
            await apiRequest("/api/goal", {
              method: "POST",
              body: JSON.stringify({ text }),
            });
          } else {
            throw err;
          }
        }
        state.dailyGoal = text;
        renderSessionControls();
        dom.goalEditor.classList.add("hidden");
        dom.goalChip.classList.remove("hidden");
        showToast("今日陪伴目标已更新");
      } catch (err) {
        showToast(`保存目标失败：${err.message}`);
      }
    });

    // Pet click & session buttons
    dom.petAvatarBtn.addEventListener("click", handlePrimarySessionAction);
    dom.petAvatarBtn.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        handlePrimarySessionAction();
      }
    });
    dom.btnSessionPrimary.addEventListener("click", handlePrimarySessionAction);
    dom.btnSessionEnd.addEventListener("click", handleEndSession);
    dom.btnSpeechDismiss.addEventListener("click", hideSpeechBubble);

    // Capsule filter chips & actions
    dom.capsuleFilters.addEventListener("click", (event) => {
      const chip = event.target.closest(".chip");
      if (!chip) return;
      state.capsuleFilter = chip.dataset.filter || "all";
      dom.capsuleFilters.querySelectorAll(".chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
      });
      renderCapsules();
    });

    dom.btnRefreshState.addEventListener("click", fetchInitialState);

    dom.capsulesList.addEventListener("click", (event) => {
      const thumb = event.target.closest(".slice-thumb");
      if (thumb) {
        dom.lightboxImg.src = thumb.src;
        dom.lightboxCaption.textContent = thumb.dataset.caption || "局部高清证据切片";
        dom.sliceLightbox.classList.remove("hidden");
        return;
      }

      const btn = event.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const id = btn.dataset.id;
      if (!id) return;

      if (action === "confirm") {
        confirmCapsule(id, { action: "confirm", status: "confirmed" });
      } else if (action === "delete") {
        confirmCapsule(id, { action: "reject", status: "rejected" });
      } else if (action === "toggle-edit") {
        const editor = dom.capsulesList.querySelector(`form[data-editor-id="${CSS.escape(id)}"]`);
        if (editor) editor.classList.toggle("hidden");
      } else if (action === "cancel-edit") {
        const editor = dom.capsulesList.querySelector(`form[data-editor-id="${CSS.escape(id)}"]`);
        if (editor) editor.classList.add("hidden");
      }
    });

    dom.capsulesList.addEventListener("submit", (event) => {
      const form = event.target.closest("form.capsule-editor");
      if (!form) return;
      event.preventDefault();
      const id = form.dataset.editorId;
      const confText = form.elements.conf_text.value.trim();
      const confNextStep = form.elements.conf_next_step.value.trim();
      confirmCapsule(id, {
        action: "edit",
        status: "edited",
        conf_text: confText,
        conf_next_step: confNextStep,
      });
      form.classList.add("hidden");
    });

    // Chat form & quick prompts
    dom.chatForm.addEventListener("submit", (event) => {
      event.preventDefault();
      sendChatMessage(dom.chatInput.value);
    });

    dom.chatQuickPrompts.addEventListener("click", (event) => {
      const btn = event.target.closest(".quick-prompt-btn");
      if (!btn) return;
      sendChatMessage(btn.dataset.prompt || btn.textContent);
    });

    // Daily report & privacy
    dom.btnRefreshReport.addEventListener("click", loadDailyReport);
    dom.privacyForm.addEventListener("submit", handlePrivacyRedact);

    // Trace filters & payload inspector toggle
    dom.traceFilters.addEventListener("click", (event) => {
      const chip = event.target.closest(".chip");
      if (!chip) return;
      state.traceFilter = chip.dataset.kind || "ALL";
      dom.traceFilters.querySelectorAll(".chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
      });
      renderTraces();
    });

    dom.btnClearTrace.addEventListener("click", () => {
      state.traces = [];
      renderTraces();
    });

    dom.traceRail.addEventListener("click", (event) => {
      const head = event.target.closest("button[data-trace-toggle]");
      if (!head) return;
      const spanId = head.dataset.traceToggle;
      const payloadEl = dom.traceRail.querySelector(
        `pre[data-trace-payload="${CSS.escape(spanId)}"]`
      );
      if (payloadEl) payloadEl.classList.toggle("hidden");
    });

    // Lightbox dismiss
    const closeLightbox = () => dom.sliceLightbox.classList.add("hidden");
    dom.lightboxBackdrop.addEventListener("click", closeLightbox);
    dom.lightboxClose.addEventListener("click", closeLightbox);
  }

  // ================= Bootstrap =================

  async function init() {
    applyPetSkin(state.petSkin);
    bindEvents();
    setupEyeTracking();
    startLocalClockTick();
    await initTauriBridge();
    renderSessionControls();
    await fetchInitialState();
    connectWebSocket();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
