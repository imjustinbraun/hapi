import ScreenSaver
import WebKit
import AppKit

// HAL 9000 screensaver for macOS.
//
// One HAL9000View is created per display. It works out which carousel that display
// should play and loads the screensaver web app from the display server:
//   * ultrawide (aspect >= 2.6, e.g. 7680x2160)      -> bay=dual  (two side-by-side bays)
//   * built-in MacBook display                        -> bay=laptop
//   * external displays, sorted left to right         -> bay=left for the leftmost,
//                                                        bay=right for the others
// Options (System Settings > Screen Saver > Options) pick the Mac setup
// (Office / Downstairs) and the display server address.

private let kModuleName = "com.gaiagardens.screensaver.hal9000"
private let kSetupKey = "setup"
private let kServerKey = "serverURL"
private let kDefaultServer = "http://mfd-server.local:8765"
private let kScheme = "hal9000"

private func saverDefaults() -> ScreenSaverDefaults? {
    return ScreenSaverDefaults(forModuleWithName: kModuleName)
}

private func currentSetup() -> String {
    let v = saverDefaults()?.string(forKey: kSetupKey) ?? "office"
    return v == "downstairs" ? "downstairs" : "office"
}

private func currentServer() -> String {
    var v = (saverDefaults()?.string(forKey: kServerKey) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    if v.isEmpty { v = kDefaultServer }
    while v.hasSuffix("/") { v.removeLast() }
    if !v.lowercased().hasPrefix("http://") && !v.lowercased().hasPrefix("https://") { v = "http://" + v }
    return v
}

private func displayID(of screen: NSScreen) -> CGDirectDisplayID? {
    guard let n = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return nil }
    return CGDirectDisplayID(n.uint32Value)
}

/// Serves the bundled web app from a private scheme and proxies every other request
/// (/hal/screensaver/...) to the plain-HTTP display server with URLSession, so the
/// web view never makes a plain-HTTP request itself and everything is same-origin
/// (IndexedDB offline cache works).
final class BundleSchemeHandler: NSObject, WKURLSchemeHandler, URLSessionDataDelegate {
    private let lock = NSLock()
    private var live = Set<ObjectIdentifier>()
    private var tasks: [Int: WKURLSchemeTask] = [:]
    private lazy var session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.timeoutIntervalForRequest = 30
        return URLSession(configuration: c, delegate: self, delegateQueue: nil)
    }()

    private func isLive(_ t: WKURLSchemeTask) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return live.contains(ObjectIdentifier(t as AnyObject))
    }

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        guard let url = task.request.url else { return }
        lock.lock(); live.insert(ObjectIdentifier(task as AnyObject)); lock.unlock()
        let path = url.path
        if path.isEmpty || path == "/" || path == "/screensaver.html" {
            guard let res = Bundle(for: HAL9000View.self).url(forResource: "screensaver.html", withExtension: nil),
                  let data = try? Data(contentsOf: res) else {
                fail(task, 404)
                return
            }
            let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "text/html; charset=utf-8",
                                                      "Cache-Control": "no-store"])!
            if isLive(task) {
                task.didReceive(resp)
                task.didReceive(data)
                task.didFinish()
            }
            return
        }
        guard path.hasPrefix("/hal/screensaver/"),
              var comps = URLComponents(string: currentServer() + path) else {
            fail(task, 404)
            return
        }
        comps.percentEncodedQuery = URLComponents(url: url, resolvingAgainstBaseURL: false)?.percentEncodedQuery
        guard let target = comps.url else { fail(task, 400); return }
        var req = URLRequest(url: target)
        req.httpMethod = "GET"
        if let inm = task.request.value(forHTTPHeaderField: "If-None-Match") {
            req.setValue(inm, forHTTPHeaderField: "If-None-Match")
        }
        let dt = session.dataTask(with: req)
        lock.lock(); tasks[dt.taskIdentifier] = task; lock.unlock()
        dt.resume()
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
        lock.lock()
        live.remove(ObjectIdentifier(task as AnyObject))
        let ids = tasks.filter { $0.value === task }.map { $0.key }
        for i in ids { tasks.removeValue(forKey: i) }
        lock.unlock()
        session.getAllTasks { all in
            for t in all where ids.contains(t.taskIdentifier) { t.cancel() }
        }
    }

    private func fail(_ task: WKURLSchemeTask, _ code: Int) {
        if isLive(task) {
            task.didFailWithError(NSError(domain: "HAL9000", code: code, userInfo: nil))
        }
    }

    private func schemeTask(for t: URLSessionTask) -> WKURLSchemeTask? {
        lock.lock(); defer { lock.unlock() }
        return tasks[t.taskIdentifier]
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        if let st = schemeTask(for: dataTask), isLive(st), let http = response as? HTTPURLResponse,
           let url = st.request.url {
            var headers: [String: String] = [:]
            for (k, v) in http.allHeaderFields {
                if let ks = k as? String, let vs = v as? String { headers[ks] = vs }
            }
            headers.removeValue(forKey: "Content-Encoding")
            headers.removeValue(forKey: "Content-Length")
            if let r = HTTPURLResponse(url: url, statusCode: http.statusCode, httpVersion: "HTTP/1.1", headerFields: headers) {
                st.didReceive(r)
            }
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        if let st = schemeTask(for: dataTask), isLive(st) { st.didReceive(data) }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        lock.lock()
        let st = tasks.removeValue(forKey: task.taskIdentifier)
        lock.unlock()
        guard let st = st, isLive(st) else { return }
        if let e = error { st.didFailWithError(e) } else { st.didFinish() }
    }
}

