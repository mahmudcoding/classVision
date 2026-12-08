// ClassVision.app: starts the ClassVision server and shows the dashboard in its own window.
//
// The app asks macOS for camera access itself ("ClassVision would like to access the camera"),
// then runs the Python server from the project folder as a child process, so the server uses
// the app's camera permission. Closing the window or Cmd+Q stops the server.

import AppKit
import AVFoundation
import UniformTypeIdentifiers
import WebKit

let port = 8000
let dashboardURL = URL(string: "http://127.0.0.1:\(port)/")!
let healthURL = URL(string: "http://127.0.0.1:\(port)/api/health")!
let bridgePort: UInt16 = 8001

func htmlEscape(_ s: String) -> String {
    s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;").replacingOccurrences(of: ">", with: "&gt;")
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var server: Process?
    var ownsServer = false
    var stopping = false
    var lastDownload: URL?
    var bridge: CameraBridge?
    let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/ClassVision/server.log")
    lazy var projectDir: URL = {
        let raw = Bundle.main.object(forInfoDictionaryKey: "ClassVisionProjectDir") as? String ?? "~/Projects/classVision"
        return URL(fileURLWithPath: (raw as NSString).expandingTildeInPath)
    }()

    // MARK: start and stop

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        showStatus("Starting ClassVision", detail: "Loading the face models...")
        AVCaptureDevice.requestAccess(for: .video) { granted in
            DispatchQueue.main.async {
                if !granted { self.askToEnableCamera() }
                let bridge = CameraBridge(port: bridgePort)  // lets the server use the iPhone (Continuity Camera)
                do {
                    try bridge.start()
                    self.bridge = bridge
                } catch {
                    NSLog("ClassVision camera bridge did not start: \(error)")
                }
                self.startServer()
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) { stopServer() }

    func startServer() {
        stopping = false
        checkHealth { up in
            if up {  // already running, e.g. started from Terminal: just show it
                self.ownsServer = false
                self.openDashboard()
            } else {
                self.launchServer()
            }
        }
    }

    func launchServer() {
        let python = projectDir.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            showStatus("ClassVision is not set up", detail: "No Python environment in \(projectDir.path).\nOpen Terminal in that folder and run:  uv sync", isError: true)
            return
        }
        try? FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        let log = try? FileHandle(forWritingTo: logURL)

        let p = Process()
        p.executableURL = python
        p.arguments = ["-u", "-m", "backend"]
        p.currentDirectoryURL = projectDir
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["CLASSVISION_CAMERA_WAIT"] = "0"  // this app already asked for camera access
        env["CLASSVISION_PORT"] = String(port)
        env["CLASSVISION_APP_PID"] = String(ProcessInfo.processInfo.processIdentifier)  // the server stops if the app dies
        if bridge != nil { env["CLASSVISION_CAMERA_BRIDGE"] = "http://127.0.0.1:\(bridgePort)" }
        p.environment = env
        p.standardOutput = log
        p.standardError = log
        p.terminationHandler = { proc in
            DispatchQueue.main.async {
                guard !self.stopping else { return }
                self.server = nil
                self.showStatus("ClassVision stopped", detail: "The server exited (code \(proc.terminationStatus)). End of the log:\n\n" + self.logTail(lines: 25), isError: true)
            }
        }
        do {
            try p.run()
        } catch {
            showStatus("Could not start ClassVision", detail: error.localizedDescription, isError: true)
            return
        }
        server = p
        ownsServer = true
        waitForServer(until: Date().addingTimeInterval(900))  // the very first start downloads the models
    }

    func waitForServer(until deadline: Date) {
        checkHealth { up in
            if up { self.openDashboard(); return }
            guard self.server?.isRunning == true else { return }  // the termination handler shows why
            if Date() > deadline {
                self.showStatus("ClassVision is taking too long to start", detail: self.logTail(lines: 25), isError: true)
                return
            }
            if let line = self.logTail(lines: 1).split(separator: "\n").last { self.updateDetail(String(line)) }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.waitForServer(until: deadline) }
        }
    }

    func checkHealth(_ done: @escaping (Bool) -> Void) {
        var request = URLRequest(url: healthURL)
        request.timeoutInterval = 1
        URLSession.shared.dataTask(with: request) { _, response, _ in
            let ok = (response as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async { done(ok) }
        }.resume()
    }

    func stopServer() {
        stopping = true
        guard ownsServer, let p = server, p.isRunning else { return }
        p.terminate()  // SIGTERM: the server shuts down cleanly; a running lecture continues on the next start
        let deadline = Date().addingTimeInterval(4)
        while p.isRunning && Date() < deadline { usleep(50_000) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        server = nil
    }

    func logTail(lines: Int) -> String {
        guard let text = try? String(contentsOf: logURL, encoding: .utf8) else { return "" }
        let all = text.split(separator: "\n", omittingEmptySubsequences: true).filter { !$0.contains("E5RT") }
        return all.suffix(lines).joined(separator: "\n")
    }

    // MARK: window and pages

    func buildWindow() {
        let config = WKWebViewConfiguration()
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1440, height: 900),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "ClassVision"
        window.contentView = web
        window.minSize = NSSize(width: 980, height: 640)
        window.center()
        window.setFrameAutosaveName("ClassVisionMain")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func openDashboard() {
        web.load(URLRequest(url: dashboardURL))
    }

    func showStatus(_ title: String, detail: String, isError: Bool = false) {
        let body = isError
            ? "<pre>\(htmlEscape(detail))</pre><p>Fix the problem, then choose <b>ClassVision &rsaquo; Restart Server</b> (&#8679;&#8984;R).</p>"
            : "<div class=spin></div><p id=detail>\(htmlEscape(detail))</p>"
        let html = """
        <!doctype html><html><head><meta charset="utf-8"><style>
        body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#15171c;color:#fff;
             font:15px -apple-system,Helvetica,sans-serif}
        .box{max-width:760px;padding:32px;text-align:center}
        h1{font-size:30px;margin:0 0 10px}
        .dot{display:inline-block;width:14px;height:14px;border-radius:50%;margin-right:12px;background:\(isError ? "#d93a3a" : "#22a063")}
        p{color:#c9ccd3} pre{text-align:left;white-space:pre-wrap;background:#0f1115;color:#c9ccd3;padding:14px;border-radius:10px;
             font-size:12px;max-height:55vh;overflow:auto}
        .spin{width:28px;height:28px;border:3px solid #2a2e37;border-top-color:#22a063;border-radius:50%;margin:20px auto;
             animation:s 1s linear infinite} @keyframes s{to{transform:rotate(360deg)}}
        </style></head><body><div class="box"><h1><span class="dot"></span>\(htmlEscape(title))</h1>\(body)</div></body></html>
        """
        web.loadHTMLString(html, baseURL: nil)
    }

    func updateDetail(_ text: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [text]), let json = String(data: data, encoding: .utf8) else { return }
        web.evaluateJavaScript("var d=document.getElementById('detail'); if(d) d.textContent=\(json)[0];", completionHandler: nil)
    }

    func askToEnableCamera() {
        let alert = NSAlert()
        alert.messageText = "ClassVision has no camera access"
        alert.informativeText = "Turn on ClassVision in System Settings › Privacy & Security › Camera, then restart the app. Everything else works meanwhile."
        alert.addButton(withTitle: "Open Settings")
        alert.addButton(withTitle: "Later")
        alert.beginSheetModal(for: window) { response in
            if response == .alertFirstButtonReturn,
               let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera") {
                NSWorkspace.shared.open(url)
            }
        }
    }

    // MARK: menu

    func buildMenu() {
        let main = NSMenu()
        func item(_ title: String, _ action: Selector, _ key: String, _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) -> NSMenuItem {
            let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
            i.keyEquivalentModifierMask = mods
            i.target = target
            return i
        }
        func submenu(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let top = NSMenuItem()
            let menu = NSMenu(title: title)
            items.forEach { menu.addItem($0) }
            top.submenu = menu
            main.addItem(top)
            return menu
        }
        _ = submenu("ClassVision", [
            item("About ClassVision", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""),
            .separator(),
            item("Restart Server", #selector(restartServer), "r", [.command, .shift], target: self),
            item("Open in Browser", #selector(openInBrowser), "b", target: self),
            item("Show Server Log", #selector(showLog), "l", target: self),
            .separator(),
            item("Hide ClassVision", #selector(NSApplication.hide(_:)), "h"),
            item("Quit ClassVision", #selector(NSApplication.terminate(_:)), "q"),
        ])
        _ = submenu("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        _ = submenu("View", [
            item("Reload", #selector(reload), "r", target: self),
            .separator(),
            item("Zoom In", #selector(zoomIn), "+", target: self),
            item("Zoom Out", #selector(zoomOut), "-", target: self),
            item("Actual Size", #selector(zoomReset), "0", target: self),
            .separator(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        let windowMenu = submenu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:)), ""),
        ])
        NSApp.mainMenu = main
        NSApp.windowsMenu = windowMenu
    }

    @objc func restartServer() {
        stopServer()
        showStatus("Restarting ClassVision", detail: "Starting the server again...")
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.startServer() }
    }

    @objc func openInBrowser() { NSWorkspace.shared.open(dashboardURL) }
    @objc func showLog() { NSWorkspace.shared.open(logURL) }
    @objc func reload() {
        if web.url?.host == nil { startServer() } else { web.reload() }  // on a status page: try the server again
    }
    @objc func zoomIn() { web.pageZoom = min(web.pageZoom + 0.1, 2.0) }
    @objc func zoomOut() { web.pageZoom = max(web.pageZoom - 0.1, 0.5) }
    @objc func zoomReset() { web.pageZoom = 1.0 }

    // MARK: web view: links, downloads, dialogs, file picker

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url {
            if action.shouldPerformDownload || url.path.hasSuffix(".csv") { decisionHandler(.download); return }
            if let host = url.host, host != "127.0.0.1", host != "localhost", action.navigationType == .linkActivated {
                NSWorkspace.shared.open(url)  // other sites open in the normal browser
                decisionHandler(.cancel)
                return
            }
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let name = suggestedFilename as NSString
        var dest = folder.appendingPathComponent(suggestedFilename)
        var n = 1
        while FileManager.default.fileExists(atPath: dest.path) {
            n += 1
            dest = folder.appendingPathComponent("\(name.deletingPathExtension) (\(n)).\(name.pathExtension)")
        }
        lastDownload = dest
        completionHandler(dest)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let file = lastDownload { NSWorkspace.shared.activateFileViewerSelecting([file]) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let alert = NSAlert()
        alert.messageText = prompt
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.image]
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
