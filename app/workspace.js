const el = (id) => document.getElementById(id);

let baseUrl = "http://127.0.0.1:8895";
let authToken = "";
let curState = {
  session_status: "idle",
  active_sec: 0,
  chat_history: [],
  experiment_condition: "goal_and_materials",
  materials: { goal_title: "", whitelisted: [], candidates: [], dismissed: [] },
  personal_knowledge_count: 0,
};
let syncedActiveSec = 0;
let syncedAtMs = Date.now();
let timelineItems = [];
let knowledgeItems = [];
let debugRuns = [];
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
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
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

// -- Modal helpers --
function openModal(id) {
  el(id).classList.remove("hidden");
}
function closeModal(id) {
  el(id).classList.add("hidden");
}
document.addEventListener("click", (e) => {
  const closeId = e.target.getAttribute("data-close-modal");
  if (closeId) closeModal(closeId);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeModal("frameModal");
    closeModal("knowledgeModal");
  }
});

// -- Goal Materials Whitelist & Candidates --
function renderMaterials(matData) {
  const data = matData || { goal_title: "", whitelisted: [], candidates: [] };
  const whitelisted = Array.isArray(data.whitelisted) ? data.whitelisted : [];
  const candidates = Array.isArray(data.candidates) ? data.candidates : [];

  el("materialCount").textContent = String(whitelisted.length);
  const list = el("materialList");
  if (!whitelisted.length) {
    list.innerHTML = `<li class="material-empty">还没有添加本轮材料，可粘贴网页链接或接受下方候选。</li>`;
  } else {
    list.innerHTML = whitelisted
      .map((m) => {
        const icon = m.kind === "url" ? "🔗" : m.kind === "snapshot" ? "🖼" : "🖥";
        const actionType = m.url ? "open-url" : m.has_screenshot ? "open-mat-shot" : "";
        const titleTip = m.url || m.window_title || m.app_name || m.label;
        return `
          <li class="material-row">
            <button type="button" class="material-link" data-mat-action="${actionType}" data-url="${esc(m.url)}" data-mat-id="${esc(m.material_id)}" title="${esc(titleTip)}">
              <span>${icon}</span><span class="mat-text">${esc(m.label)}</span>
            </button>
            <button type="button" class="mat-del" data-mat-delete="${esc(m.material_id)}" title="移出白名单">×</button>
          </li>`;
      })
      .join("");
  }

  const candWrap = el("candidateWrap");
  const candList = el("candidateList");
  if (!candidates.length) {
    candWrap.classList.add("hidden");
    candList.innerHTML = "";
  } else {
    candWrap.classList.remove("hidden");
    candList.innerHTML = candidates
      .slice(-4)
      .map(
        (c) => `
        <li class="candidate-row">
          <div class="cand-name" title="${esc(c.window_title || c.app_name)}">${esc(c.label)}</div>
          <div class="cand-actions">
            <button type="button" class="btn xs primary" data-cand-accept="${esc(c.material_id)}">+ 加入</button>
            <button type="button" class="btn xs" data-cand-dismiss="${esc(c.material_id)}">忽略</button>
          </div>
        </li>`
      )
      .join("");
  }
}

async function refreshMaterials() {
  const data = await apiFetch("/api/materials").then((r) => r.json()).catch(() => null);
  if (data) {
    curState.materials = data;
    renderMaterials(data);
  }
}

el("materialForm").onsubmit = async (e) => {
  e.preventDefault();
  const rawUrl = el("materialUrl").value.trim();
  const title = el("materialTitle").value.trim();
  const fb = el("materialFeedback");
  fb.textContent = "";
  if (!rawUrl) return;
  const normalized = /^https?:\/\//i.test(rawUrl) ? rawUrl : `https://${rawUrl}`;
  try {
    const parsed = new URL(normalized);
    if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("invalid");
    const res = await apiFetch("/api/materials", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kind: "url",
        url: parsed.href,
        label: title || parsed.hostname,
        status: "whitelisted",
      }),
    });
    if (!res.ok) throw new Error("save_failed");
    const data = await res.json();
    el("materialForm").reset();
    renderMaterials(data.materials);
    fb.textContent = "已加入本轮材料范围";
    setTimeout(() => { fb.textContent = ""; }, 2000);
  } catch (_) {
    fb.textContent = "请输入有效网页链接（如 https://...）";
  }
};

