const el = (id) => document.getElementById(id);

let baseUrl = "http://127.0.0.1:8895";
let authToken = "";
let curState = {
  session_status: "idle",
  active_sec: 0,
  capture_mode: "pixel_plus_ax",
  daily_goal: "",
  chat_history: [],
  experiment_condition: "goal_and_materials",
  materials: { goal_title: "", whitelisted: [], candidates: [], dismissed: [] },
};
let syncedActiveSec = 0;
let syncedAtMs = Date.now();
let notesItems = [];
let activeNote = null;
let noteEditing = false;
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
  const timerEl = el("settingTimerText");
  if (timerEl) timerEl.textContent = `本轮 ${fmtMMSS(sec)}`;
}
setInterval(updateLiveTimer, 500);

// -- Frame Lightbox --
function showFrameModal(title, meta, imgSrc) {
  el("frameModalTitle").textContent = title || "原始画面";
  el("frameModalMeta").textContent = meta || "";
  el("frameModalImg").src = imgSrc.startsWith("data:") || imgSrc.startsWith("http")
    ? imgSrc
    : `data:image/jpeg;base64,${imgSrc}`;
  el("frameModal").classList.remove("hidden");
}
el("closeFrameModal").onclick = () => el("frameModal").classList.add("hidden");
el("frameModal").addEventListener("click", (e) => {
  if (e.target === el("frameModal")) el("frameModal").classList.add("hidden");
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") el("frameModal").classList.add("hidden");
});

async function openEventFrame(eventId) {
  const snap = await apiFetch(`/api/timeline/${encodeURIComponent(eventId)}/screenshot`)
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);
  if (snap?.image_b64) {
    showFrameModal(
      `${snap.clock || ""} · ${snap.app_hint || "屏幕画面"}`,
      snap.summary || snap.window_title || "",
      snap.image_b64
    );
  }
}

