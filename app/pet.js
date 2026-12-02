const hitbox = document.getElementById("petHitbox");
const bubble = document.getElementById("bubble");
const statusGem = document.getElementById("statusGem");
const statusPillText = document.getElementById("statusPillText");
const pupilL = document.getElementById("pupilL");
const pupilR = document.getElementById("pupilR");
const eyesOpen = document.getElementById("eyesOpen");
const eyesClosed = document.getElementById("eyesClosed");

const GEM_COLORS = {
  IDLE: "#64748b",
  COMPANION_QUIET: "#34d399",
  NOTING_DIFF: "#38bdf8",
  UNKNOWN_REST: "#fbbf24",
  SPEAKING_CUE: "#a78bfa",
  CELEBRATE: "#f472b6",
};

const STATE_LABELS = {
  IDLE: "待机",
  COMPANION_QUIET: "陪伴中",
  NOTING_DIFF: "陪伴中",
  UNKNOWN_REST: "安静陪伴",
  SPEAKING_CUE: "陪伴中",
  CELEBRATE: "已记下",
};

let bubbleTimer = null;
let captureStatus = "waiting";
const captureLabels = {
  permission_required: "需要录屏授权",
  paused: "未在看屏",
  locked: "锁屏时已暂停",
  engine_unavailable: "引擎未连接",
  no_frame: "等待画面",
  capture_failed: "暂时无法看屏",
  frame_rejected: "画面未送达",
};
let sessionStatus = "idle";
let dragging = false;
let moved = false;
let lastScreenX = 0;
let lastScreenY = 0;

function showBubble(text, durationMs = 5500) {
  if (!text) return;
  bubble.textContent = text;
  bubble.classList.add("show");
  if (bubbleTimer) clearTimeout(bubbleTimer);
  bubbleTimer = setTimeout(() => bubble.classList.remove("show"), durationMs);
}

function setPetState(stateName, cueText, badgeOverride) {
  const s = stateName || "IDLE";
  document.body.className = `state-${s}`;
  statusGem.setAttribute("fill", GEM_COLORS[s] || GEM_COLORS.IDLE);
  const sleeping = s === "UNKNOWN_REST";
  eyesOpen.style.display = sleeping ? "none" : "block";
  eyesClosed.style.display = sleeping ? "block" : "none";
  if (statusPillText) {
    statusPillText.textContent = badgeOverride || captureLabels[captureStatus] || STATE_LABELS[s] || "待机";
  }
  if (cueText) showBubble(cueText);
}

function applyHubState(st) {
  if (!st) return;
  sessionStatus = st.session_status || st.status || "idle";
  let derivedState = st.pet_state || "IDLE";
  if (sessionStatus === "paused") {
    derivedState = "UNKNOWN_REST";
  } else if (sessionStatus === "active" && derivedState === "IDLE") {
    derivedState = "COMPANION_QUIET";
  }
  setPetState(derivedState);
}

// Click-through everywhere except the pet body
hitbox.addEventListener("mouseenter", () => {
  window.codeskElectron?.setIgnoreMouse(false);
});
hitbox.addEventListener("mouseleave", () => {
  if (!dragging) {
    window.codeskElectron?.setIgnoreMouse(true);
  }
});

// Subtle eye tracking when hovering near pet
window.addEventListener("mousemove", (e) => {
  const cx = 120;
  const cy = 155;
  const dx = Math.max(-2.6, Math.min(2.6, (e.clientX - cx) / 30));
  const dy = Math.max(-2.2, Math.min(2.2, (e.clientY - cy) / 30));
  pupilL.setAttribute("cx", (55.5 + dx).toFixed(1));
  pupilL.setAttribute("cy", (65.5 + dy).toFixed(1));
  pupilR.setAttribute("cx", (87.5 + dx).toFixed(1));
  pupilR.setAttribute("cy", (65.5 + dy).toFixed(1));

  if (dragging) {
    const moveX = e.screenX - lastScreenX;
    const moveY = e.screenY - lastScreenY;
    if (Math.abs(moveX) > 2 || Math.abs(moveY) > 2) moved = true;
    lastScreenX = e.screenX;
    lastScreenY = e.screenY;
    window.codeskElectron?.movePetBy(moveX, moveY);
  }
});

hitbox.addEventListener("mousedown", (e) => {
  if (e.button === 2) {
    window.codeskElectron?.showContextMenu();
    return;
  }
  if (e.button !== 0) return;
  dragging = true;
  moved = false;
  lastScreenX = e.screenX;
  lastScreenY = e.screenY;
});

window.addEventListener("mouseup", (e) => {
  if (!dragging) return;
  dragging = false;
  if (!moved && e.button === 0) {
    window.codeskElectron?.togglePanel();
  }
});

hitbox.addEventListener("contextmenu", (e) => {
  e.preventDefault();
  window.codeskElectron?.showContextMenu();
});

// Connect to local Python CoDesk engine WebSocket
async function connectBackend() {
  const baseUrl = (await window.codeskElectron?.getBackendUrl()) || "http://127.0.0.1:8895";
  const token = (await window.codeskElectron?.getBackendToken()) || "";
  const wsUrl = baseUrl.replace(/^http/, "ws") + `/ws/live?token=${encodeURIComponent(token)}`;

  fetch(`${baseUrl}/api/state?desktop=true`, { headers: { "X-CoDesk-Token": token } })
    .then((r) => r.json())
    .then((st) => {
      applyHubState(st);
      if (st.session_status === "active") {
        showBubble("正在采集 · 随时可点我查看");
      } else if (st.session_status === "paused") {
        showBubble("已暂停采集");
      } else {
        showBubble("点我打开 CoDesk");
      }
    })
    .catch(() => {});

  function openWS() {
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "pet_state" && msg.data) {
          setPetState(msg.data.pet_state);
        } else if (msg.type === "state" && msg.data) {
          applyHubState(msg.data);
        } else if (msg.type === "task_cue" && msg.data?.text) {
          setPetState("SPEAKING_CUE", msg.data.text);
        } else if (msg.type === "capsule" && msg.data) {
          if (msg.data.status === "deleted") {
            setPetState(sessionStatus === "active" ? "COMPANION_QUIET" : "IDLE", "已删去卡片", "已清理");
          } else {
            if (msg.data.status === "confirmed" || msg.data.status === "edited") {
              setPetState("CELEBRATE", "已记下，下次可以接着做。");
            }
          }
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
}

function applyCaptureStatus(status) {
  captureStatus = status;
  if (status !== "capturing") setPetState("IDLE", "", captureLabels[status] || "准备看屏");
  else if (sessionStatus === "active") setPetState("COMPANION_QUIET");
}
window.codeskElectron?.getCaptureStatus().then(applyCaptureStatus);
window.codeskElectron?.onCaptureStatus(applyCaptureStatus);
connectBackend();
