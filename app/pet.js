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
  COMPANION_QUIET: "正在采集",
  NOTING_DIFF: "已记下",
  UNKNOWN_REST: "已暂停",
  SPEAKING_CUE: "待确认",
  CELEBRATE: "已确认",
};

let bubbleTimer = null;
let noteResetTimer = null;
let pendingDraftCount = 0;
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
    let label = badgeOverride || STATE_LABELS[s] || "待机";
    if (!badgeOverride && s === "COMPANION_QUIET" && pendingDraftCount > 0) {
      label = `正在采集 · ${pendingDraftCount}待确认`;
    } else if (!badgeOverride && s === "IDLE" && pendingDraftCount > 0) {
      label = `${pendingDraftCount}条待确认`;
    }
    statusPillText.textContent = label;
  }
  if (cueText) showBubble(cueText);
}

function applyHubState(st) {
  if (!st) return;
  sessionStatus = st.session_status || st.status || "idle";
  const caps = Array.isArray(st.capsules) ? st.capsules : [];
  pendingDraftCount = caps.filter((c) => c.status === "draft").length;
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
  const wsUrl = baseUrl.replace(/^http/, "ws") + "/ws/live";

  fetch(`${baseUrl}/api/state`)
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
          setPetState(msg.data.pet_state, msg.data.cue);
        } else if (msg.type === "state" && msg.data) {
          applyHubState(msg.data);
        } else if (msg.type === "cue" && msg.data?.text) {
          setPetState("SPEAKING_CUE", msg.data.text);
        } else if (msg.type === "capsule" && msg.data) {
          if (msg.data.status === "deleted") {
            setPetState(sessionStatus === "active" ? "COMPANION_QUIET" : "IDLE", "已删去卡片", "已清理");
          } else {
            setPetState("NOTING_DIFF", `已记下：${(msg.data.title || "新停点").slice(0, 18)}`, "已记下");
            if (noteResetTimer) clearTimeout(noteResetTimer);
            noteResetTimer = setTimeout(() => {
              if (sessionStatus === "active") setPetState("COMPANION_QUIET");
            }, 4200);
          }
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
}

connectBackend();
