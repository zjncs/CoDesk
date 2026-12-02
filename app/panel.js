const el = (id) => document.getElementById(id);
const desktop = window.codeskElectron;
let baseUrl = "http://127.0.0.1:8895";
let state = {};
let token = "";
let snapshot = null;
let capture = "waiting";
let syncAt = Date.now();
let section = "work";
let editingTask = false;
let working = false;
let refreshTimer;

const captureLabels = {
  waiting: "等待采集",
  paused: "未在看屏",
  permission_required: "需要录屏授权",
  capturing: "正在看屏",
  locked: "锁屏时已暂停",
  engine_unavailable: "引擎未连接",
  no_frame: "暂未取得画面",
  frame_rejected: "画面未送达",
  capture_failed: "无法读取画面",
};

const clean = (value) => String(value || "").replace(/\[(?:OBS|INF|CONF)[^\]]*\]\s*/gi, "");
const escaped = (value) => clean(value).replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

async function api(path, data) {
  const response = await fetch(baseUrl + path, {
    headers: { "X-CoDesk-Token": token, ...(data === undefined ? {} : { "Content-Type": "application/json" }) },
    ...(data === undefined ? {} : { method: "POST", body: JSON.stringify(data) }),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => null);
    throw new Error(typeof result?.detail === "string" ? result.detail : `请求失败（${response.status}）`);
  }
  return response.json();
}

function feedback(text) {
  el("feedback").textContent = text;
  el("feedback").classList.toggle("hidden", !text);
}

function action(callback) {
  return async (event) => {
    event.preventDefault();
    if (working) return;
    working = true;
    feedback("");
    try {
      await callback();
    } catch (error) {
      feedback(error.message || "操作未完成，请重试。");
    } finally {
      working = false;
    }
  };
}

function updateTimer() {
  const active = state.session_status === "active" && capture === "capturing";
  const seconds = Math.max(0, Math.floor((state.active_sec || 0) + (active ? (Date.now() - syncAt) / 1000 : 0)));
  el("timerLabel").textContent = state.session_id
    ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")} 已陪伴`
    : "";
}

function showCapture(status) {
  capture = status;
  const label = captureLabels[status] || captureLabels.waiting;
  el("captureLabel").textContent = label;
  el("permDetail").textContent = label;
  el("statusDot").classList.toggle("live", status === "capturing");
  el("permissionBtn").classList.toggle("hidden", status !== "permission_required");
  updateTimer();
}

function renderTrajectory(trajectory) {
  const box = el("trajectory");
  box.classList.toggle("hidden", !trajectory?.steps?.length);
  if (!trajectory?.steps?.length) return;
  const stages = { error: "出现报错", reference: "查到相关资料", edit: "回到编辑器", success: "检查通过" };
  const steps = trajectory.steps.map((item) => stages[item.kind]).filter(Boolean);
  box.innerHTML = `<h2>这一步的进展</h2><p>${escaped(steps.join(" → "))}</p>
    <p class="report-note">${trajectory.outcome === "check_passed"
      ? "屏幕上出现了相关检查通过的结果。"
      : escaped(trajectory.reason || "还没有看到验证结果。")}</p>`;
}

function renderState(next) {
  state = next;
  syncAt = Date.now();
  const session = state.session_status;
  const running = session === "active" || session === "paused";
  const goal = el("goalInput");
  const duration = el("goalMinutes");
  goal.disabled = running && !editingTask;
  duration.disabled = running && !editingTask;
  if (document.activeElement !== goal && !editingTask && (running || !goal.value)) goal.value = state.daily_goal || "";
  if (running && !editingTask) duration.value = state.task?.target_minutes || state.target_minutes || 30;
  el("sessionBtn").textContent = editingTask ? "开始新任务" : session === "active" ? "暂停看屏" : session === "paused" ? "继续看屏" : "开始陪伴";
  el("newTaskBtn").classList.toggle("hidden", !running);
  el("newTaskBtn").textContent = editingTask ? "取消" : "换个任务";
  renderTrajectory(state.task?.trajectory);
  const chat = state.chat_history || [];
  el("chatFeed").innerHTML = chat.length
    ? chat.map((message) => `<div class="msg ${message.role === "user" ? "user" : "assistant"}">${escaped(message.content || message.text)}</div>`).join("")
    : '<div class="empty">开始看屏后，可以直接问当前页面或报错。</div>';
  el("chatFeed").scrollTop = el("chatFeed").scrollHeight;
  updateTimer();
}

async function refreshWork() {
  const [current, resumption] = await Promise.all([api("/api/state?desktop=true"), api("/api/resumption")]);
  renderState(current);
  const changed = resumption.capsule_id !== snapshot?.capsule_id;
  snapshot = resumption;
  const visible = Boolean(resumption.stop_point || resumption.next_step);
  el("resumptionBanner").classList.toggle("hidden", !visible);
  if (!visible) return;
  el("resumptionTitle").textContent = resumption.goal ? `接着做 · ${resumption.goal}` : "接着做";
  el("resumptionBody").textContent = clean(resumption.stop_point);
  el("nextStep").textContent = resumption.next_step ? `下一步：${clean(resumption.next_step)}` : "";
  const evidence = resumption.evidence || [];
  el("evidenceBox").classList.toggle("hidden", !evidence.length);
  el("evidenceList").innerHTML = evidence.map((entry) => `<li>${escaped(entry)}</li>`).join("");
  el("savePointForm").classList.toggle("hidden", !resumption.capsule_id || resumption.status !== "draft");
  if (changed || (!el("pointText").value && document.activeElement !== el("pointText"))) {
    el("pointText").value = clean(resumption.stop_point).slice(0, 280);
  }
}

