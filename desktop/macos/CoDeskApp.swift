import Cocoa
import WebKit

class FloatingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

class CoDeskAppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    var window: FloatingPanel!
    var webView: WKWebView!
    var statusItem: NSStatusItem!
    var backendProcess: Process?
    var isCompact: Bool = false
    let backendURL = URL(string: "http://127.0.0.1:8895")!

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        startPythonBackend()
        setupStatusBar()
        setupFloatingWindow()
        waitAndLoadBackend(retries: 30)
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let proc = backendProcess, proc.isRunning {
            proc.terminate()
        }
    }

    private func projectRoot() -> String {
        if let envRoot = ProcessInfo.processInfo.environment["CODESK_ROOT"], !envRoot.isEmpty {
            return envRoot
        }
        // CoDesk.app lives in <projectRoot>/dist/CoDesk.app
        let bundlePath = Bundle.main.bundlePath
        let distDir = (bundlePath as NSString).deletingLastPathComponent
        let rootDir = (distDir as NSString).deletingLastPathComponent
        if FileManager.default.fileExists(atPath: (rootDir as NSString).appendingPathComponent("run.py")) {
            return rootDir
        }
        return "/Users/zjn/Desktop/DL-engine/CoDesk"
    }

    private func pythonExecutable() -> String {
        if let envPy = ProcessInfo.processInfo.environment["CODESK_PYTHON"], !envPy.isEmpty {
            return envPy
        }
        let candidates = [
            "/Users/zjn/Desktop/DL-engine/infera-button-demo/.venv/bin/python",
            "/usr/bin/python3"
        ]
        for c in candidates where FileManager.default.isExecutableFile(atPath: c) {
            return c
        }
        return "/usr/bin/python3"
    }

    private func startPythonBackend() {
        let root = projectRoot()
        let py = pythonExecutable()
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: py)
        proc.currentDirectoryURL = URL(fileURLWithPath: root)
        proc.arguments = ["run.py", "--serve", "--port", "8895", "--live-capture"]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = (root as NSString).appendingPathComponent("src")
        proc.environment = env
        let nullPipe = Pipe()
        proc.standardOutput = nullPipe
        proc.standardError = nullPipe
        do {
            try proc.run()
            backendProcess = proc
        } catch {
            NSLog("CoDesk: failed to launch Python backend: \(error)")
        }
    }

    private func setupStatusBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            btn.title = "🐾 CoDesk"
        }
        let menu = NSMenu()
        menu.addItem(NSMenuItem(title: "显示 / 隐藏 CoDesk", action: #selector(toggleVisible), keyEquivalent: "h"))
        menu.addItem(NSMenuItem(title: "切换悬浮迷你 / 完整工作台", action: #selector(toggleSize), keyEquivalent: "m"))
        menu.addItem(NSMenuItem(title: "切换置顶", action: #selector(toggleAlwaysOnTop), keyEquivalent: "t"))
        menu.addItem(NSMenuItem.separator())
        menu.addItem(NSMenuItem(title: "退出 CoDesk", action: #selector(quitApp), keyEquivalent: "q"))
        statusItem.menu = menu
    }

    private func setupFloatingWindow() {
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let width: CGFloat = 920
        let height: CGFloat = 620
        let x = screenFrame.maxX - width - 24
        let y = screenFrame.minY + 28
        let rect = NSRect(x: x, y: y, width: width, height: height)

        window = FloatingPanel(
            contentRect: rect,
            styleMask: [.titled, .closable, .resizable, .miniaturizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "CoDesk"
        window.titlebarAppearsTransparent = true
        window.isMovableByWindowBackground = true
        window.level = .floating
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        window.backgroundColor = NSColor(calibratedRed: 0.04, green: 0.05, blue: 0.09, alpha: 0.94)
        window.isOpaque = false
        window.hasShadow = true

        let config = WKWebViewConfiguration()
        webView = WKWebView(frame: window.contentView!.bounds, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        window.contentView?.addSubview(webView)
        window.makeKeyAndOrderFront(nil)
    }

    private func waitAndLoadBackend(retries: Int) {
        let healthURL = URL(string: "http://127.0.0.1:8895/api/health")!
        var req = URLRequest(url: healthURL)
        req.timeoutInterval = 1.0
        URLSession.shared.dataTask(with: req) { [weak self] _, resp, _ in
            guard let self = self else { return }
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                DispatchQueue.main.async {
                    self.webView.load(URLRequest(url: self.backendURL))
                }
            } else if retries > 0 {
                DispatchQueue.global().asyncAfter(deadline: .now() + 0.35) {
                    self.waitAndLoadBackend(retries: retries - 1)
                }
            } else {
                DispatchQueue.main.async {
                    self.webView.load(URLRequest(url: self.backendURL))
                }
            }
        }.resume()
    }

    @objc func toggleVisible() {
        if window.isVisible {
            window.orderOut(nil)
        } else {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    @objc func toggleSize() {
        isCompact.toggle()
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let newSize = isCompact ? NSSize(width: 300, height: 340) : NSSize(width: 920, height: 620)
        let origin = NSPoint(x: screenFrame.maxX - newSize.width - 24, y: screenFrame.minY + 28)
        window.setFrame(NSRect(origin: origin, size: newSize), display: true, animate: true)
    }

    @objc func toggleAlwaysOnTop() {
        window.level = (window.level == .floating) ? .normal : .floating
    }

    @objc func quitApp() {
        NSApp.terminate(nil)
    }
}

let app = NSApplication.shared
let delegate = CoDeskAppDelegate()
app.delegate = delegate
app.run()
