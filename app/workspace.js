const el = (id) => document.getElementById(id);

let baseUrl = "http://127.0.0.1:8895";
let authToken = "";
let curState = { session_status: "idle", active_sec: 0, capsules: [], chat_history: [], traces: [] };
let syncedActiveSec = 0;
let syncedAtMs = Date.now();
let kbFiles = [];
let selectedKbPath = "";
let sending = false;

function apiFetch(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (authToken) headers["X-CoDesk-Token"] = authToken;
  return fetch(`${baseUrl}${path}`, { ...opts, headers });
}

function esc(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function fmtMMSS(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

function updateLiveTimer() {
  const status = curState.session_status || "idle";
  const sec =
    status === "active"
      ? syncedActiveSec + Math.max(0, (Date.now() - syncedAtMs) / 1000)
      : syncedActiveSec;
  el("timerLabel").textContent = fmtMMSS(sec);
}
setInterval(updateLiveTimer, 500);

function renderStream() {
  const box = el("chatStream");
  const items = [];

  // 1. Show latest proactive VLM observations (concise, max 2 recent) if active
  const vlmTraces = (curState.traces || [])
    .filter((t) => (t.title || "").includes("L2 视觉模型看图") && t.payload && t.payload.visual_summary)
    .slice(-2);

  // 2. Show active stop-point capsules inline as confirmable companion cards
  const caps = (curState.capsules || []).slice(0, 4);

  // 3. Show conversation messages
  const chats = curState.chat_history || [];

  if (!chats.length && !caps.length && !vlmTraces.length) {
    box.innerHTML = `
      <div class="msg assistant">
        <div class="msg-meta">🐾 CoDesk · 主动陪伴</div>
        你好！写下今天想推进的目标后点左下角「开始陪伴」，我会在后台安静跟着你的节奏；随时可以直接在下面问我，我会自动带上你刚才的画面和知识库上下文。
      </div>`;
    return;
  }

  for (const t of vlmTraces) {
    items.push(`
      <div class="msg assistant">
        <div class="msg-meta">👁 画面理解 · ${esc(t.payload.app_hint || "")} · ${esc(t.clock || "")}</div>
        ${esc(t.payload.visual_summary)}
      </div>`);
  }

  for (const c of caps) {
    const cid = c.id || c.capsule_id;
    const confirmed = c.status === "confirmed" || c.status === "edited";
    items.push(`
      <div class="stop-card">
        <div class="stop-head">
          <span class="stop-title">${esc(c.title || "工作停点")}</span>
          <span class="status-pill ${confirmed ? "confirmed" : ""}">${confirmed ? "已记入知识库" : "待确认停点"}</span>
        </div>
        <div class="stop-body">${esc(c.confirmed_stop_point || c.inferred_draft || "")}</div>
        ${c.next_step ? `<div class="stop-next">下一步：${esc(c.next_step)}</div>` : ""}
        <div class="stop-actions">
          ${!confirmed ? `<button class="btn small primary" data-confirm="${esc(cid)}">✓ 记入知识库</button>` : ""}
          <button class="btn small danger" data-drop="${esc(cid)}">✕ 删去</button>
        </div>
      </div>`);
  }

  for (const m of chats) {
    const isUser = m.role === "user";
    items.push(`
      <div class="msg ${isUser ? "user" : "assistant"}">
        ${!isUser ? `<div class="msg-meta">🐾 CoDesk</div>` : ""}
        ${esc(m.text || m.content || "")}
      </div>`);
  }

  box.innerHTML = items.join("");
  const sc = el("streamScroll");
  sc.scrollTop = sc.scrollHeight;
}

function applyState(st) {
  if (!st) return;
  curState = st;
  const status = st.session_status || "idle";
  const running = status === "active" || status === "paused";
  const paused = status === "paused";

  syncedActiveSec = Number(st.active_sec || 0);
  syncedAtMs = Date.now();
  updateLiveTimer();

  const badge = el("liveBadge");
  badge.className = "live-badge" + (status === "active" ? " active" : paused ? " paused" : "");
  el("liveText").textContent = status === "active" ? "陪伴中" : paused ? "已暂停" : "待机";

  const btn = el("sessionBtn");
  btn.textContent = running ? "结束并沉淀" : "开始陪伴";
  btn.className = running ? "btn danger full" : "btn primary full";

  const pBtn = el("pauseBtn");
  pBtn.classList.toggle("hidden", !running);
  pBtn.textContent = paused ? "继续看屏" : "暂停看屏";

  const goalStr = typeof st.daily_goal === "string" ? st.daily_goal : st.daily_goal?.title || "";
  if (goalStr && document.activeElement !== el("goalInput") && !el("goalInput").value) {
    el("goalInput").value = goalStr;
  }
  renderStream();
}

async function refreshResumption() {
  const r = await apiFetch("/api/resumption").then((x) => x.json()).catch(() => null);
  const card = el("proactiveCard");
  if (!r || !r.has_resumption || (!r.stop_point && !r.next_step)) {
    card.classList.add("hidden");
    return;
  }
  const lines = [];
  if (r.goal) lines.push(`<strong>项目目标：</strong>${esc(r.goal)}`);
  if (r.stop_point) lines.push(`<strong>上次停在：</strong>${esc(r.stop_point)}`);
  if (r.next_step) lines.push(`<strong>建议下一步：</strong>${esc(r.next_step)}`);
  el("proactiveBody").innerHTML = lines.join("<br/>");
  card.classList.remove("hidden");
}

async function refreshPermissionBanner() {
  const nativePerm = await (window.codeskElectron?.getScreenPermission?.().catch(() => null) || Promise.resolve(null));
  const granted = nativePerm ? Boolean(nativePerm.granted) : true;
  el("permAlert").classList.toggle("hidden", granted);
}

async function refreshKnowledgeBase() {
  const [mem, daily] = await Promise.all([
    apiFetch("/api/memory/files").then((r) => r.json()).catch(() => ({ files: [] })),
    apiFetch("/api/daily-report").then((r) => r.json()).catch(() => null),
  ]);
  const files = Array.isArray(mem.files) ? mem.files : [];
  kbFiles = [];
  if (daily && daily.markdown) {
    kbFiles.push({
      path: "__today_daily__",
      label: `今日回顾 (${daily.date_str || "今天"})`,
      tag: "每日回顾",
      content: daily.markdown,
    });
  }
  for (const f of files) {
    const p = String(f.path || "");
    const tag = p.startsWith("skills/")
      ? "Skill 技能"
      : p.startsWith("daily/")
        ? "历史日报"
        : p.startsWith("stop_points/")
          ? "工作停点"
          : "主题笔记";
    kbFiles.push({
      path: p,
      label: p.replace(/^.*\//, "").replace(/\.md$/i, ""),
      tag,
      content: f.content || f.preview || "",
    });
  }

  const listEl = el("kbList");
  if (!kbFiles.length) {
    listEl.innerHTML = `<div class="empty-hint">暂无记忆文件</div>`;
    el("kbReader").innerHTML = `<div class="empty-hint">确认停点或点击「整理今日记忆」后，这里会自动生成可阅读的 Markdown 知识库与 Skills。</div>`;
    return;
  }

  if (!selectedKbPath || !kbFiles.some((x) => x.path === selectedKbPath)) {
    selectedKbPath = kbFiles[0].path;
  }
  listEl.innerHTML = kbFiles
    .map(
      (f) => `
      <button class="kb-item ${f.path === selectedKbPath ? "active" : ""}" data-kb="${esc(f.path)}">
        <span class="kb-item-title">${esc(f.label)}</span>
        <span class="kb-item-tag">${esc(f.tag)}</span>
      </button>`
    )
    .join("");
  const current = kbFiles.find((x) => x.path === selectedKbPath) || kbFiles[0];
  el("kbReader").textContent = current.content || "（空文件）";
}

async function refreshSettings() {
  const st = await apiFetch("/api/settings").then((r) => r.json()).catch(() => null);
  if (!st) return;
  el("visionModelInput").value = st.vision?.model || "qwen3-vl-plus";
  el("chatModelInput").value = st.chat?.model || "qwen-plus";
  if (st.chat?.api_key_set) {
    el("apiKeyInput").placeholder = `已配置 (${st.chat.api_key_masked})，留空沿用`;
  }
}

async function sendChat(text) {
  const clean = (text || "").trim();
  if (!clean || sending) return;
  sending = true;
  el("sendBtn").disabled = true;
  el("chatInput").value = "";
  try {
    await apiFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: clean }),
    });
    const st = await apiFetch("/api/state").then((r) => r.json());
    applyState(st);
  } finally {
    sending = false;
    el("sendBtn").disabled = false;
    el("chatInput").focus();
  }
}

