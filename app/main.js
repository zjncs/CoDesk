const { app, BrowserWindow, ipcMain, Menu, Tray, globalShortcut, screen, nativeImage, shell, dialog, desktopCapturer, systemPreferences, powerMonitor } = require("electron");
const { spawn, execFile } = require("child_process");
const path = require("path");
const fs = require("fs");
const http = require("http");
const { randomBytes } = require("crypto");

const BACKEND_PORT = 8895;
const APP_TOKEN = randomBytes(32).toString("hex");
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const BACKEND_ROOT = app.isPackaged
  ? path.join(process.resourcesPath, "backend")
  : path.resolve(__dirname, "..");

let petWin = null;
let panelWin = null;
let tray = null;
let backendProc = null;
let panelVisible = false;
let petVisible = true;

function getDataDir() {
  if (app.isPackaged) {
    const dir = app.getPath("userData");
    fs.mkdirSync(dir, { recursive: true });
    return dir;
  }
  const dir = path.join(BACKEND_ROOT, "output");
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function resolvePython() {
  if (process.env.CODESK_PYTHON && fs.existsSync(process.env.CODESK_PYTHON)) {
    return process.env.CODESK_PYTHON;
  }
  const userDataDir = app.isPackaged ? app.getPath("userData") : BACKEND_ROOT;
  const candidates = [
    path.join(userDataDir, ".venv", "bin", "python"),
    path.join(userDataDir, ".venv", "bin", "python3"),
    path.join(BACKEND_ROOT, ".venv", "bin", "python"),
    path.join(BACKEND_ROOT, ".venv", "bin", "python3"),
    "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3",
    "/usr/bin/python3",
  ];
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  return "python3";
}

const MIN_API_REVISION = 3;

function checkHealth() {
  return new Promise((resolve) => {
    const req = http.get(`${BACKEND_URL}/api/health`, { timeout: 900, headers: { "X-CoDesk-Token": APP_TOKEN } }, (res) => {
      let body = "";
      res.on("data", (c) => (body += c));
      res.on("end", () => {
        if (res.statusCode === 401 || res.statusCode === 403) {
          resolve("stale");
          return;
        }
        if (res.statusCode !== 200) {
          resolve("down");
          return;
        }
        try {
          const data = JSON.parse(body);
          if (data && data.service === "codesk" && Number(data.api_revision || 0) >= MIN_API_REVISION) {
            resolve("compatible");
          } else {
            resolve("stale");
          }
        } catch (_) {
          resolve("stale");
        }
      });
    });
    req.on("error", () => resolve("down"));
    req.on("timeout", () => {
      req.destroy();
      resolve("down");
    });
  });
}

async function ensureBackendRunning() {
  const health = await checkHealth();
  if (health === "compatible") {
    return true;
  }
  if (health === "stale") {
    dialog.showErrorBox("Lara Pet", "已有旧版引擎在运行。请先退出旧版 Lara Pet。");
    return false;
  }
  const py = resolvePython();
  const dataDir = getDataDir();
  const runPy = path.join(BACKEND_ROOT, "run.py");
  const ocrBin = path.join(BACKEND_ROOT, "bin", "codesk-ocr");
  const logPath = path.join(dataDir, "backend.log");
  let stderrTail = "";

  const bundled = path.join(BACKEND_ROOT, "engine", "codesk-engine");
  const useBundled = app.isPackaged && fs.existsSync(bundled);
  backendProc = spawn(
    useBundled ? bundled : py,
    [
      ...(useBundled ? [] : [runPy]),
      "--serve",
      "--port",
      String(BACKEND_PORT),
      "--mode",
      "pixel_plus_ax",
      "--data-dir",
      dataDir,
    ],
    {
      cwd: dataDir,
      env: {
        ...process.env,
        CODESK_APP_TOKEN: APP_TOKEN,
        PYTHONPATH: path.join(BACKEND_ROOT, "src"),
        ...(fs.existsSync(ocrBin) ? { CODESK_OCR_BIN: ocrBin } : {}),
      },
      stdio: ["ignore", "pipe", "pipe"],
    }
  );

  const logStream = fs.createWriteStream(logPath, { flags: "a" });
  backendProc.on("error", (err) => logStream.write(`[backend] ${err.code || err.name}\n`));
  backendProc.stdout?.pipe(logStream);
  backendProc.stderr?.on("data", (chunk) => {
    const s = chunk.toString();
    stderrTail = (stderrTail + s).slice(-1200);
    logStream.write(s);
  });

  for (let i = 0; i < 35; i++) {
    if ((await checkHealth()) === "compatible") return true;
    await new Promise((r) => setTimeout(r, 300));
  }

  if (app.isPackaged) {
    dialog.showMessageBox({
      type: "warning",
      title: "Lara Pet 本地引擎未能启动",
      message: "未能连接到本地 Python 引擎（127.0.0.1:8895）",
      detail:
        `使用的 Python: ${py}\n` +
        `日志文件: ${logPath}\n\n` +
        `如首次在干净环境运行，请先安装后端依赖：\n` +
        `python3 -m venv "${path.join(dataDir, ".venv")}" && "${path.join(dataDir, ".venv", "bin", "pip")}" install fastapi uvicorn pydantic httpx pillow numpy\n` +
        (stderrTail ? `\n最近错误:\n${stderrTail.slice(-400)}` : ""),
    });
  }
  return false;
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
  const pw = 384;
  const ph = 510;

  let x = petBounds.x + petBounds.width / 2 - pw / 2;
  if (x < wa.x + 12) x = wa.x + 12;
  if (x + pw > wa.x + wa.width - 12) x = wa.x + wa.width - pw - 12;

  // Anchor directly above the pet's head so the bubble tail points down at the pet
  let y = petBounds.y - ph + 44;
  if (y < wa.y + 10) {
    y = Math.min(wa.y + wa.height - ph - 12, petBounds.y + petBounds.height - 20);
  }

  panelWin.setBounds({ x: Math.round(x), y: Math.round(y), width: pw, height: ph });
}

function createPanelWindow() {
  panelWin = new BrowserWindow({
    width: 384,
    height: 510,
    show: false,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    hasShadow: false,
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
  panelWin.loadFile(path.join(__dirname, "workspace.html"));

  panelWin.on("close", (e) => {
    if (!app.isQuitting) {
      e.preventDefault();
      panelVisible = false;
      panelWin.hide();
    }
  });

  panelWin.on("closed", () => {
    panelWin = null;
  });
}

function setPetVisible(visible) {
  petVisible = Boolean(visible);
  if (petWin && !petWin.isDestroyed()) {
    if (petVisible) {
      petWin.showInactive();
    } else {
      petWin.hide();
      togglePanel(false);
    }
  }
  if (tray) tray.setContextMenu(buildContextMenu());
}

function togglePanel(forceState) {
  if (!panelWin) return;
  const next = typeof forceState === "boolean" ? forceState : !panelVisible;
  if (next && !petVisible) {
    setPetVisible(true);
  }
  panelVisible = next;
  if (next) {
    positionPanelNearPet();
    panelWin.show();
    panelWin.webContents.send("codesk:panel-open");
    panelWin.focus();
  } else {
    panelWin.hide();
  }
}

function buildContextMenu() {
  const items = [
    { label: panelVisible ? "收起气泡" : "打开气泡", click: () => togglePanel() },
    { label: petVisible ? "隐藏桌宠" : "显示桌宠", click: () => setPetVisible(!petVisible) },
    { label: "暂停或继续看屏", click: async () => {
      const state = await httpGetJson(`${BACKEND_URL}/api/health`);
      if (state?.session_status === "active") {
        await httpPostJson(`${BACKEND_URL}/api/session/pause`, {});
        await httpPostJson(`${BACKEND_URL}/api/settings`, { resume_capture: false });
      } else {
        togglePanel(true);
      }
    } },
    { label: "退出 Lara Pet", click: () => app.quit() },
  ];
  if (process.env.CODESK_DEBUG === "1") {
    items.splice(3, 0, { label: "开发者日志", click: () => shell.openExternal(`${BACKEND_URL}/debug?token=${APP_TOKEN}`) });
  }
  return Menu.buildFromTemplate(items);
}

function setupTray() {
  const emptyIcon = nativeImage.createEmpty();
  tray = new Tray(emptyIcon);
  tray.setTitle("🐾 Lara Pet");
  tray.setToolTip("Lara Pet 桌面陪伴桌宠");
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
ipcMain.handle("codesk:backend-token", () => APP_TOKEN);
ipcMain.handle("codesk:screen-permission", async () => {
  if (process.platform === "darwin" && typeof systemPreferences.getMediaAccessStatus === "function") {
    let status = systemPreferences.getMediaAccessStatus("screen");
    if (status !== "granted") {
      try {
        await desktopCapturer.getSources({
          types: ["screen"],
          thumbnailSize: { width: 16, height: 16 },
        });
      } catch (_) {}
      status = systemPreferences.getMediaAccessStatus("screen");
    }
    return { status, granted: status === "granted" };
  }
  return { status: "granted", granted: true };
});

function httpGetJson(url) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: 1200, headers: { "X-CoDesk-Token": APP_TOKEN } }, (res) => {
      let body = "";
      res.on("data", (c) => (body += c));
      res.on("end", () => {
        try {
          resolve(JSON.parse(body));
        } catch (_) {
          resolve(null);
        }
      });
    });
    req.on("error", () => resolve(null));
    req.on("timeout", () => {
      req.destroy();
      resolve(null);
    });
  });
}