el("materialList").addEventListener("click", async (e) => {
  const delId = e.target.getAttribute("data-mat-delete");
  if (delId) {
    const res = await apiFetch(`/api/materials/${encodeURIComponent(delId)}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "delete" }),
    }).then((r) => r.json()).catch(() => null);
    if (res?.materials) renderMaterials(res.materials);
    return;
  }
  const btn = e.target.closest(".material-link");
  if (!btn) return;
  const action = btn.getAttribute("data-mat-action");
  if (action === "open-url") {
    const url = btn.getAttribute("data-url");
    if (url) {
      window.codeskElectron?.openMaterialLink?.(url).catch(() => {
        el("materialFeedback").textContent = "无法打开该网页链接。";
      });
    }
  } else if (action === "open-mat-shot") {
    const mid = btn.getAttribute("data-mat-id");
    const snap = await apiFetch(`/api/materials/${encodeURIComponent(mid)}/screenshot`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
    if (snap?.image_b64) {
      showFrameModal(snap.label || "材料快照", `${snap.app_name || ""} ${snap.window_title || ""}`.trim(), snap.image_b64);
    }
  }
});

el("candidateList").addEventListener("click", async (e) => {
  const acceptId = e.target.getAttribute("data-cand-accept");
  const dismissId = e.target.getAttribute("data-cand-dismiss");
  const targetId = acceptId || dismissId;
  if (!targetId) return;
  const res = await apiFetch(`/api/materials/${encodeURIComponent(targetId)}/decision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: acceptId ? "accept" : "dismiss" }),
  }).then((r) => r.json()).catch(() => null);
  if (res?.materials) renderMaterials(res.materials);
});

// -- Original Screenshot Modal --
function showFrameModal(title, meta, b64) {
  el("frameModalTitle").textContent = title || "原始画面";
  el("frameModalMeta").textContent = meta || "";
  el("frameModalImg").src = b64.startsWith("data:") ? b64 : `data:image/jpeg;base64,${b64}`;
  openModal("frameModal");
}

// -- Chronological Timeline --
function renderTimeline() {
  const box = el("timelineList");
  el("timelineCount").textContent = String(timelineItems.length);
  if (!timelineItems.length) {
    box.innerHTML = `<div class="empty-hint">开启陪伴后，这里只记录画面上可核对的关键变化，每条都能点回原画面；静止画面不做思维推断。</div>`;
    return;
  }
  box.innerHTML = timelineItems
    .slice()
    .reverse()
    .map(
      (item) => `
      <div class="tl-item ${item.is_static ? "static" : ""}">
        <span class="tl-clock">${esc(item.clock)}</span>
        <div class="tl-main">
          <div class="tl-app">${esc(item.app_hint || "屏幕")}${item.window_title ? ` · ${esc(item.window_title.slice(0, 48))}` : ""}</div>
          <div class="tl-summary">${esc(item.summary)}</div>
        </div>
        ${item.has_screenshot ? `<button type="button" class="btn xs" data-open-frame="${esc(item.event_id)}">看原画面</button>` : ""}
      </div>`
    )
    .join("");
}

async function refreshTimeline() {
  const data = await apiFetch("/api/timeline?limit=25").then((r) => r.json()).catch(() => null);
  if (data && Array.isArray(data.items)) {
    timelineItems = data.items;
    renderTimeline();
  }
}

