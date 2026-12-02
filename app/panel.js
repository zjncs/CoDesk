const el = (id) => document.getElementById(id);

let baseUrl = "http://127.0.0.1:8895";
let curState = { session_status: "idle", active_sec: 0, capsules: [], chat_history: [] };
let isRunning = false;
let isPaused = false;
let syncedActiveSec = 0;
let syncedAtMs = Date.now();

function updateLiveTimer() {
  const status = curState.session_status || "idle";
  const liveSec =
    status === "active"
      ? syncedActiveSec + Math.max(0, (Date.now() - syncedAtMs) / 1000)
      : syncedActiveSec;
  el("timerLabel").textContent = fmtMMSS(liveSec);
}

setInterval(updateLiveTimer, 500);

function fmtMMSS(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

function esc(str) {
  return String(str || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function renderCapsules(list) {
  const box = el("capsuleList");
  if (!list || !list.length) {
    box.innerHTML = `<div class="empty">点击「开始陪伴」后，后台将静默监测桌面并自动生成三层认知胶囊（OBS / INF / CONF）。</div>`;
    return;
  }
  box.innerHTML = list.map((c) => `
    <div class="cap-card">
      <div class="cap-title">
        <span>${esc(c.title || "认知增量胶囊")}</span>
        <span class="pill">${esc(c.conf_status || c.status || "draft")}</span>
      </div>
      ${c.obs_snippet ? `<div class="cap-obs">OBS: ${esc(c.obs_snippet)}</div>` : ""}
      <div class="cap-inf">${esc(c.conf_text || c.inf_summary || c.inferred_draft || "")}</div>
      <div class="cap-actions">
        <button class="btn small primary" data-confirm="${esc(c.id || c.capsule_id)}">✓ 确认</button>
        <button class="btn small danger" data-drop="${esc(c.id || c.capsule_id)}">✕ 删去</button>
      </div>
    </div>
  `).join("");
}

function renderChat(list) {
  const box = el("chatFeed");
  if (!list || !list.length) {
    box.innerHTML = `<div class="empty">卡壳时直接问我，我会自动带上你刚才的屏幕上下文。</div>`;
    return;
  }
  box.innerHTML = list.map((m) => `<div class="msg ${m.role === "user" ? "user" : "assistant"}">${esc(m.text || m.content || "")}</div>`).join("");
  box.scrollTop = box.scrollHeight;
}

async function refreshResumption() {
  const r = await fetch(`${baseUrl}/api/resumption`).then((x) => x.json()).catch(() => null);
  const banner = el("resumptionBanner");
  const body = el("resumptionBody");
  if (!r || !r.has_resumption || (!r.stop_point && !r.next_step)) {
    banner.classList.add("hidden");
    return;
  }
  const parts = [];
  if (r.goal) parts.push(`目标：${esc(r.goal)}`);
  if (r.stop_point) parts.push(`上次停点：${esc(r.stop_point)}`);
  if (r.next_step) parts.push(`下一步：${esc(r.next_step)}`);
  body.innerHTML = parts.join("<br/>");
  banner.classList.remove("hidden");
}

function applyState(st) {
  curState = st || curState;
  const status = curState.session_status || "idle";
  isRunning = status === "active" || status === "paused";
  isPaused = status === "paused";
  syncedActiveSec = Number(curState.active_sec || 0);
  syncedAtMs = Date.now();
  el("statusDot").classList.toggle("live", status === "active");
  updateLiveTimer();
  el("sessionBtn").textContent = isRunning ? "结束并沉淀" : "开始陪伴";
  el("sessionBtn").className = isRunning ? "btn danger" : "btn primary";
  el("pauseBtn").classList.toggle("hidden", !isRunning);
  el("pauseBtn").textContent = isPaused ? "恢复" : "暂停";
  const goalStr = typeof curState.daily_goal === "string" ? curState.daily_goal : curState.daily_goal?.title || "";
  if (goalStr && !el("goalInput").value) {
    el("goalInput").value = goalStr;
  }
  renderCapsules(curState.capsules || []);
  renderChat(curState.chat_history || []);
}

async function refreshDaily() {
  const r = await fetch(`${baseUrl}/api/daily-report`).then((x) => x.json());
  el("dailyReportBox").textContent = r.markdown || JSON.stringify(r, null, 2);
}

async function refreshSettingsAndPerms() {
  const [st, perm, nativePerm] = await Promise.all([
    fetch(`${baseUrl}/api/settings`).then((r) => r.json()).catch(() => null),
    fetch(`${baseUrl}/api/permissions`).then((r) => r.json()).catch(() => null),
    window.codeskElectron?.getScreenPermission?.().catch(() => null) || Promise.resolve(null),
  ]);
  if (st) {
    el("visionModelInput").value = st.vision?.model || "qwen-vl-plus";
    el("chatModelInput").value = st.chat?.model || "qwen-plus";
    el("memoryModelInput").value = st.memory?.model || "qwen-plus";
    if (st.chat?.api_key_set) el("apiKeyInput").placeholder = `已配置 (${st.chat.api_key_masked})`;
  }
  const screenOk = Boolean(nativePerm ? nativePerm.granted : perm?.screen_recording_ok);
  const ocrOk = Boolean(perm?.ocr_ready);
  const badge = el("permBadge");
  badge.textContent = screenOk ? "录屏已授权" : "录屏未授权";
  badge.className = screenOk ? "pill ok" : "pill warn";
  const vg = curState.visual_gate;
  const vgText = vg ? ` · 分层统计 L0:${vg.l0_skipped} L1:${vg.l1_ocr_only} L2:${vg.l2_vlm_calls}` : "";
  el("permDetail").textContent = screenOk
    ? `CoDesk 原生屏幕捕获已就绪 · Vision OCR: ${ocrOk ? "已就绪" : "离线兜底"}${vgText}`
    : `当前状态 (${nativePerm?.status || perm?.detail || "denied"})：请在 macOS「录屏与系统录音」里先关闭再重新打开 CoDesk，然后重启应用。`;
}

// Tabs
document.querySelectorAll(".tab").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".pane").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    el(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "daily") refreshDaily();
    if (btn.dataset.tab === "settings") refreshSettingsAndPerms();
  };
});