// Navigation
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    btn.classList.add("active");
    const target = btn.dataset.view;
    el(`view-${target}`).classList.add("active");
    if (target === "knowledge") refreshKnowledgeBase();
    if (target === "settings") refreshSettings();
  };
});

el("dismissResumption").onclick = () => el("proactiveCard").classList.add("hidden");
el("openPermBtn").onclick = () => window.codeskElectron?.openScreenSettings?.();

el("sessionBtn").onclick = async () => {
  const status = curState.session_status || "idle";
  if (status === "active" || status === "paused") {
    await apiFetch("/api/session/end", { method: "POST" });
    await refreshResumption();
  } else {
    const goal = el("goalInput").value.trim() || "自由桌面陪伴";
    await apiFetch("/api/session/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, strategy: "auto", capture_mode: "pixel_plus_ax" }),
    });
  }
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
};

el("pauseBtn").onclick = async () => {
  const ep = curState.session_status === "paused" ? "/api/session/resume" : "/api/session/pause";
  await apiFetch(ep, { method: "POST" });
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
};

el("goalForm").onsubmit = async (e) => {
  e.preventDefault();
  const title = el("goalInput").value.trim();
  if (!title) return;
  await apiFetch("/api/goal", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, target_minutes: 60 }),
  });
  refreshResumption();
};

