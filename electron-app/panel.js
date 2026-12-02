const el = (id) => document.getElementById(id);

let baseUrl = "http://127.0.0.1:8895";
let curState = { running: false, paused: false, elapsed_sec: 0, capsules: [], traces: [], chat_history: [] };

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
  box.innerHTML = list.map((m) => `<div class="msg ${m.role === "user" ? "user" : "assistant"}">${esc(m.text)}</div>`).join("");
  box.scrollTop = box.scrollHeight;
}

function renderTraces(list) {
  const box = el("traceList");
  if (!list || !list.length) {
    box.innerHTML = `<div class="empty">等待实时感知与图编译轨迹…</div>`;
    return;
  }
  box.innerHTML = list.slice(-40).reverse().map((t) => `
    <div class="trace-item">
      <div class="meta">${esc(t.clock || "")} · ${esc(t.kind || "")} ${t.duration_ms != null ? `(${Math.round(t.duration_ms)}ms)` : ""}</div>
      <div>${esc(t.title || "")} — ${esc(t.summary || "")}</div>
    </div>
  `).join("");
}

function applyState(st) {
  curState = st || curState;
  el("statusDot").classList.toggle("live", Boolean(curState.running));
  el("timerLabel").textContent = fmtMMSS(curState.elapsed_sec);
  el("sessionBtn").textContent = curState.running ? "结束并沉淀" : "开始陪伴";
  el("sessionBtn").className = curState.running ? "btn danger" : "btn primary";
  el("pauseBtn").classList.toggle("hidden", !curState.running);
  el("pauseBtn").textContent = curState.paused ? "恢复" : "暂停";
  if (curState.daily_goal?.title && !el("goalInput").value) {
    el("goalInput").value = curState.daily_goal.title;
  }
  renderCapsules(curState.capsules || []);
  renderChat(curState.chat_history || []);
  renderTraces(curState.traces || []);
}

async function refreshDaily() {
  const r = await fetch(`${baseUrl}/api/daily-report`).then((x) => x.json());
  el("dailyReportBox").textContent = r.markdown || JSON.stringify(r, null, 2);
}

// Tabs
document.querySelectorAll(".tab").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".pane").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    el(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "daily") refreshDaily();
  };
});

el("closeBtn").onclick = () => window.codeskElectron?.closePanel();
window.addEventListener("keydown", (e) => {
  if (e.key === "Escape") window.codeskElectron?.closePanel();
});

el("sessionBtn").onclick = async () => {
  if (curState.running) {
    await fetch(`${baseUrl}/api/session/end`, { method: "POST" });
  } else {
    const goal = el("goalInput").value.trim() || "自由桌面陪伴";
    await fetch(`${baseUrl}/api/session/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, strategy: "auto", capture_mode: "pixel_only" }),
    });
  }
  const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
  applyState(st);
};

el("pauseBtn").onclick = async () => {
  const ep = curState.paused ? "/api/session/resume" : "/api/session/pause";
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
      body: JSON.stringify({ keep: true }),
    });
    const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
    applyState(st);
  } else if (cidDrop) {
    await fetch(`${baseUrl}/api/capsule/${encodeURIComponent(cidDrop)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keep: false }),
    });
    const st = await fetch(`${baseUrl}/api/state`).then((r) => r.json());
    applyState(st);
  }
});

el("refreshDailyBtn").onclick = refreshDaily;
el("redactBtn").onclick = async () => {
  const end = Math.max(0, curState.elapsed_sec || 60);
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