function httpPostJson(url, payload) {
  return new Promise((resolve) => {
    const data = Buffer.from(JSON.stringify(payload), "utf8");
    const req = http.request(
      url,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CoDesk-Token": APP_TOKEN,
          "Content-Length": data.length,
        },
        timeout: 12000,
      },
      (res) => {
        res.resume();
        resolve(res.statusCode === 200);
      }
    );
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
    req.write(data);
    req.end();
  });
}

let captureInFlight = false;
let captureInterval = null;
let captureStatus = "waiting";
let screenLocked = false;

function reportCapture(status) {
  if (captureStatus === status) return;
  captureStatus = status;
  fs.appendFile(path.join(getDataDir(), "backend.log"), `[${new Date().toISOString()}] capture: ${status}\n`, () => {});
  for (const win of [petWin, panelWin]) {
    if (win && !win.isDestroyed()) win.webContents.send("codesk:capture-status", status);
  }
}

ipcMain.handle("codesk:capture-status", () => captureStatus);
ipcMain.handle("codesk:open-library", () => shell.openPath(path.join(getDataDir(), "memory")));
ipcMain.handle("codesk:open-notes-folder", () => {
  const dir = path.join(getDataDir(), "memory", "notes");
  fs.mkdirSync(dir, { recursive: true });
  return shell.openPath(dir);
});
ipcMain.handle("codesk:activate-app", (event, appName) => {
  if (!panelWin || event.sender !== panelWin.webContents) {
    throw new Error("只能从 Lara Pet 气泡切换应用");
  }
  const clean = typeof appName === "string" ? appName.trim() : "";
  if (!clean || clean.length > 120 || /[\0\r\n]/.test(clean)) {
    throw new Error("应用名称无效");
  }
  if (process.platform !== "darwin") return false;
  return new Promise((resolve) => {
    execFile("open", ["-a", clean], { timeout: 3000 }, (err) => resolve(!err));
  });
});
ipcMain.handle("codesk:get-pet-visible", () => petVisible);
ipcMain.handle("codesk:set-pet-visible", (_event, visible) => {
  setPetVisible(Boolean(visible));
  return petVisible;
});
ipcMain.handle("codesk:open-material-link", (event, value) => {
  if (!panelWin || event.sender !== panelWin.webContents) {
    throw new Error("只能从 Lara Pet 工作区打开材料");
  }
  if (typeof value !== "string" || value.length > 4096) throw new Error("链接无效");
  const url = new URL(value);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) {
    throw new Error("仅支持普通网页链接");
  }
  return shell.openExternal(url.href);
});
ipcMain.handle("codesk:screen-settings", () => shell.openExternal(
  "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
));