el("timelineList").addEventListener("click", async (e) => {
  const evId = e.target.getAttribute("data-open-frame");
  if (!evId) return;
  const snap = await apiFetch(`/api/timeline/${encodeURIComponent(evId)}/screenshot`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (snap?.image_b64) {
    showFrameModal(
      `${snap.clock || ""} · ${snap.app_hint || "屏幕画面"}`,
      snap.summary || snap.window_title || "",
      snap.image_b64
    );
  }
});

// -- Grounded Chat Stream --
function renderStream() {
  const box = el("chatStream");
  const chats = curState.chat_history || [];
  if (!chats.length) {
    box.innerHTML = `
      <div class="msg assistant">
        <div class="msg-meta">🐾 CoDesk · 桌面陪伴</div>
        设定本轮目标并加入用得到的材料后，点击左下角「开始陪伴」。卡住时直接提问，我会优先围绕你的目标与白名单材料给出能接着做的下一步。
      </div>`;
    return;
  }
  box.innerHTML = chats
    .map((m, idx) => {
      const isUser = m.role === "user";
      const condLabel = m.experiment_condition === "screen_only" ? "仅看屏对照" : "目标+材料";
      return `
        <div class="msg ${isUser ? "user" : "assistant"}">
          ${!isUser ? `<div class="msg-meta">🐾 CoDesk <span class="cond-pill">${condLabel}</span></div>` : ""}
          <div class="msg-text">${esc(m.text || m.content || "")}</div>
          ${!isUser ? `<div class="msg-actions"><button type="button" class="btn xs" data-save-kb="${idx}">存为个人知识</button></div>` : ""}
        </div>`;
    })
    .join("");
  const sc = el("streamScroll");
  sc.scrollTop = sc.scrollHeight;
}

el("chatStream").addEventListener("click", (e) => {
  const idxStr = e.target.getAttribute("data-save-kb");
  if (idxStr === null) return;
  const idx = Number(idxStr);
  const msg = (curState.chat_history || [])[idx];
  if (!msg) return;
  const prevUser = idx > 0 ? (curState.chat_history || [])[idx - 1] : null;
  openKnowledgeModal({
    item_id: "",
    title: prevUser && prevUser.role === "user" ? (prevUser.text || "").slice(0, 48) : (curState.daily_goal || "可复用方法"),
    method_text: msg.text || msg.content || "",
    condition_text: "",
    source_ref: curState.daily_goal ? `目标「${curState.daily_goal}」当前对话` : "当前会话",
  });
});

// -- Personal Knowledge CRUD --
function openKnowledgeModal(item = null) {
  el("knowledgeModalTitle").textContent = item?.item_id ? "编辑个人知识" : "保存可复用个人知识";
  el("kbEditId").value = item?.item_id || "";
  el("kbTitleInput").value = item?.title || "";
  el("kbMethodInput").value = item?.method_text || "";
  el("kbConditionInput").value = item?.condition_text || "";
  el("kbSourceInput").value = item?.source_ref || "";
  openModal("knowledgeModal");
}

function renderKnowledge() {
  const grid = el("knowledgeGrid");
  el("kbCountBadge").textContent = knowledgeItems.length ? String(knowledgeItems.length) : "";
  if (!knowledgeItems.length) {
    grid.innerHTML = `<div class="empty-card">还没有保存长期个人知识。只有确认以后还能复用的判断方法或排错步骤才值得记下来，一轮结束也可以不新增。</div>`;
    return;
  }
  grid.innerHTML = knowledgeItems
    .map(
      (k) => `
      <article class="kb-card">
        <div class="kb-card-head">
          <h3>${esc(k.title)}</h3>
          <div class="kb-card-actions">
            <button type="button" class="btn xs" data-kb-edit="${esc(k.item_id)}">编辑</button>
            <button type="button" class="btn xs danger" data-kb-del="${esc(k.item_id)}">删除</button>
          </div>
        </div>
        <div class="kb-method">${esc(k.method_text)}</div>
        <div class="kb-meta-row">
          ${k.condition_text ? `<span><strong>适用条件：</strong>${esc(k.condition_text)}</span>` : ""}
          ${k.source_ref ? `<span><strong>来源：</strong>${esc(k.source_ref)}</span>` : ""}
          ${k.goal_title ? `<span><strong>目标：</strong>${esc(k.goal_title)}</span>` : ""}
        </div>
      </article>`
    )
    .join("");
}

async function refreshKnowledge() {
  const data = await apiFetch("/api/knowledge").then((r) => r.json()).catch(() => null);
  if (data && Array.isArray(data.items)) {
    knowledgeItems = data.items;
    renderKnowledge();
  }
}

el("newKnowledgeBtn").onclick = () => openKnowledgeModal(null);

el("knowledgeForm").onsubmit = async (e) => {
  e.preventDefault();
  const editId = el("kbEditId").value.trim();
  const payload = {
    title: el("kbTitleInput").value.trim(),
    method_text: el("kbMethodInput").value.trim(),
    condition_text: el("kbConditionInput").value.trim(),
    source_ref: el("kbSourceInput").value.trim(),
  };
  if (!payload.title || !payload.method_text) return;
  const endpoint = editId ? `/api/knowledge/${encodeURIComponent(editId)}` : "/api/knowledge";
  const method = editId ? "PUT" : "POST";
  const res = await apiFetch(endpoint, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (res?.items) {
    knowledgeItems = res.items;
    renderKnowledge();
    closeModal("knowledgeModal");
  }
};

el("knowledgeGrid").addEventListener("click", async (e) => {
  const editId = e.target.getAttribute("data-kb-edit");
  if (editId) {
    const found = knowledgeItems.find((x) => x.item_id === editId);
    if (found) openKnowledgeModal(found);
    return;
  }
  const delId = e.target.getAttribute("data-kb-del");
  if (delId) {
    const res = await apiFetch(`/api/knowledge/${encodeURIComponent(delId)}`, { method: "DELETE" })
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
    if (res?.items) {
      knowledgeItems = res.items;
      renderKnowledge();
    }
  }
});

// -- R&D Debug Runs --
function renderDebugRuns() {
  const box = el("debugRunsList");
  if (!debugRuns.length) {
    box.innerHTML = `<div class="empty-hint">暂无调试记录。发起一次对话后，这里会记录选中的截图原因、使用的白名单材料、提示词版本与模型输出。</div>`;
    return;
  }
  box.innerHTML = debugRuns
    .map((r) => {
      const p = r.payload || {};
      const frames = Array.isArray(p.selected_frames) ? p.selected_frames : [];
      const mats = Array.isArray(p.used_materials) ? p.used_materials : [];
      const kbs = Array.isArray(p.used_knowledge) ? p.used_knowledge : [];
      return `
        <details class="debug-run">
          <summary>
            <span class="dbg-clock">${esc(r.clock)}</span>
            <span class="cond-pill">${r.experiment_condition === "screen_only" ? "仅看屏对照" : "目标+材料"}</span>
            <span class="dbg-ver">${esc(r.prompt_version)}</span>
            <span class="dbg-q">${esc((r.user_question || "").slice(0, 60))}</span>
          </summary>
          <div class="dbg-body">
            <div><strong>选用画面 (${frames.length})：</strong>${frames.map((f) => `${esc(f.clock || "")} ${esc(f.app || "")} [${esc(f.reason || "")}, Δ=${f.diff_score ?? 0}]`).join("；") || "无"}</div>
            <div><strong>参考材料 (${mats.length})：</strong>${mats.map((m) => esc(m.label || m.url)).join("、") || "无"}</div>
            <div><strong>命中个人知识 (${kbs.length})：</strong>${kbs.map((k) => esc(k.title)).join("、") || "无"}</div>
            <div><strong>模型输出：</strong>${esc(r.model_output || "")}</div>
          </div>
        </details>`;
    })
    .join("");
}

async function refreshDebugRuns() {
  const data = await apiFetch("/api/debug/runs?limit=30").then((r) => r.json()).catch(() => null);
  if (data && Array.isArray(data.items)) {
    debugRuns = data.items;
    renderDebugRuns();
  }
}

el("refreshDebugBtn").onclick = () => refreshDebugRuns();
el("clearDebugBtn").onclick = async () => {
  await apiFetch("/api/debug/runs", { method: "DELETE" });
  debugRuns = [];
  renderDebugRuns();
};

// -- A/B Experiment Condition Switch --
function renderCondition(cond) {
  const resolved = cond === "screen_only" ? "screen_only" : "goal_and_materials";
  document.querySelectorAll("#conditionToggle .ab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.cond === resolved);
  });
}

el("conditionToggle").addEventListener("click", async (e) => {
  const btn = e.target.closest(".ab-btn");
  if (!btn) return;
  const cond = btn.dataset.cond;
  const res = await apiFetch("/api/experiment/condition", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ condition: cond }),
  }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (res?.experiment_condition) {
    curState.experiment_condition = res.experiment_condition;
    renderCondition(res.experiment_condition);
  }
});