el("closeBtn").onclick = () => window.codeskElectron?.closePanel();
window.addEventListener("keydown", (e) => {
  if (e.key === "Escape") window.codeskElectron?.closePanel();
});

el("sessionBtn").onclick = async () => {
  if (isRunning) {
    await fetch(`${baseUrl}/api/session/end`, { method: "POST" });
  } else {
    const goal = el("goalInput").value.trim() || "自由桌面陪伴";
    await fetch(`${baseUrl}/api/session/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, strategy: "auto", capture_mode: "pixel_plus_ax" }),
    });
  }
  const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
  applyState(st);
};

el("pauseBtn").onclick = async () => {
  const ep = isPaused ? "/api/session/resume" : "/api/session/pause";
  await fetch(`${baseUrl}${ep}`, { method: "POST" });
  const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
  applyState(st);
};

el("goalForm").onsubmit = async (e) => {
  e.preventDefault();
  const title = el("goalInput").value.trim();
  if (!title) return;
  await fetch(`${baseUrl}/api/goal`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, target_minutes: 60 }),
  });
};

el("chatForm").onsubmit = async (e) => {
  e.preventDefault();
  const input = el("chatInput");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  await fetch(`${baseUrl}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
  applyState(st);
};

el("capsuleList").addEventListener("click", async (e) => {
  const cidConfirm = e.target.getAttribute("data-confirm");
  const cidDrop = e.target.getAttribute("data-drop");
  if (cidConfirm) {
    await fetch(`${baseUrl}/api/capsule/${encodeURIComponent(cidConfirm)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "confirm", keep: true }),
    });
    const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
    applyState(st);
    refreshResumption();
  } else if (cidDrop) {
    await fetch(`${baseUrl}/api/capsule/${encodeURIComponent(cidDrop)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "delete", keep: false }),
    });
    const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
    applyState(st);
    refreshResumption();
  }
});

el("refreshDailyBtn").onclick = refreshDaily;
el("curateBtn").onclick = async () => {
  const res = await fetch(`${baseUrl}/api/curate`, { method: "POST" }).then((r) => r.json());
  el("dailyReportBox").textContent = `已同步 Markdown 记忆库：\n- 日报：${res.daily_file}\n- 规则：${res.rules_file}\n- 沉淀胶囊数：${res.capsules_consolidated}\n\n` + el("dailyReportBox").textContent;
};
el("checkPermBtn").onclick = refreshSettingsAndPerms;
el("settingsForm").onsubmit = async (e) => {
  e.preventDefault();
  const key = el("apiKeyInput").value.trim();
  const patch = {
    vision: { model: el("visionModelInput").value.trim() || "qwen-vl-plus", ...(key ? { api_key: key } : {}) },
    chat: { model: el("chatModelInput").value.trim() || "qwen-plus", ...(key ? { api_key: key } : {}) },
    memory: { model: el("memoryModelInput").value.trim() || "qwen-plus", ...(key ? { api_key: key } : {}) },
  };
  await fetch(`${baseUrl}/api/settings`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  el("apiKeyInput").value = "";
  el("saveToast").textContent = "已保存";
  setTimeout(() => { el("saveToast").textContent = ""; }, 2500);
  refreshSettingsAndPerms();
};
el("redactBtn").onclick = async () => {
  const end = Math.max(0, curState.active_sec || 60);
  const start = Math.max(0, end - 60);
  await fetch(`${baseUrl}/api/privacy/redact`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ start_sec: start, end_sec: end, action: "delete" }),
  });
  refreshDaily();
};

async function init() {
  baseUrl = (await window.codeskElectron?.getBackendUrl()) || "http://127.0.0.1:8895";
  const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json()).catch(() => null);
  if (st) applyState(st);
  refreshResumption();

  const wsUrl = baseUrl.replace(/^http/, "ws") + "/ws/live";
  function openWS() {
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "state") applyState(msg.data);
        else if (msg.type === "trace" || msg.type === "capsule" || msg.type === "chat") {
          fetch(`${baseUrl}/api/state`).then((r) => r.json()).then(applyState).catch(() => {});
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
}

init();
