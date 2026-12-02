const { app, BrowserWindow, ipcMain, Menu, Tray, globalShortcut, screen, nativeImage, shell, dialog, desktopCapturer, systemPreferences } = require("electron");
const { spawn, execFileSync } = require("child_process");
const path = require("path");
const fs = require("fs");
const http = require("http");

const BACKEND_PORT = 8895;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const BACKEND_ROOT = app.isPackaged
  ? path.join(process.resourcesPath, "backend")
  : path.resolve(__dirname, "..");

let petWin = null;
let panelWin = null;
let tray = null;
let backendProc = null;
let panelVisible = false;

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

const MIN_API_REVISION = 2;

function checkHealth() {
  return new Promise((resolve) => {
    const req = http.get(`${BACKEND_URL}/api/health`, { timeout: 900 }, (res) => {
      let body = "";
      res.on("data", (c) => (body += c));
      res.on("end", () => {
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
  if (health === "stale" && process.platform === "darwin") {
    try {
      execFileSync("pkill", ["-f", `run\\.py.*--port ${BACKEND_PORT}`], { stdio: "ignore" });
      await new Promise((r) => setTimeout(r, 500));
    } catch (_) {}
  }
  const py = resolvePython();
  const dataDir = getDataDir();
  const runPy = path.join(BACKEND_ROOT, "run.py");
  const ocrBin = path.join(BACKEND_ROOT, "bin", "codesk-ocr");
  const logPath = path.join(dataDir, "backend.log");
  let stderrTail = "";

  backendProc = spawn(
    py,
    [
      runPy,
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
        PYTHONPATH: path.join(BACKEND_ROOT, "src"),
        ...(fs.existsSync(ocrBin) ? { CODESK_OCR_BIN: ocrBin } : {}),
      },
      stdio: ["ignore", "pipe", "pipe"],
    }
  );

  const logStream = fs.createWriteStream(logPath, { flags: "a" });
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
      title: "CoDesk 本地引擎未能启动",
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
    const req = http.get(url, { timeout: 1200 }, (res) => {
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
          "Content-Length": data.length,
        },
        timeout: 4000,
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

function startElectronCaptureLoop() {
  if (captureInterval) clearInterval(captureInterval);
  captureInterval = setInterval(async () => {
    if (captureInFlight) return;
    captureInFlight = true;
    try {
      const health = await httpGetJson(`${BACKEND_URL}/api/health`);
      if (!health || health.session_status !== "active") {
        return;
      }
      if (process.platform === "darwin" && typeof systemPreferences.getMediaAccessStatus === "function") {
        if (systemPreferences.getMediaAccessStatus("screen") !== "granted") {
          return;
        }
      }
      const sources = await desktopCapturer.getSources({
        types: ["screen"],
        thumbnailSize: { width: 1280, height: 720 },
      });
      if (!sources || !sources.length) return;
      const jpg = sources[0].thumbnail.toJPEG(78);
      if (!jpg || !jpg.length) return;
      await httpPostJson(`${BACKEND_URL}/api/frame/ingest`, {
        image_b64: jpg.toString("base64"),
      });
    } catch (_) {
      // ignore transient capture errors
    } finally {
      captureInFlight = false;
    }
  }, 2000);
}

app.whenReady().then(async () => {
  if (process.platform === "darwin" && app.dock) {
    app.dock.hide();
  }
  await ensureBackendRunning();
  createPetWindow();
  createPanelWindow();
  setupTray();
  startElectronCaptureLoop();

  globalShortcut.register("CommandOrControl+Shift+Space", () => {
    togglePanel();
  });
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