function startElectronCaptureLoop() {
  if (captureInterval) clearInterval(captureInterval);
  captureInterval = setInterval(async () => {
    if (captureInFlight) return;
    captureInFlight = true;
    try {
      const health = await httpGetJson(`${BACKEND_URL}/api/health`);
      if (!health) return reportCapture("engine_unavailable");
      if (screenLocked) return reportCapture("locked");
      if (health.session_status !== "active") return reportCapture("paused");
      if (process.platform === "darwin" && typeof systemPreferences.getMediaAccessStatus === "function") {
        if (systemPreferences.getMediaAccessStatus("screen") !== "granted") {
          return reportCapture("permission_required");
        }
      }
      const sources = await desktopCapturer.getSources({
        types: ["screen"],
        thumbnailSize: { width: 1280, height: 720 },
      });
      const selection = sources.find((source) => source.display_id === String(screen.getPrimaryDisplay().id)) || sources[0];
      if (!selection || selection.thumbnail.isEmpty()) return reportCapture("no_frame");
      const jpg = selection.thumbnail.toJPEG(78);
      if (!jpg.length) return reportCapture("no_frame");
      if (screenLocked) return reportCapture("locked");
      const accepted = await httpPostJson(`${BACKEND_URL}/api/frame/ingest`, {
        image_b64: jpg.toString("base64"),
        session_id: health.session_id,
        idle_seconds: powerMonitor.getSystemIdleTime(),
      });
      reportCapture(accepted ? "capturing" : "frame_rejected");
    } catch (_) {
      reportCapture("capture_failed");
    } finally {
      captureInFlight = false;
    }
  }, 2000);
}

