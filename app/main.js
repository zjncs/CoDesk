const { app, BrowserWindow, ipcMain, Menu, Tray, globalShortcut, screen, nativeImage, shell } = require("electron");
const { spawn } = require("child_process");
const path = require("path");
const fs = require("fs");
const http = require("http");

const BACKEND_PORT = 8895;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const REPO_ROOT = path.resolve(__dirname, "..");

let petWin = null;
let panelWin = null;
let tray = null;
let backendProc = null;
let panelVisible = false;

function resolvePython() {
  if (process.env.CODESK_PYTHON && fs.existsSync(process.env.CODESK_PYTHON)) {
    return process.env.CODESK_PYTHON;
  }
  const candidates = [
    path.join(REPO_ROOT, ".venv", "bin", "python"),
    path.join(REPO_ROOT, ".venv", "bin", "python3"),
    "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3",
    "/usr/bin/python3",
  ];
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  return "python3";
}

function checkHealth() {
  return new Promise((resolve) => {
    const req = http.get(`${BACKEND_URL}/api/health`, { timeout: 900 }, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function ensureBackendRunning() {
  if (await checkHealth()) {
    return;
  }
  const py = resolvePython();
  backendProc = spawn(py, ["run.py", "--serve", "--port", String(BACKEND_PORT), "--live-capture"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      PYTHONPATH: path.join(REPO_ROOT, "src"),
    },
    stdio: "ignore",
  });

  for (let i = 0; i < 30; i++) {
    if (await checkHealth()) return;
    await new Promise((r) => setTimeout(r, 300));
  }
}

function createPetWindow() {
  const { workArea } = screen.getPrimaryDisplay();
  const winW = 240;
  const winH = 240;

  petWin = new BrowserWindow({
    width: winW,
    height: winH,
    x: Math.round(workArea.x + workArea.width - winW - 24),
    y: Math.round(workArea.y + workArea.height - winH - 18),
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    hasShadow: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  petWin.setAlwaysOnTop(true, "floating");
  petWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  petWin.setIgnoreMouseEvents(true, { forward: true });
  petWin.loadFile(path.join(__dirname, "pet.html"));

  petWin.on("closed", () => {
    petWin = null;
  });
}

function positionPanelNearPet() {
  if (!petWin || !panelWin) return;
  const petBounds = petWin.getBounds();
  const display = screen.getDisplayMatching(petBounds);
  const wa = display.workArea;
  const pw = 390;
  const ph = 540;

  let x = petBounds.x - pw - 8;
  if (x < wa.x + 12) {
    x = petBounds.x + petBounds.width + 8;
  }
  if (x + pw > wa.x + wa.width - 12) {
    x = wa.x + wa.width - pw - 12;
  }

  let y = petBounds.y + petBounds.height - ph;
  if (y < wa.y + 12) {
    y = wa.y + 12;
  }
  if (y + ph > wa.y + wa.height - 12) {
    y = wa.y + wa.height - ph - 12;
  }

  panelWin.setBounds({ x: Math.round(x), y: Math.round(y), width: pw, height: ph });
}

function createPanelWindow() {
  panelWin = new BrowserWindow({
    width: 390,
    height: 540,
    show: false,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    hasShadow: true,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  panelWin.setAlwaysOnTop(true, "floating");
  panelWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  panelWin.loadFile(path.join(__dirname, "panel.html"));

  panelWin.on("blur", () => {
    // Keep open while typing or interacting; user closes via Esc, pet click, or close button
  });

  panelWin.on("closed", () => {
    panelWin = null;
  });
}

function togglePanel(forceState) {
  if (!panelWin) return;
  const next = typeof forceState === "boolean" ? forceState : !panelVisible;
  panelVisible = next;
  if (next) {
    positionPanelNearPet();
    panelWin.show();
    panelWin.focus();
  } else {
    panelWin.hide();
  }
}

function buildContextMenu() {
  return Menu.buildFromTemplate([
    { label: panelVisible ? "收起 CoDesk 卡片" : "打开 CoDesk 卡片", click: () => togglePanel() },
    { type: "separator" },
    {
      label: "开始实时桌面陪伴",
      click: () => {
        http.request(`${BACKEND_URL}/api/session/start`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
        }).end(JSON.stringify({ strategy: "auto", capture_mode: "pixel_plus_ax" }));
      },
    },
    {
      label: "暂停 / 恢复陪伴",
      click: async () => {
        http.get(`${BACKEND_URL}/api/state`, (res) => {
          let raw = "";
          res.on("data", (c) => (raw += c));
          res.on("end", () => {
            try {
              const st = JSON.parse(raw);
              const endpoint = st.session_status === "paused" ? "/api/session/resume" : "/api/session/pause";
              http.request(`${BACKEND_URL}${endpoint}`, { method: "POST" }).end();
            } catch (_) {}
          });
        }).on("error", () => {});
      },
    },
    {
      label: "结束本轮并生成笔记/停点",
      click: () => {
        http.request(`${BACKEND_URL}/api/session/end`, { method: "POST" }).end();
        togglePanel(true);
      },
    },
    { type: "separator" },
    {
      label: "开发者调试日志 (Debug Trace)",
      click: () => shell.openExternal(`${BACKEND_URL}/debug`),
    },
    {
      label: "打开 macOS 录屏权限设置",
      click: () => shell.openExternal("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"),
    },
    { type: "separator" },
    {
      label: "显示 / 隐藏桌宠",
      click: () => {
        if (!petWin) return;
        if (petWin.isVisible()) petWin.hide();
        else petWin.show();
      },
    },
    { label: "退出 CoDesk", click: () => app.quit() },
  ]);
}

function setupTray() {
  const emptyIcon = nativeImage.createEmpty();
  tray = new Tray(emptyIcon);
  tray.setTitle("🐾 CoDesk");
  tray.setToolTip("CoDesk 桌面陪伴桌宠");
  tray.setContextMenu(buildContextMenu());
  tray.on("click", () => togglePanel());
}

// IPC Handlers
ipcMain.on("pet:ignore-mouse", (_evt, ignore) => {
  if (!petWin) return;
  if (ignore) {
    petWin.setIgnoreMouseEvents(true, { forward: true });
  } else {
    petWin.setIgnoreMouseEvents(false);
  }
});

ipcMain.on("pet:move-by", (_evt, { dx, dy }) => {
  if (!petWin) return;
  const b = petWin.getBounds();
  petWin.setPosition(Math.round(b.x + dx), Math.round(b.y + dy));
  if (panelVisible) positionPanelNearPet();
});

ipcMain.on("pet:toggle-panel", () => togglePanel());
ipcMain.on("panel:close", () => togglePanel(false));

ipcMain.on("pet:context-menu", () => {
  if (!petWin) return;
  buildContextMenu().popup({ window: petWin });
});

ipcMain.handle("codesk:backend-url", () => BACKEND_URL);

app.whenReady().then(async () => {
  if (process.platform === "darwin" && app.dock) {
    app.dock.hide();
  }
  await ensureBackendRunning();
  createPetWindow();
  createPanelWindow();
  setupTray();

  globalShortcut.register("CommandOrControl+Shift+Space", () => {
    togglePanel();
  });
});

app.on("will-quit", () => {
  globalShortcut.unregisterAll();
  if (backendProc && !backendProc.killed) {
    try {
      backendProc.kill("SIGTERM");
    } catch (_) {}
  }
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