// -- Apply Hub State --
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
  btn.textContent = running ? "结束本轮" : "开始陪伴";
  btn.className = running ? "btn danger full" : "btn primary full";

  const pBtn = el("pauseBtn");
  pBtn.classList.toggle("hidden", !running);
  pBtn.textContent = paused ? "继续看屏" : "暂停看屏";

  const goalStr = typeof st.daily_goal === "string" ? st.daily_goal : st.daily_goal?.title || "";
  if (goalStr && document.activeElement !== el("goalInput") && !el("goalInput").value) {
    el("goalInput").value = goalStr;
  }
  renderCondition(st.experiment_condition || "goal_and_materials");
  if (st.materials) renderMaterials(st.materials);
  if (typeof st.personal_knowledge_count === "number") {
    el("kbCountBadge").textContent = st.personal_knowledge_count ? String(st.personal_knowledge_count) : "";
  }
  renderStream();
}

async function refreshPermissionBanner() {
  const nativePerm = await (window.codeskElectron?.getScreenPermission?.().catch(() => null) || Promise.resolve(null));
  const granted = nativePerm ? Boolean(nativePerm.granted) : true;
  el("permAlert").classList.toggle("hidden", granted);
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
      body: JSON.stringify({ text: clean, condition: curState.experiment_condition }),
    });
    const st = await apiFetch("/api/state").then((r) => r.json());
    applyState(st);
    refreshTimeline();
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
    if (target === "knowledge") refreshKnowledge();
    if (target === "settings") {
      refreshSettings();
      refreshDebugRuns();
    }
  };
});