const primaryInstance = app.requestSingleInstanceLock();
if (!primaryInstance) app.quit();
app.on("second-instance", () => togglePanel(true));

if (primaryInstance) app.whenReady().then(async () => {
  if (process.platform === "darwin" && app.dock) {
    app.dock.hide();
  }
  const available = await ensureBackendRunning();
  createPetWindow();
  createPanelWindow();
  setupTray();
  if (available) {
    const settings = await httpGetJson(`${BACKEND_URL}/api/settings`);
    const state = await httpGetJson(`${BACKEND_URL}/api/state`);
    if (settings?.resume_capture && state?.session_status === "idle") {
      await httpPostJson(`${BACKEND_URL}/api/session/start`, {
        goal: state.daily_goal || "",
        capture_mode: "pixel_plus_ax",
        target_minutes: state.goals?.findLast((goal) => goal.title === state.daily_goal)?.target_minutes || 60,
      });
    }
  }
  let suspendedSession = "";
  let privacyTransition = Promise.resolve();
  const suspendCapture = () => {
    screenLocked = true;
    privacyTransition = privacyTransition.then(async () => {
      const health = await httpGetJson(`${BACKEND_URL}/api/health`);
      if (health?.session_status === "active" && await httpPostJson(`${BACKEND_URL}/api/session/pause`, {})) {
        suspendedSession = health.session_id;
        reportCapture("locked");
      }
    });
  };
  const restoreCapture = () => {
    screenLocked = false;
    privacyTransition = privacyTransition.then(async () => {
      const health = suspendedSession && await httpGetJson(`${BACKEND_URL}/api/health`);
      if (!screenLocked && health?.session_id === suspendedSession && health?.session_status === "paused") {
        await httpPostJson(`${BACKEND_URL}/api/session/resume`, {});
      }
      suspendedSession = "";
    });
  };
  powerMonitor.on("lock-screen", suspendCapture);

  powerMonitor.on("unlock-screen", restoreCapture);

  startElectronCaptureLoop();

  globalShortcut.register("CommandOrControl+Shift+Space", () => {
    togglePanel();
  });
});

app.on("before-quit", () => {
  app.isQuitting = true;
});

app.on("will-quit", () => {
  if (captureInterval) clearInterval(captureInterval);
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