@objc(HAL9000View)
final class HAL9000View: ScreenSaverView {
    private var webView: WKWebView?
    private var loadedKey: String = ""
    private var configSheet: NSWindow?
    private var setupPopup: NSPopUpButton?
    private var serverField: NSTextField?

    override init?(frame: NSRect, isPreview: Bool) {
        super.init(frame: frame, isPreview: isPreview)
        commonInit()
    }

    required init?(coder: NSCoder) {
        super.init(coder: coder)
        commonInit()
    }

    private func commonInit() {
        animationTimeInterval = 1.0
        wantsLayer = true
        layer?.backgroundColor = NSColor.black.cgColor
    }

    // MARK: display detection

    private func bayName() -> String {
        let size = bounds.size
        if size.height > 0 && size.width / size.height >= 2.6 { return "dual" }
        guard let screen = window?.screen, let did = displayID(of: screen) else { return "auto" }
        if CGDisplayIsBuiltin(did) != 0 { return "laptop" }
        let externals = NSScreen.screens
            .filter { s in
                guard let d = displayID(of: s) else { return false }
                return CGDisplayIsBuiltin(d) == 0 && !(s.frame.height > 0 && s.frame.width / s.frame.height >= 2.6)
            }
            .sorted { $0.frame.origin.x < $1.frame.origin.x }
        if externals.count >= 2, let idx = externals.firstIndex(of: screen) {
            return idx == 0 ? "left" : "right"
        }
        return "left"
    }

    private func appURL() -> URL? {
        var c = URLComponents()
        c.scheme = kScheme
        c.host = "app"
        c.path = "/screensaver.html"
        c.queryItems = [
            URLQueryItem(name: "setup", value: currentSetup()),
            URLQueryItem(name: "bay", value: bayName()),
            URLQueryItem(name: "server", value: currentServer()),
        ]
        return c.url
    }

    private func loadIfNeeded(force: Bool = false) {
        guard let url = appURL() else { return }
        let key = url.absoluteString
        if webView == nil {
            let cfg = WKWebViewConfiguration()
            cfg.setURLSchemeHandler(BundleSchemeHandler(), forURLScheme: kScheme)
            cfg.mediaTypesRequiringUserActionForPlayback = []
            cfg.suppressesIncrementalRendering = false
            let wv = WKWebView(frame: bounds, configuration: cfg)
            wv.autoresizingMask = [.width, .height]
            if #available(macOS 12.0, *) { wv.underPageBackgroundColor = .black }
            addSubview(wv)
            webView = wv
        }
        webView?.frame = bounds
        if force || key != loadedKey {
            loadedKey = key
            webView?.load(URLRequest(url: url))
        }
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil { loadIfNeeded() }
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        webView?.frame = bounds
        if window != nil { loadIfNeeded() }
    }