// -- Tab 1: Workspace Materials & Candidates --
function renderMaterials(matData) {
  const data = matData || { whitelisted: [], candidates: [] };
  const whitelisted = Array.isArray(data.whitelisted) ? data.whitelisted : [];
  const candidates = Array.isArray(data.candidates) ? data.candidates : [];

  const list = el("materialList");
  if (!whitelisted.length) {
    list.innerHTML = `<li class="empty-line">当前目标下还没有材料，开始看屏或添加网页链接后会出现在这里。</li>`;
  } else {
    list.innerHTML = whitelisted
      .map((m) => {
        const titleTip = m.url || m.window_title || m.app_name || m.label;
        const kind = m.url ? "url" : m.app_name ? "app" : "snapshot";
        return `
          <li class="ws-item">
            <button type="button" class="ws-main-btn" data-open-kind="${kind}" data-url="${esc(m.url)}" data-app="${esc(m.app_name)}" data-mat-id="${esc(m.material_id)}" title="${esc(titleTip)}">
              <span class="ws-label">${esc(m.label)}</span>
              <span class="ws-arrow">↗</span>
            </button>
            ${m.has_screenshot ? `<button type="button" class="ws-mini-btn" data-peek-shot="${esc(m.material_id)}" title="查看当时画面">🖼</button>` : ""}
            <button type="button" class="ws-mini-btn del" data-del-mat="${esc(m.material_id)}" title="归错了，移出">×</button>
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
      .slice(-3)
      .map(
        (c) => `
        <li class="cand-item">
          <span class="cand-name" title="${esc(c.window_title || c.app_name)}">${esc(c.label)}</span>
          <div class="cand-btns">
            <button type="button" class="btn xs primary" data-cand-accept="${esc(c.material_id)}">加入</button>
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

el("materialList").addEventListener("click", async (e) => {
  const delId = e.target.getAttribute("data-del-mat");
  if (delId) {
    const res = await apiFetch(`/api/materials/${encodeURIComponent(delId)}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "delete" }),
    }).then((r) => r.json()).catch(() => null);
    if (res?.materials) renderMaterials(res.materials);
    return;
  }

  const peekId = e.target.getAttribute("data-peek-shot");
  if (peekId) {
    const snap = await apiFetch(`/api/materials/${encodeURIComponent(peekId)}/screenshot`)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
    if (snap?.image_b64) {
      showFrameModal(snap.label || "当时画面", snap.window_title || snap.app_name || "", snap.image_b64);
    }
    return;
  }

  const btn = e.target.closest(".ws-main-btn");
  if (!btn) return;
  const kind = btn.getAttribute("data-open-kind");
  if (kind === "url") {
    const url = btn.getAttribute("data-url");
    if (url) window.codeskElectron?.openMaterialLink?.(url).catch(() => {});
  } else if (kind === "app") {
    const appName = btn.getAttribute("data-app");
    if (appName) {
      const ok = await window.codeskElectron?.activateApp?.(appName).catch(() => false);
      if (!ok) {
        const mid = btn.getAttribute("data-mat-id");
        const snap = await apiFetch(`/api/materials/${encodeURIComponent(mid)}/screenshot`)
          .then((r) => (r.ok ? r.json() : null))
          .catch(() => null);
        if (snap?.image_b64) showFrameModal(snap.label, snap.window_title || appName, snap.image_b64);
      }
    }
  } else {
    const mid = btn.getAttribute("data-mat-id");
    const snap = await apiFetch(`/api/materials/${encodeURIComponent(mid)}/screenshot`)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
    if (snap?.image_b64) showFrameModal(snap.label, snap.window_title || "", snap.image_b64);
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

el("toggleAddLink").onclick = () => {
  const form = el("materialForm");
  form.classList.toggle("hidden");
  if (!form.classList.contains("hidden")) el("materialUrl").focus();
};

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
      body: JSON.stringify({ kind: "url", url: parsed.href, label: title || parsed.hostname }),
    });
    if (!res.ok) throw new Error("fail");
    const data = await res.json();
    el("materialForm").reset();
    el("materialForm").classList.add("hidden");
    renderMaterials(data.materials);
  } catch (_) {
    fb.textContent = "请输入有效网页链接";
  }
};

// -- Today's Branching Trajectory --
function renderTrajectoryStageCard(stageObj) {
  const nodes = Array.isArray(stageObj.nodes) ? stageObj.nodes : [];
  return `
    <div class="traj-card">
      <div class="traj-stage">${esc(stageObj.stage)}</div>
      <div class="traj-nodes">
        ${nodes
          .map(
            (n) => `
          <button type="button" class="traj-node-btn" data-traj-event="${esc(n.event_id)}" title="${esc(n.summary || n.window_title)}">
            <span class="traj-node-text">${esc(n.clock)} · ${esc(n.window_title || n.app_hint || "画面")}</span>
            ${n.has_screenshot ? `<span>🖼</span>` : ""}
          </button>`
          )
          .join("")}
      </div>
    </div>`;
}

async function openTrajectory() {
  el("workspaceMain").classList.add("hidden");
  el("trajectoryPane").classList.remove("hidden");
  const data = await apiFetch("/api/trajectory").then((r) => r.json()).catch(() => ({ steps: [] }));
  const steps = Array.isArray(data.steps) ? data.steps : [];
  const box = el("trajectoryFlow");
  if (!steps.length) {
    box.innerHTML = `<div class="empty-line">开启看屏后，这里会按「看课件 → 查例题 / 写练习 → 整理笔记」展开今日轨迹，点节点可回到对应画面。</div>`;
    return;
  }
  const parts = [];
  steps.forEach((step, idx) => {
    if (idx > 0) parts.push(`<div class="traj-arrow">↓</div>`);
    if (step.type === "branch" && Array.isArray(step.branches)) {
      parts.push(`<div class="traj-branches">${step.branches.map(renderTrajectoryStageCard).join("")}</div>`);
    } else {
      parts.push(renderTrajectoryStageCard(step));
    }
  });
  box.innerHTML = parts.join("");
}

el("openTrajectoryBtn").onclick = () => openTrajectory();
el("backWorkspaceBtn").onclick = () => {
  el("trajectoryPane").classList.add("hidden");
  el("workspaceMain").classList.remove("hidden");
};
el("trajectoryFlow").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-traj-event]");
  if (!btn) return;
  openEventFrame(btn.getAttribute("data-traj-event"));
});

// -- Tab 2: Knowledge Base (Portable Illustrated Markdown Notes) --
function renderMarkdownPreview(md) {
  const lines = String(md || "").split("\n");
  const out = [];
  let inList = false;
  for (const raw of lines) {
    const line = raw.trimEnd();
    if (!line.trim()) {
      if (inList) { out.push("</ul>"); inList = false; }
      continue;
    }
    const imgMatch = line.match(/^!\[(.*?)\]\(assets\/([^)]+)\)$/);
    if (imgMatch) {
      if (inList) { out.push("</ul>"); inList = false; }
      const alt = esc(imgMatch[1]);
      const file = encodeURIComponent(imgMatch[2]);
      const src = `${baseUrl}/api/notes/assets/${file}?token=${encodeURIComponent(authToken)}`;
      out.push(`<img src="${src}" alt="${alt}" data-note-img="${src}" data-note-alt="${alt}" />`);
      continue;
    }
    if (line.startsWith("### ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h3>${esc(line.slice(4))}</h3>`);
    } else if (line.startsWith("## ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h2>${esc(line.slice(3))}</h2>`);
    } else if (line.startsWith("# ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h1>${esc(line.slice(2))}</h1>`);
    } else if (line.startsWith("- ")) {
      if (!inList) { out.push("<ul>"); inList = true; }
      const formatted = esc(line.slice(2)).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
      out.push(`<li>${formatted}</li>`);
    } else {
      if (inList) { out.push("</ul>"); inList = false; }
      const formatted = esc(line).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
      out.push(`<p>${formatted}</p>`);
    }
  }
  if (inList) out.push("</ul>");
  return out.join("");
}

function renderNotesList() {
  const list = el("notesList");
  if (!notesItems.length) {
    list.innerHTML = `<li class="empty-line">还没有 Markdown 笔记。点击上方「整理本节课」，CoDesk 会从本轮画面挑出关键截图与要点生成可带走的笔记。</li>`;
    return;
  }
  list.innerHTML = notesItems
    .map(
      (n) => `
      <li class="note-row" data-note-slug="${esc(n.slug)}">
        <div>
          <div class="note-title">${esc(n.title)}</div>
          <div class="note-file">${esc(n.filename)}</div>
        </div>
        <span class="ws-arrow">→</span>
      </li>`
    )
    .join("");
}

function openNoteReader(note) {
  activeNote = note;
  noteEditing = false;
  el("notesListPane").classList.add("hidden");
  el("noteReaderPane").classList.remove("hidden");
  el("notePreview").innerHTML = renderMarkdownPreview(note.content);
  el("notePreview").classList.remove("hidden");
  el("noteEditor").value = note.content || "";
  el("noteEditor").classList.add("hidden");
  el("toggleNoteEditBtn").textContent = "编辑";
  el("saveNoteBtn").classList.add("hidden");
}

async function refreshNotes() {
  const data = await apiFetch("/api/notes").then((r) => r.json()).catch(() => ({ items: [] }));
  notesItems = Array.isArray(data.items) ? data.items : [];
  renderNotesList();
}

el("compileNoteBtn").onclick = async () => {
  const toast = el("compileToast");
  toast.textContent = "正在从本轮画面整理笔记…";
  const res = await apiFetch("/api/notes/compile", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ goal_title: el("goalInput").value.trim() || curState.daily_goal || "" }),
  }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (res?.note) {
    notesItems = res.items || notesItems;
    renderNotesList();
    toast.textContent = `已生成 ${res.note.filename}`;
    setTimeout(() => { toast.textContent = ""; }, 2500);
    openNoteReader(res.note);
  } else {
    toast.textContent = "整理失败，请稍后再试";
  }
};

el("openNotesDirBtn").onclick = () => window.codeskElectron?.openNotesFolder?.();

el("notesList").addEventListener("click", (e) => {
  const row = e.target.closest("[data-note-slug]");
  if (!row) return;
  const slug = row.getAttribute("data-note-slug");
  const found = notesItems.find((n) => n.slug === slug);
  if (found) openNoteReader(found);
});

el("backNotesBtn").onclick = () => {
  el("noteReaderPane").classList.add("hidden");
  el("notesListPane").classList.remove("hidden");
  activeNote = null;
};

el("toggleNoteEditBtn").onclick = () => {
  if (!activeNote) return;
  noteEditing = !noteEditing;
  el("notePreview").classList.toggle("hidden", noteEditing);
  el("noteEditor").classList.toggle("hidden", !noteEditing);
  el("saveNoteBtn").classList.toggle("hidden", !noteEditing);
  el("toggleNoteEditBtn").textContent = noteEditing ? "预览" : "编辑";
  if (!noteEditing) {
    el("notePreview").innerHTML = renderMarkdownPreview(el("noteEditor").value);
  }
};

el("saveNoteBtn").onclick = async () => {
  if (!activeNote) return;
  const content = el("noteEditor").value;
  const res = await apiFetch(`/api/notes/${encodeURIComponent(activeNote.slug)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (res?.note) {
    notesItems = res.items || notesItems;
    renderNotesList();
    openNoteReader(res.note);
  }
};

el("deleteNoteBtn").onclick = async () => {
  if (!activeNote) return;
  const res = await apiFetch(`/api/notes/${encodeURIComponent(activeNote.slug)}`, { method: "DELETE" })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);
  if (res) {
    notesItems = res.items || [];
    renderNotesList();
    el("noteReaderPane").classList.add("hidden");
    el("notesListPane").classList.remove("hidden");
    activeNote = null;
  }
};

el("notePreview").addEventListener("click", (e) => {
  const img = e.target.closest("[data-note-img]");
  if (!img) return;
  showFrameModal(img.getAttribute("data-note-alt") || "笔记截图", "", img.getAttribute("data-note-img"));
});

// -- Tab 3: Chat with Source Frames --
function renderChat() {
  const box = el("chatStream");
  const chats = curState.chat_history || [];
  if (!chats.length) {
    box.innerHTML = `<div class="msg assistant">直接问眼下这件事吧，比如「刚才那页 PPT 的 95% 是什么意思？」，回答会附上对应的来源画面。</div>`;
    return;
  }
  box.innerHTML = chats
    .map((m) => {
      const isUser = m.role === "user";
      const frames = !isUser && Array.isArray(m.selected_frames) ? m.selected_frames.filter((f) => f && f.event_id) : [];
      const chips = frames.length
        ? `<div class="msg-sources">${frames
            .map(
              (f) => `<button type="button" class="source-chip" data-src-event="${esc(f.event_id)}">🖼 ${esc(f.clock || "")} ${esc(f.app || "来源画面")}</button>`
            )
            .join("")}</div>`
        : "";
      return `<div class="msg ${isUser ? "user" : "assistant"}">${esc(m.text || m.content || "")}${chips}</div>`;
    })
    .join("");
  box.scrollTop = box.scrollHeight;
}

el("chatStream").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-src-event]");
  if (!btn) return;
  openEventFrame(btn.getAttribute("data-src-event"));
});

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
  } finally {
    sending = false;
    el("sendBtn").disabled = false;
    el("chatInput").focus();
  }
}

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
  const p = e.target.getAttribute("data-prompt");
  if (p) sendChat(p);
});

// -- Tab 4: Settings & Advanced --
async function toggleCaptureStartPause() {
  const status = curState.session_status || "idle";
  if (status === "active") {
    await apiFetch("/api/session/pause", { method: "POST" });
  } else if (status === "paused") {
    await apiFetch("/api/session/resume", { method: "POST" });
  } else {
    const goal = el("goalInput").value.trim() || curState.daily_goal || "当前任务";
    const captureMode = el("captureScopeSelect").value || "pixel_plus_ax";
    await apiFetch("/api/session/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, strategy: "auto", capture_mode: captureMode }),
    });
  }
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
}

el("statusPill").onclick = () => toggleCaptureStartPause();
el("pauseResumeBtn").onclick = () => toggleCaptureStartPause();
el("endSessionBtn").onclick = async () => {
  await apiFetch("/api/session/end", { method: "POST" });
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
};
el("hidePetBtn").onclick = () => window.codeskElectron?.setPetVisible?.(false);
el("closeBubbleBtn").onclick = () => window.codeskElectron?.closePanel?.();
el("openPermBtn").onclick = () => window.codeskElectron?.openScreenSettings?.();

el("redactBtn").onclick = async () => {
  const mins = Math.max(1, Math.min(120, Number(el("redactMinutes").value || 5)));
  await apiFetch("/api/privacy/redact", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ window_minutes: mins, reason: "user_privacy_purge" }),
  });
  el("redactToast").textContent = `已删除最近 ${mins} 分钟记录`;
  setTimeout(() => { el("redactToast").textContent = ""; }, 2800);
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
};

async function refreshSettings() {
  const st = await apiFetch("/api/settings").then((r) => r.json()).catch(() => null);
  if (!st) return;
  el("visionModelInput").value = st.vision?.model || "qwen3-vl-plus";
  el("chatModelInput").value = st.chat?.model || "qwen-plus";
  if (st.chat?.api_key_set) {
    el("apiKeyInput").placeholder = `已配置 (${st.chat.api_key_masked})，留空沿用`;
  }
}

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
  setTimeout(() => { el("saveToast").textContent = ""; }, 2000);
  refreshSettings();
};

function renderCondition(cond) {
  const resolved = cond === "screen_only" ? "screen_only" : "goal_and_materials";
  document.querySelectorAll("#conditionToggle .ab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.cond === resolved);
  });
}

el("conditionToggle").addEventListener("click", async (e) => {
  const btn = e.target.closest(".ab-btn");
  if (!btn) return;
  const res = await apiFetch("/api/experiment/condition", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ condition: btn.dataset.cond }),
  }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (res?.experiment_condition) {
    curState.experiment_condition = res.experiment_condition;
    renderCondition(res.experiment_condition);
  }
});

async function refreshDebugRuns() {
  const data = await apiFetch("/api/debug/runs?limit=15").then((r) => r.json()).catch(() => ({ items: [] }));
  const items = Array.isArray(data.items) ? data.items : [];
  const box = el("debugRunsList");
  if (!items.length) {
    box.innerHTML = `<div class="setting-sub">暂无调试记录</div>`;
    return;
  }
  box.innerHTML = items
    .map(
      (r) => `
      <div class="debug-item">
        <div><strong>${esc(r.clock)}</strong> · ${r.experiment_condition === "screen_only" ? "仅看屏" : "目标+材料"} · ${esc(r.prompt_version)}</div>
        <div>问：${esc((r.user_question || "").slice(0, 48))}</div>
      </div>`
    )
    .join("");
}
el("refreshDebugBtn").onclick = () => refreshDebugRuns();
el("clearDebugBtn").onclick = async () => {
  await apiFetch("/api/debug/runs", { method: "DELETE" });
  refreshDebugRuns();
};

// -- Goal Submit & Bottom 4-Tab Nav --
el("goalForm").onsubmit = async (e) => {
  e.preventDefault();
  const title = el("goalInput").value.trim();
  if (!title) return;
  el("goalInput").blur();
  await apiFetch("/api/goal", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, target_minutes: 60 }),
  });
  const st = await apiFetch("/api/state").then((r) => r.json());
  applyState(st);
  refreshMaterials();
};

document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    btn.classList.add("active");
    const target = btn.dataset.view;
    el(`view-${target}`).classList.add("active");
    if (target === "workspace") refreshMaterials();
    if (target === "knowledge") refreshNotes();
    if (target === "settings") {
      refreshSettings();
      refreshDebugRuns();
    }
  };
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

  const pill = el("statusPill");
  pill.className = "status-pill" + (status === "active" ? " active" : paused ? " paused" : "");
  el("statusText").textContent = status === "active" ? "看屏中" : paused ? "已暂停" : "待机";

  el("pauseResumeBtn").textContent = status === "active" ? "暂停看屏" : paused ? "继续看屏" : "开始看屏";
  el("endSessionBtn").classList.toggle("hidden", !running);
  if (st.capture_mode) el("captureScopeSelect").value = st.capture_mode;

  const goalStr = typeof st.daily_goal === "string" ? st.daily_goal : st.daily_goal?.title || "";
  if (goalStr && document.activeElement !== el("goalInput")) {
    el("goalInput").value = goalStr;
  }

  renderCondition(st.experiment_condition || "goal_and_materials");
  if (st.materials) renderMaterials(st.materials);
  renderChat();
}

async function refreshPermissionBanner() {
  const nativePerm = await (window.codeskElectron?.getScreenPermission?.().catch(() => null) || Promise.resolve(null));
  const granted = nativePerm ? Boolean(nativePerm.granted) : true;
  el("permAlert").classList.toggle("hidden", granted);
}

async function init() {
  baseUrl = (await window.codeskElectron?.getBackendUrl()) || "http://127.0.0.1:8895";
  authToken = (await window.codeskElectron?.getBackendToken?.()) || "";
  const st = await apiFetch("/api/state").then((r) => r.json()).catch(() => null);
  if (st) applyState(st);
  refreshNotes();
  refreshPermissionBanner();

  window.codeskElectron?.onPanelOpen?.(() => {
    refreshMaterials();
    refreshPermissionBanner();
  });

  const wsUrl = baseUrl.replace(/^http/, "ws") + `/ws/live?token=${encodeURIComponent(authToken)}`;
  function openWS() {
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "state") applyState(msg.data);
        else if (msg.type === "materials") renderMaterials(msg.data);
        else if (msg.type === "material_candidate") refreshMaterials();
        else if (msg.type === "notes" && msg.data?.items) {
          notesItems = msg.data.items;
          renderNotesList();
        } else if (msg.type === "chat") {
          apiFetch("/api/state").then((r) => r.json()).then(applyState).catch(() => {});
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
}

init();