el("chatForm").onsubmit = (e) => {
  e.preventDefault();
  sendChat(el("chatInput").value);
};
el("chatInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendChat(el("chatInput").value);
  }
});

el("quickPrompts").addEventListener("click", (e) => {
  const prompt = e.target.getAttribute("data-prompt");
  if (prompt) sendChat(prompt);
});

el("chatStream").addEventListener("click", async (e) => {
  const cidConfirm = e.target.getAttribute("data-confirm");
  const cidDrop = e.target.getAttribute("data-drop");
  if (cidConfirm) {
    await apiFetch(`/api/capsule/${encodeURIComponent(cidConfirm)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "confirm", keep: true }),
    });
  } else if (cidDrop) {
    await apiFetch(`/api/capsule/${encodeURIComponent(cidDrop)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "delete", keep: false }),
    });
  } else {
    return;
  }
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
  refreshResumption();
});

el("kbList").addEventListener("click", (e) => {
  const btn = e.target.closest(".kb-item");
  if (!btn) return;
  selectedKbPath = btn.getAttribute("data-kb") || "";
  refreshKnowledgeBase();
});

el("curateBtn").onclick = async () => {
  await apiFetch("/api/curate", { method: "POST" });
  refreshKnowledgeBase();
};

el("settingsForm").onsubmit = async (e) => {
  e.preventDefault();
  const key = el("apiKeyInput").value.trim();
  const chatModel = el("chatModelInput").value.trim() || "qwen-plus";
  const visionModel = el("visionModelInput").value.trim() || "qwen3-vl-plus";
  const patch = {
    allow_cloud: true,
    vision: { model: visionModel, ...(key ? { api_key: key } : {}) },
    chat: { model: chatModel, ...(key ? { api_key: key } : {}) },
    memory: { model: chatModel, ...(key ? { api_key: key } : {}) },
  };
  await apiFetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  el("apiKeyInput").value = "";
  el("saveToast").textContent = "已保存";
  setTimeout(() => { el("saveToast").textContent = ""; }, 2500);
  refreshSettings();
};

el("redactBtn").onclick = async () => {
  const mins = Math.max(1, Math.min(120, Number(el("redactMinutes").value || 5)));
  await apiFetch("/api/privacy/redact", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ window_minutes: mins, reason: "user_privacy_purge" }),
  });
  el("redactToast").textContent = `已彻底清除最近 ${mins} 分钟记录`;
  setTimeout(() => { el("redactToast").textContent = ""; }, 3000);
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
  refreshResumption();
};

async function init() {
  baseUrl = (await window.codeskElectron?.getBackendUrl()) || "http://127.0.0.1:8895";
  authToken = (await window.codeskElectron?.getBackendToken?.()) || "";
  const st = await apiFetch("/api/state").then((r) => r.json()).catch(() => null);
  if (st) applyState(st);
  refreshResumption();
  refreshPermissionBanner();

  const wsUrl = baseUrl.replace(/^http/, "ws") + `/ws/live?token=${encodeURIComponent(authToken)}`;
  function openWS() {
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "state") applyState(msg.data);
        else if (msg.type === "trace" || msg.type === "capsule" || msg.type === "chat") {
          apiFetch("/api/state").then((r) => r.json()).then(applyState).catch(() => {});
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
}

init();