async function refreshDaily() {
  const [day, library] = await Promise.all([api("/api/daily-report"), api("/api/memory/library")]);
  const list = (items) => items?.length
    ? `<ul>${items.map((item) => `<li>${escaped(item)}</li>`).join("")}</ul>`
    : '<p class="report-note">还没有记录。</p>';
  el("dailyReportBox").innerHTML = `
    <h2>${escaped(day.date)} · 今日回顾</h2>
    <p>${Math.round(day.total_active_minutes || 0)} 分钟陪伴</p>
    <h3>今天确认的进展</h3>${list(day.confirmed_learnings)}
    <h3>下次从哪里继续</h3>${list(day.unfinished_stoppoints)}
    <h3>可复用的排错流程</h3>${list(library.skills)}
    ${library.skills.length ? '<button id="openLibrary" class="btn small">在 Finder 中打开</button>' : ""}`;
  if (el("openLibrary")) el("openLibrary").onclick = () => desktop?.openLibrary?.();
}

async function refreshSettings() {
  const settings = await api("/api/settings");
  el("resumeInput").checked = settings.resume_capture;
  el("cloudInput").checked = settings.allow_cloud;
}

document.querySelectorAll(".tab").forEach((button) => {
  button.onclick = () => {
    section = button.dataset.tab;
    document.querySelectorAll(".tab").forEach((item) => item.classList.toggle("active", item === button));
    document.querySelectorAll(".pane").forEach((pane) => pane.classList.toggle("active", pane.id === `tab-${section}`));
    if (section === "daily") refreshDaily().catch(() => feedback("回顾暂时无法加载。"));
    if (section === "settings") refreshSettings().catch(() => feedback("设置暂时无法加载。"));
  };
});

el("closeBtn").onclick = () => desktop?.closePanel();
window.addEventListener("keydown", (event) => {
  if (event.key === "Escape") desktop?.closePanel();
});

el("goalForm").onsubmit = action(async () => {
  const session = state.session_status;
  if (session === "active" && !editingTask) {
    await api("/api/session/pause", {});
    await api("/api/settings", { resume_capture: false });
  } else {
    const permission = await desktop?.getScreenPermission();
    if (permission && !permission.granted) {
      showCapture("permission_required");
      feedback("请在系统设置开启 CoDesk 的录屏权限。");
      return;
    }
    if (session === "paused" && !editingTask) {
      await api("/api/session/resume", {});
    } else {
      if (editingTask) await api("/api/session/end", {});
      await api("/api/session/start", {
        goal: el("goalInput").value.trim(),
        target_minutes: Number(el("goalMinutes").value),
        capture_mode: "pixel_plus_ax",
      });
      editingTask = false;
    }
  }
  await refreshWork();
});

el("newTaskBtn").onclick = () => {
  editingTask = !editingTask;
  renderState(state);
  if (editingTask) el("goalInput").focus();
};

el("savePointForm").onsubmit = action(async () => {
  if (!snapshot?.capsule_id) return;
  const text = el("pointText").value.trim();
  if (!text) return;
  await api(`/api/capsule/${encodeURIComponent(snapshot.capsule_id)}/confirm`, {
    action: "edit", confirmed_stop_point: text, preference_note: el("preferenceText").value.trim(),
  });
  el("preferenceText").value = "";
  feedback("已记下，下次回来可以直接继续。");
  await refreshWork();
});

el("dismissCue").onclick = action(async () => {
  await api("/api/task/dismiss", {});
  el("taskCue").classList.add("hidden");
});

el("chatForm").onsubmit = action(async () => {
  const input = el("chatInput");
  await api("/api/chat", { text: input.value.trim() });
  input.value = "";
  await refreshWork();
});

el("permissionBtn").onclick = () => desktop?.openScreenSettings();
el("settingsForm").onsubmit = action(async () => {
  const key = el("apiKeyInput").value.trim();
  await api("/api/settings", {
    allow_cloud: el("cloudInput").checked,
    resume_capture: el("resumeInput").checked,
    ...(key ? { vision: { api_key: key }, chat: { api_key: key } } : {}),
  });
  el("apiKeyInput").value = "";
  feedback("已保存设置。");
});

el("redactBtn").onclick = action(async () => {
  const minutes = Number(el("redactMinutes").value);
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) throw new Error("请输入 1 到 1440 分钟。");
  if (!window.confirm(`删除最近 ${minutes} 分钟的本地记录？`)) return;
  await api("/api/privacy/redact", { window_minutes: minutes });
  await refreshWork();
  feedback("已清除这段本地活动记录。");
});

function connect() {
  const socket = new WebSocket(baseUrl.replace(/^http/, "ws") + `/ws/live?token=${encodeURIComponent(token)}`);
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.type === "task_cue") {
      el("taskCueText").textContent = message.data.text;
      el("taskCue").classList.remove("hidden");
    } else if (message.type === "task") {
      renderTrajectory(message.data.trajectory);
    } else if (["state", "capsule", "chat"].includes(message.type)) {
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => refreshWork().catch(() => {}), 300);
    }
  };
  socket.onopen = () => refreshWork().catch(() => {});
  socket.onclose = () => setTimeout(connect, 2000);
}

async function init() {
  baseUrl = (await desktop?.getBackendUrl()) || baseUrl;
  token = (await desktop?.getBackendToken()) || "";
  showCapture((await desktop?.getCaptureStatus()) || "waiting");
  desktop?.onCaptureStatus(showCapture);
  desktop?.onPanelOpen(() => {
    refreshWork().catch(() => feedback("本地引擎暂未连接。"));
    if (section === "daily") refreshDaily().catch(() => {});
  });
  setInterval(updateTimer, 500);
  connect();
}
init();