    override func startAnimation() {
        super.startAnimation()
        loadIfNeeded()
    }

    override func stopAnimation() {
        super.stopAnimation()
        tearDownWebView()
    }

    override func viewWillMove(toWindow newWindow: NSWindow?) {
        if newWindow == nil { tearDownWebView() }
        super.viewWillMove(toWindow: newWindow)
    }

    private func tearDownWebView() {
        guard let wv = webView else { return }
        wv.stopLoading()
        wv.loadHTMLString("<html><body style='background:#000'></body></html>", baseURL: nil)
        wv.removeFromSuperview()
        webView = nil
        loadedKey = ""
    }

    override func draw(_ rect: NSRect) {
        NSColor.black.setFill()
        rect.fill()
    }

    override func animateOneFrame() {
        // All drawing happens inside the web view.
    }

    override var hasConfigureSheet: Bool { return true }

    override var configureSheet: NSWindow? {
        if let s = configSheet { syncControls(); return s }
        let w: CGFloat = 460, h: CGFloat = 210
        let win = NSWindow(contentRect: NSRect(x: 0, y: 0, width: w, height: h),
                           styleMask: [.titled], backing: .buffered, defer: false)
        win.title = "HAL 9000 Screensaver"
        let content = NSView(frame: NSRect(x: 0, y: 0, width: w, height: h))

        let l1 = NSTextField(labelWithString: "This Mac:")
        l1.frame = NSRect(x: 20, y: 160, width: 120, height: 22)
        l1.alignment = .right
        let pop = NSPopUpButton(frame: NSRect(x: 150, y: 156, width: 280, height: 26), pullsDown: false)
        pop.addItems(withTitles: ["Office Mac (ultrawide + laptop)", "Downstairs Mac (2 x 4K + laptop)"])
        setupPopup = pop

        let l2 = NSTextField(labelWithString: "Display server:")
        l2.frame = NSRect(x: 20, y: 120, width: 120, height: 22)
        l2.alignment = .right
        let tf = NSTextField(frame: NSRect(x: 150, y: 118, width: 280, height: 24))
        tf.placeholderString = kDefaultServer
        serverField = tf

        let note = NSTextField(wrappingLabelWithString:
            "Displays are detected automatically: the ultrawide shows two side-by-side bays, the left and right external displays show the Left and Right carousels, and the built-in laptop display shows the Laptop carousel. Carousels are edited in the MFD web configurator.")
        note.frame = NSRect(x: 20, y: 52, width: 420, height: 60)
        note.font = NSFont.systemFont(ofSize: 11)
        note.textColor = .secondaryLabelColor

        let cancel = NSButton(title: "Cancel", target: self, action: #selector(cancelConfig(_:)))
        cancel.frame = NSRect(x: 260, y: 14, width: 90, height: 30)
        cancel.bezelStyle = .rounded
        let ok = NSButton(title: "OK", target: self, action: #selector(saveConfig(_:)))
        ok.frame = NSRect(x: 350, y: 14, width: 90, height: 30)
        ok.bezelStyle = .rounded
        ok.keyEquivalent = "\r"

        for v in [l1, pop, l2, tf, note, cancel, ok] as [NSView] { content.addSubview(v) }
        win.contentView = content
        configSheet = win
        syncControls()
        return win
    }

    private func syncControls() {
        setupPopup?.selectItem(at: currentSetup() == "downstairs" ? 1 : 0)
        serverField?.stringValue = currentServer()
    }

    @objc private func cancelConfig(_ sender: Any?) {
        closeSheet()
    }

    @objc private func saveConfig(_ sender: Any?) {
        if let d = saverDefaults() {
            d.set(setupPopup?.indexOfSelectedItem == 1 ? "downstairs" : "office", forKey: kSetupKey)
            var s = (serverField?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if s.isEmpty { s = kDefaultServer }
            d.set(s, forKey: kServerKey)
            d.synchronize()
        }
        closeSheet()
        loadIfNeeded(force: true)
    }

    private func closeSheet() {
        guard let s = configSheet else { return }
        if let parent = s.sheetParent {
            parent.endSheet(s)
        } else {
            s.orderOut(nil)
        }
    }
}