el("openPermBtn").onclick = () => window.codeskElectron?.openScreenSettings?.();

el("sessionBtn").onclick = async () => {
  const status = curState.session_status || "idle";
  if (status === "active" || status === "paused") {
    await apiFetch("/api/session/end", { method: "POST" });
  } else {
    const goal = el("goalInput").value.trim() || "本轮工作";
    await apiFetch("/api/session/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, strategy: "auto", capture_mode: "pixel_plus_ax" }),
    });
  }
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
  refreshTimeline();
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
  const response = await apiFetch("/api/goal", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, target_minutes: 60 }),
  });
  if (!response.ok) return;
  applyState(await apiFetch("/api/state").then((r) => r.json()));
  refreshMaterials();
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
  refreshTimeline();
  refreshDebugRuns();
};

async function init() {
  baseUrl = (await window.codeskElectron?.getBackendUrl()) || "http://127.0.0.1:8895";
  authToken = (await window.codeskElectron?.getBackendToken?.()) || "";
  const st = await apiFetch("/api/state").then((r) => r.json()).catch(() => null);
  if (st) applyState(st);
  refreshTimeline();
  refreshKnowledge();
  refreshPermissionBanner();

  const wsUrl = baseUrl.replace(/^http/, "ws") + `/ws/live?token=${encodeURIComponent(authToken)}`;
  function openWS() {
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "state") applyState(msg.data);
        else if (msg.type === "materials") renderMaterials(msg.data);
        else if (msg.type === "material_candidate") refreshMaterials();
        else if (msg.type === "knowledge" && msg.data?.items) {
          knowledgeItems = msg.data.items;
          renderKnowledge();
        } else if (msg.type === "trace" || msg.type === "pet_state" || msg.type === "chat") {
          refreshTimeline();
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
  setInterval(() => {
    if (curState.session_status === "active") refreshTimeline();
  }, 5000);
}

init();
