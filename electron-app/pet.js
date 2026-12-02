const hitbox = document.getElementById("petHitbox");
const bubble = document.getElementById("bubble");
const statusGem = document.getElementById("statusGem");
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

let bubbleTimer = null;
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

function setPetState(stateName, cueText) {
  const s = stateName || "IDLE";
  document.body.className = `state-${s}`;
  statusGem.setAttribute("fill", GEM_COLORS[s] || GEM_COLORS.IDLE);
  const sleeping = s === "UNKNOWN_REST";
  eyesOpen.style.display = sleeping ? "none" : "block";
  eyesClosed.style.display = sleeping ? "block" : "none";
  if (cueText) showBubble(cueText);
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
    .then((st) => setPetState(st.pet_state, st.running ? "正在安静陪伴中" : "点我打开 CoDesk"))
    .catch(() => {});

  function openWS() {
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "pet_state" && msg.data) {
          setPetState(msg.data.pet_state, msg.data.cue);
        } else if (msg.type === "state" && msg.data) {
          setPetState(msg.data.pet_state);
        } else if (msg.type === "cue" && msg.data?.text) {
          setPetState("SPEAKING_CUE", msg.data.text);
        } else if (msg.type === "capsule" && msg.data) {
          setPetState("NOTING_DIFF", `刚记下：${(msg.data.title || "新要点").slice(0, 18)}`);
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(openWS, 2000);
  }
  openWS();
}

connectBackend();
