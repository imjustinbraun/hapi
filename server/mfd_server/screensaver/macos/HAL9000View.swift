import ScreenSaver
import AppKit
import CoreGraphics
import ImageIO
import Foundation

// HAL 9000 screensaver for macOS - native Core Graphics renderer.
//
// Draws with Core Graphics straight into the ScreenSaverView and loads JSON / PNG
// data from the display server with URLSession. No WebKit / WKWebView: inside the
// sandboxed legacyScreenSaver host on recent macOS, WKWebView's out-of-process GPU
// surface is not composited and the screen stays black.
//
// One HAL9000View is created per display. It works out which carousel that display
// should play:
//   * ultrawide (aspect >= 2.6, e.g. 7680x2160)      -> left + right bays side by side
//   * built-in MacBook display                        -> laptop
//   * external displays, sorted left to right         -> left for the leftmost, right for the others
//   * System Settings preview thumbnail               -> left (dual if the preview is ultrawide)
//
// Defaults: the installer writes HAL9000DefaultSetup / HAL9000DefaultServer into the
// bundle's Info.plist. Options (System Settings > Screen Saver > Options) can override
// them through ScreenSaverDefaults (keys setup.v2 / serverURL.v2; the v1 keys written by
// the old installer / an accidental Options "OK" on the fallback values are ignored).
//
// The animation is a port of the web app / Pi client HAL compositor: background,
// reveal rectangles (instant / left-to-right / top-to-bottom), and randomized
// annunciator plate flicker. All page coordinates are 1920x1080 pixels, top-left origin.

private let kModuleName = "com.gaiagardens.screensaver.hal9000"
private let kSetupKey = "setup.v2"
private let kServerKey = "serverURL.v2"
private let kBundleSetupKey = "HAL9000DefaultSetup"
private let kBundleServerKey = "HAL9000DefaultServer"
private let kFallbackServer = "http://mfd-server.local:8765"

private let kLogicalW: CGFloat = 1920
private let kLogicalH: CGFloat = 1080
private let kCutSeconds: Double = 0.22          // brief clear to background between pages
private let kConfigRefresh: Double = 30         // re-read carousels from the configurator
private let kDataRefresh: Double = 30           // re-read the current page's data
private let kRightBayPhase: Double = 4.0        // right bay starts later so bays don't print in lockstep
private let kDividerWidth: CGFloat = 2

// MARK: - Settings

private func saverDefaults() -> ScreenSaverDefaults? {
    return ScreenSaverDefaults(forModuleWithName: kModuleName)
}

private func bundleString(_ key: String) -> String? {
    guard let v = Bundle(for: HAL9000View.self).object(forInfoDictionaryKey: key) as? String else { return nil }
    let t = v.trimmingCharacters(in: .whitespacesAndNewlines)
    return t.isEmpty ? nil : t
}

private func normalizeServer(_ raw: String) -> String {
    var v = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    while v.hasSuffix("/") { v.removeLast() }
    if v.isEmpty { return v }
    let lower = v.lowercased()
    if !lower.hasPrefix("http://") && !lower.hasPrefix("https://") { v = "http://" + v }
    return v
}

private func currentSetup() -> String {
    var v = saverDefaults()?.string(forKey: kSetupKey)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    if v.isEmpty { v = bundleString(kBundleSetupKey) ?? "office" }
    return v.lowercased() == "downstairs" ? "downstairs" : "office"
}

private func currentServer() -> String {
    var v = normalizeServer(saverDefaults()?.string(forKey: kServerKey) ?? "")
    if v.isEmpty { v = normalizeServer(bundleString(kBundleServerKey) ?? "") }
    if v.isEmpty { v = kFallbackServer }
    return v
}

private func displayID(of screen: NSScreen) -> CGDirectDisplayID? {
    guard let n = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return nil }
    return CGDirectDisplayID(n.uint32Value)
}

private func nowSeconds() -> Double {
    return ProcessInfo.processInfo.systemUptime
}

// MARK: - Server JSON (every field optional so schema additions never break decoding)

private struct RevealSpec: Decodable {
    var x: Double?
    var y: Double?
    var w: Double?
    var h: Double?
    var t0: Double?
    var dur: Double?
    var dir: Int?
}

private struct BlinkSpec: Decodable {
    var x: Double?
    var y: Double?
    var w: Double?
    var h: Double?
    var t0: Double?
    var burst: Double?
    var period: Double?
    var idle_burst: Double?
    var dim: Double?
    var seed: Double?
}

private struct VideoSpec: Decodable {
    var x: Double?
    var y: Double?
    var w: Double?
    var h: Double?
    var url: String?
    var snapshot_url: String?
}

private struct StageSpec: Decodable {
    var stage: Int?
    var t0: Double?
    var fade: Double?
    var label: String?
    var url: String?
}

private struct PageMeta: Decodable {
    var page_id: String?
    var palette: String?
    var hash: String?
    var w: Double?
    var h: Double?
    var reveals: [RevealSpec]?
    var stages: [StageSpec]?
    var blinks: [BlinkSpec]?
    var fg_url: String?
    var bg_url: String?
    var video: VideoSpec?
}

private struct RotationEntry: Decodable {
    var id: String?
    var dwell_s: Double?
}

private struct CarouselConfig: Decodable {
    var id: String?
    var name: String?
    var rotation: [RotationEntry]?
}

private struct SetupConfig: Decodable {
    var setup: String?
    var bays: [String: CarouselConfig]?
}

// MARK: - Disk cache (sandbox caches folder)

private final class DiskCache {
    let dir: URL?

    init() {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
        if let b = base {
            let d = b.appendingPathComponent("HAL9000Screensaver", isDirectory: true)
            try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
            dir = d
        } else {
            dir = nil
        }
    }

    private func fileURL(_ key: String) -> URL? {
        guard let d = dir else { return nil }
        let safe = String(key.map { c -> Character in
            if c.isLetter || c.isNumber || c == "-" || c == "." { return c }
            return "_"
        })
        return d.appendingPathComponent(safe)
    }

    func read(_ key: String) -> Data? {
        guard let u = fileURL(key) else { return nil }
        return try? Data(contentsOf: u)
    }

    func write(_ key: String, _ data: Data) {
        guard let u = fileURL(key) else { return }
        try? data.write(to: u, options: .atomic)
    }
}

// MARK: - Loaded page

private final class LoadedPage {
    let clientId: String
    let pageId: String
    let meta: PageMeta
    let fg: CGImage
    let bg: CGImage
    let stageImages: [CGImage]?
    let skipReveal: Bool
    let fromCache: Bool

    init(clientId: String, pageId: String, meta: PageMeta, fg: CGImage, bg: CGImage,
         stageImages: [CGImage]? = nil, skipReveal: Bool = false, fromCache: Bool) {
        self.clientId = clientId
        self.pageId = pageId
        self.meta = meta
        self.fg = fg
        self.bg = bg
        self.stageImages = stageImages
        self.skipReveal = skipReveal
        self.fromCache = fromCache
    }

    var hash: String { return meta.hash ?? "" }
}

private func decodePNG(_ data: Data) -> CGImage? {
    guard data.count > 8,
          let src = CGImageSourceCreateWithData(data as CFData, nil),
          CGImageSourceGetCount(src) > 0 else { return nil }
    let opts: [CFString: Any] = [kCGImageSourceShouldCache: true]
    return CGImageSourceCreateImageAtIndex(src, 0, opts as CFDictionary)
}

// MARK: - One carousel bay

private final class Bay {
    let name: String
    let phase: Double
    var clientId: String = ""
    var rotation: [RotationEntry] = []
    var rotSig: String = ""
    var idx: Int = 0
    var page: LoadedPage?
    var pageStart: Double = 0
    var pageDwell: Double = 30
    var clearUntil: Double = 0
    var loading = false
    var started = false
    var firstAt: Double? = nil
    var lastDataRefresh: Double = 0
    var lastFailAt: Double = -1000
    // Live camera (camera pages only)
    var camKey = ""               // client/page currently polled
    var camImage: CGImage? = nil
    var camImageAt: Double = 0
    var camInFlight = false
    var camLastStart: Double = -1000
    var camFailures = 0
    var camTask: URLSessionDataTask? = nil
    var camToken = 0

    init(name: String, phase: Double) {
        self.name = name
        self.phase = phase
    }
}

// MARK: - Network + cache store (shared by all views in the process)

private final class PageStore {
    static let shared = PageStore()

    private let cache = DiskCache()
    private let session: URLSession
    private let lock = NSLock()
    private var images: [String: CGImage] = [:]
    private var imageOrder: [String] = []
    private var inflight: [String: [(CGImage?, Bool) -> Void]] = [:]
    private(set) var online = true
    private(set) var lastError: String = ""
    private(set) var lastErrorURL: String = ""

    private init() {
        let c = URLSessionConfiguration.ephemeral
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.timeoutIntervalForRequest = 10
        c.timeoutIntervalForResource = 30
        c.urlCache = nil
        session = URLSession(configuration: c)
    }

    /// GET server+path. Completion runs on the main queue with (data, errorText).
    func fetch(_ server: String, _ path: String, completion: @escaping (Data?, String?) -> Void) {
        guard let url = URL(string: server + path) else {
            DispatchQueue.main.async { completion(nil, "bad URL") }
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let task = session.dataTask(with: req) { [weak self] data, resp, err in
            var out: Data? = nil
            var problem: String? = nil
            if let e = err {
                problem = e.localizedDescription
            } else if let http = resp as? HTTPURLResponse, http.statusCode != 200 {
                problem = "HTTP \(http.statusCode)"
            } else if let d = data, !d.isEmpty {
                out = d
            } else {
                problem = "empty response"
            }
            DispatchQueue.main.async {
                if let s = self {
                    if out != nil {
                        s.online = true
                    } else {
                        s.online = false
                        s.lastError = problem ?? "unknown error"
                        s.lastErrorURL = url.absoluteString
                    }
                }
                completion(out, problem)
            }
        }
        task.resume()
    }

    func cachedData(_ key: String) -> Data? { return cache.read(key) }
    func storeData(_ key: String, _ data: Data) { cache.write(key, data) }

    /// Image by cache key: memory, then network (stored to disk), then disk.
    /// Completion on main: (image, cameFromCache).
    func image(server: String, path: String, key: String, completion: @escaping (CGImage?, Bool) -> Void) {
        lock.lock()
        if let img = images[key] {
            lock.unlock()
            completion(img, false)
            return
        }
        if inflight[key] != nil {
            inflight[key]?.append(completion)
            lock.unlock()
            return
        }
        inflight[key] = []
        lock.unlock()

        fetch(server, path) { [weak self] data, _ in
            guard let s = self else { completion(nil, false); return }
            var img: CGImage? = nil
            var fromCache = false
            if let d = data, let decoded = decodePNG(d) {
                img = decoded
                s.storeData(key, d)
            } else if let d = s.cachedData(key), let decoded = decodePNG(d) {
                img = decoded
                fromCache = true
            }
            if let i = img { s.remember(key, i) }
            s.lock.lock()
            let waiters = s.inflight.removeValue(forKey: key) ?? []
            s.lock.unlock()
            completion(img, fromCache)
            for w in waiters { w(img, fromCache) }
        }
    }

    private func remember(_ key: String, _ img: CGImage) {
        lock.lock()
        defer { lock.unlock() }
        if images[key] == nil { imageOrder.append(key) }
        images[key] = img
        while imageOrder.count > 24 {
            let old = imageOrder.removeFirst()
            images.removeValue(forKey: old)
        }
    }

}

// MARK: - Cross-process slot claims (shared caches folder)

private enum CrossProcessSlots {
    struct Claim: Codable {
        var token: String
        var slot: Int
        var pid: Int32
        var ts: Double
    }

    static let staleAfter: Double = 20

    static var fileURL: URL? {
        guard let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first else { return nil }
        let d = base.appendingPathComponent("HAL9000Screensaver", isDirectory: true)
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d.appendingPathComponent("slots.json")
    }

    static func pidAlive(_ pid: Int32) -> Bool {
        if pid == ProcessInfo.processInfo.processIdentifier { return true }
        if kill(pid, 0) == 0 { return true }
        return errno == EPERM
    }

    static func load(_ url: URL) -> [Claim] {
        guard let d = try? Data(contentsOf: url),
              let c = try? JSONDecoder().decode([Claim].self, from: d) else { return [] }
        let now = Date().timeIntervalSince1970
        return c.filter { now - $0.ts < staleAfter && pidAlive($0.pid) }
    }

    /// Returns the slot held by this token, claiming one if needed. Refreshes ts.
    static func claim(token: String, slotCount: Int, preferred: Int, avoid: Set<Int>) -> Int? {
        guard slotCount > 1, let url = fileURL else { return nil }
        let fd = open(url.path + ".lock", O_CREAT | O_RDWR, 0o644)
        if fd >= 0 { flock(fd, LOCK_EX) }
        defer {
            if fd >= 0 { flock(fd, LOCK_UN); close(fd) }
        }
        var claims = load(url)
        let now = Date().timeIntervalSince1970
        var slot: Int
        if let i = claims.firstIndex(where: { $0.token == token }) {
            slot = claims[i].slot
            claims[i].ts = now
            if slot >= slotCount { slot = slotCount - 1; claims[i].slot = slot }
        } else {
            let used = Set(claims.map { $0.slot }).union(avoid)
            if !used.contains(preferred) {
                slot = preferred
            } else if let f = (0..<slotCount).first(where: { !used.contains($0) }) {
                slot = f
            } else {
                slot = preferred
            }
            claims.append(Claim(token: token, slot: slot, pid: ProcessInfo.processInfo.processIdentifier, ts: now))
        }
        if let d = try? JSONEncoder().encode(claims) { try? d.write(to: url, options: .atomic) }
        return slot
    }

    static func release(token: String) {
        guard let url = fileURL else { return }
        var claims = load(url)
        let before = claims.count
        claims.removeAll { $0.token == token }
        if claims.count != before, let d = try? JSONEncoder().encode(claims) {
            try? d.write(to: url, options: .atomic)
        }
    }
}

// MARK: - View

@objc(HAL9000View)
final class HAL9000View: ScreenSaverView {
    private var bays: [Bay] = []
    private var baySig = ""
    private var config: SetupConfig?
    private var configSetup = ""
    private var configServer = ""
    private var lastConfigFetch: Double = -1000
    private var configLoading = false
    private var startedAt: Double = 0
    private var running = false
    private var usedCache = false
    private var generation = 0
    private var prefetchSig = ""
    private var redrawScheduled = false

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
        animationTimeInterval = 1.0 / 30.0
        startedAt = nowSeconds()
    }

    // Non-flipped (bottom-left origin). Page coordinates are converted explicitly
    // in destRect(...), so nothing depends on a flipped context.

    // MARK: unresolved-view registry (fallback when the host hides window geometry)

    fileprivate static var liveViews: [HAL9000View] = []
    private static var nextSeq = 0
    fileprivate var seq = -1
    fileprivate var registeredAt: Double = 0
    fileprivate var unresolvedExternal = false
    private var resolveRetryScheduled = false
    private var windowDiag = ""

    private func registerSelf() {
        if isPreview { return }
        if seq < 0 {
            seq = HAL9000View.nextSeq
            HAL9000View.nextSeq += 1
            registeredAt = nowSeconds()
        }
        if !HAL9000View.liveViews.contains(where: { $0 === self }) {
            HAL9000View.liveViews.append(self)
        }
    }

    private func unregisterSelf() {
        HAL9000View.liveViews.removeAll { $0 === self }
    }

    /// Views in this process that are still unresolved external views.
    fileprivate static func unresolvedPeers() -> [HAL9000View] {
        return liveViews.filter { $0.unresolvedExternal && !$0.isPreview }
    }

    // MARK: display detection

    private struct DisplayInfo {
        let id: CGDirectDisplayID
        let frame: NSRect          // AppKit global coordinates (points)
        let pixels: CGSize
        let builtin: Bool
        var aspect: CGFloat {
            if pixels.height > 0 { return pixels.width / pixels.height }
            return frame.height > 0 ? frame.width / frame.height : 0
        }
        var isUltrawide: Bool { return aspect >= 2.4 }
    }

    private var screenObserver: NSObjectProtocol? = nil
    private var debugInfo = ""

    private func isUltrawideView() -> Bool {
        let s = bounds.size
        return s.height > 0 && s.width / s.height >= 2.4
    }

    /// Active displays from CoreGraphics (works even when AppKit's screen list is
    /// incomplete), with frames converted to AppKit global coordinates.
    private func activeDisplays() -> [DisplayInfo] {
        var count: UInt32 = 0
        guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return [] }
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        guard CGGetActiveDisplayList(count, &ids, &count) == .success else { return [] }
        let mainBounds = CGDisplayBounds(CGMainDisplayID())
        var out: [DisplayInfo] = []
        for id in ids.prefix(Int(count)) {
            if CGDisplayIsInMirrorSet(id) != 0 && CGDisplayMirrorsDisplay(id) != 0 { continue }
            let b = CGDisplayBounds(id)   // top-left origin, y down
            let frame = NSRect(x: b.origin.x,
                               y: mainBounds.height - (b.origin.y + b.height),
                               width: b.width, height: b.height)
            out.append(DisplayInfo(id: id, frame: frame,
                                   pixels: CGSize(width: CGFloat(CGDisplayPixelsWide(id)),
                                                  height: CGFloat(CGDisplayPixelsHigh(id))),
                                   builtin: CGDisplayIsBuiltin(id) != 0))
        }
        return out
    }

    private func appKitDisplays() -> [DisplayInfo] {
        var out: [DisplayInfo] = []
        for s in NSScreen.screens {
            guard let id = displayID(of: s) else { continue }
            out.append(DisplayInfo(id: id, frame: s.frame, pixels: s.frame.size,
                                   builtin: CGDisplayIsBuiltin(id) != 0))
        }
        return out
    }

    private func screenID(_ scr: NSScreen?) -> CGDirectDisplayID? {
        guard let scr = scr else { return nil }
        return displayID(of: scr)
    }

    /// Display whose AppKit frame contains / overlaps most of an AppKit rect.
    private func displayForAppKitRect(_ r: NSRect, _ displays: [DisplayInfo]) -> CGDirectDisplayID? {
        if r.width < 1 || r.height < 1 { return nil }
        let c = NSPoint(x: r.midX, y: r.midY)
        if let d = displays.first(where: { $0.frame.contains(c) }) { return d.id }
        var best: (CGDirectDisplayID, CGFloat)? = nil
        for d in displays {
            let i = d.frame.intersection(r)
            let a = i.isNull ? 0 : i.width * i.height
            if a > 0 && (best == nil || a > best!.1) { best = (d.id, a) }
        }
        return best?.0
    }

    /// Display whose Quartz bounds contain the center of a Quartz rect.
    private func displayForQuartzRect(_ r: CGRect) -> CGDirectDisplayID? {
        if r.width < 1 || r.height < 1 { return nil }
        let c = CGPoint(x: r.midX, y: r.midY)
        var count: UInt32 = 0
        guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return nil }
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        guard CGGetActiveDisplayList(count, &ids, &count) == .success else { return nil }
        for id in ids.prefix(Int(count)) where CGDisplayBounds(id).contains(c) { return id }
        return nil
    }

    /// Match a window frame against Quartz display bounds: exact bounds first, then
    /// the display containing the frame's center.
    private func displayForQuartzWindowFrame(_ wf: NSRect) -> CGDirectDisplayID? {
        var count: UInt32 = 0
        guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return nil }
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        guard CGGetActiveDisplayList(count, &ids, &count) == .success else { return nil }
        let r = CGRect(x: wf.origin.x, y: wf.origin.y, width: wf.width, height: wf.height)
        let active = Array(ids.prefix(Int(count)))
        for id in active {
            let b = CGDisplayBounds(id)
            if abs(b.origin.x - r.origin.x) <= 2 && abs(b.origin.y - r.origin.y) <= 2
                && abs(b.width - r.width) <= 2 && abs(b.height - r.height) <= 2 {
                return id
            }
        }
        // Origin (0,0) in Quartz is the main display's top-left; a display-local frame
        // on another screen would also start at (0,0), so only trust containment when
        // the origin is not (0,0) or the size matches the main display.
        let atOrigin = abs(r.origin.x) < 0.5 && abs(r.origin.y) < 0.5
        let mainB = CGDisplayBounds(CGMainDisplayID())
        if atOrigin && !(abs(mainB.width - r.width) <= 2 && abs(mainB.height - r.height) <= 2) { return nil }
        let c = CGPoint(x: r.midX, y: r.midY)
        for id in active where CGDisplayBounds(id).contains(c) { return id }
        return nil
    }

    private func windowServerBounds(_ win: NSWindow) -> CGRect? {
        let n = win.windowNumber
        if n <= 0 { return nil }
        guard let list = CGWindowListCopyWindowInfo(.optionIncludingWindow, CGWindowID(n)) as? [[String: Any]],
              let info = list.first,
              let bdict = info[kCGWindowBounds as String] as? NSDictionary,
              let r = CGRect(dictionaryRepresentation: bdict as CFDictionary) else { return nil }
        return r
    }

    /// Which display is this view on? Returns nil when that cannot be determined.
    /// Order: window.screen, window.frame / view rect in AppKit coords vs NSScreen
    /// frames (AppKit coords), window server bounds in Quartz coords vs CGDisplayBounds.
    private func currentDisplay() -> (CGDirectDisplayID?, String) {
        var win = window
        if win == nil {
            var v: NSView? = superview
            while let cur = v {
                if let w = cur.window { win = w; break }
                v = cur.superview
            }
        }
        guard let w = win else {
            windowDiag = "win=nil&pid=\(ProcessInfo.processInfo.processIdentifier)"
            return (nil, "nowindow")
        }
        let wf = w.frame
        let wsID = screenID(w.screen)
        windowDiag = "win=1&wf=\(Int(wf.origin.x)),\(Int(wf.origin.y)):\(Int(wf.width))x\(Int(wf.height))"
            + "&ws=\(wsID.map { String($0) } ?? "nil")&wn=\(w.windowNumber)"
            + "&pid=\(ProcessInfo.processInfo.processIdentifier)"

        if let id = wsID { return (id, "ws") }

        // Empty frame: window not placed yet; don't guess.
        if wf.width < 1 || wf.height < 1 { return (nil, "emptyframe") }

        // macOS 27 legacyScreenSaver reports window.frame for external displays in
        // Quartz coordinates (top-left origin, y down), e.g. (-831, -1890, 3360, 1890)
        // which equals CGDisplayBounds of that display. Match against CGDisplayBounds.
        if let id = displayForQuartzWindowFrame(wf) { return (id, "qwf") }

        // AppKit frames of NSScreen, never mixed with Quartz coordinates.
        var appkit: [DisplayInfo] = []
        for sc in NSScreen.screens {
            guard let id = displayID(of: sc) else { continue }
            appkit.append(DisplayInfo(id: id, frame: sc.frame, pixels: sc.frame.size,
                                      builtin: CGDisplayIsBuiltin(id) != 0))
        }
        let onScreen = convert(bounds, to: nil)
        let globalView = NSRect(x: wf.origin.x + onScreen.origin.x, y: wf.origin.y + onScreen.origin.y,
                                width: onScreen.width, height: onScreen.height)
        // A window whose frame is display-local (origin 0,0 on every screen) cannot be
        // located this way; only trust frames that are not at the global origin, or that
        // sit on the main display which is the only one at (0,0).
        let localOrigin = abs(wf.origin.x) < 0.5 && abs(wf.origin.y) < 0.5
        let mainScreen = NSScreen.screens.first
        let sizeIsMain = mainScreen.map { abs($0.frame.width - wf.width) <= 2 && abs($0.frame.height - wf.height) <= 2 } ?? false
        if !localOrigin || sizeIsMain {
            if let id = displayForAppKitRect(globalView, appkit) { return (id, "vf") }
            if let id = displayForAppKitRect(wf, appkit) { return (id, "wf") }
        }

        if let qb = windowServerBounds(w) {
            windowDiag += "&qb=\(Int(qb.origin.x)),\(Int(qb.origin.y)):\(Int(qb.width))x\(Int(qb.height))"
            let qLocal = abs(qb.origin.x) < 0.5 && abs(qb.origin.y) < 0.5
            if !qLocal, let id = displayForQuartzRect(qb) { return (id, "cg") }
        }
        return (nil, "unlocated")
    }

    private func bayNames() -> [String] {
        if isUltrawideView() {
            debugInfo = "view=ultrawide"
            return ["left", "right"]
        }
        if isPreview {
            debugInfo = "preview=1"
            return ["left"]
        }
        var displays = activeDisplays()
        if displays.isEmpty { displays = appKitDisplays() }
        registerSelf()
        let (did, how) = currentDisplay()
        unresolvedExternal = false
        if window == nil {
            unregisterSelf()
            CrossProcessSlots.release(token: myToken())
        }
        let list = displays.map { d in
            String(format: "%u@%d,%d:%dx%d%@", d.id, Int(d.frame.origin.x), Int(d.frame.origin.y),
                   Int(d.pixels.width), Int(d.pixels.height), d.builtin ? "b" : "")
        }.joined(separator: ";")

        guard let id = did else {
            // Screen not known yet (window not attached). Guess from the view aspect for
            // now and re-resolve in viewDidMoveToWindow / startAnimation / screen changes.
            let s = bounds.size
            let guess = (s.height > 0 && s.width / s.height < 1.68) ? "laptop" : "left"
            var chosen = guess
            var howAssigned = "guess"
            if guess != "laptop" && how != "emptyframe" {
                unresolvedExternal = true
                chosen = assignUnresolvedExternal(displays)
                howAssigned = "slot"
                scheduleResolveRetry()
            }
            debugInfo = "screen=unknown&guess=\(chosen)&how=\(howAssigned)&\(windowDiag)&peers=\(HAL9000View.unresolvedPeers().count)&disp=\(list)"
            return [chosen]
        }
        CrossProcessSlots.release(token: myToken())
        let me = displays.first(where: { $0.id == id })
        debugInfo = "how=\(how)&\(windowDiag)&screen=\(id)&x=\(Int(me?.frame.origin.x ?? 0))&y=\(Int(me?.frame.origin.y ?? 0))"
            + "&builtin=\((me?.builtin ?? false) ? 1 : 0)&disp=\(list)"
        if let m = me, m.builtin { return ["laptop"] }
        if me == nil && CGDisplayIsBuiltin(id) != 0 { return ["laptop"] }

        var externals = displays.filter { !$0.builtin && !$0.isUltrawide }
        externals.sort { a, b in
            if a.frame.origin.x != b.frame.origin.x { return a.frame.origin.x < b.frame.origin.x }
            if a.frame.origin.y != b.frame.origin.y { return a.frame.origin.y < b.frame.origin.y }
            return a.id < b.id
        }
        // Match by display ID, never by NSScreen object identity.
        if externals.count >= 2, let idx = externals.firstIndex(where: { $0.id == id }) {
            return idx == 0 ? ["left"] : ["right"]
        }
        return ["left"]
    }

    /// Assigns external bays to views whose display is unknown. Peers in this process
    /// are ordered by registration; claims are also written to a shared file in the
    /// caches folder so separate screensaver processes get different bays too.
    private func assignUnresolvedExternal(_ displays: [DisplayInfo]) -> String {
        var externals = displays.filter { !$0.builtin && !$0.isUltrawide }
        externals.sort { a, b in
            if a.frame.origin.x != b.frame.origin.x { return a.frame.origin.x < b.frame.origin.x }
            if a.frame.origin.y != b.frame.origin.y { return a.frame.origin.y < b.frame.origin.y }
            return a.id < b.id
        }
        let slotCount = max(externals.count, 1)
        func bayForSlot(_ i: Int) -> String {
            if slotCount <= 1 { return "left" }
            return i <= 0 ? "left" : "right"
        }

        var takenSlots = Set<Int>()
        for v in HAL9000View.liveViews where v !== self && !v.isPreview && !v.unresolvedExternal {
            if v.baySig == "left" { takenSlots.insert(0) }
            if v.baySig == "right" { takenSlots.insert(slotCount - 1) }
        }

        var peers = HAL9000View.unresolvedPeers().filter { $0 !== self }
        peers.append(self)
        peers.sort { a, b in
            if a.registeredAt != b.registeredAt { return a.registeredAt < b.registeredAt }
            return a.seq < b.seq
        }
        let myIndex = peers.firstIndex(where: { $0 === self }) ?? 0
        var free: [Int] = (0..<slotCount).filter { !takenSlots.contains($0) }
        if free.isEmpty { free = Array(0..<slotCount) }
        let slot = free[min(myIndex, free.count - 1)]

        if let claimed = CrossProcessSlots.claim(token: myToken(), slotCount: slotCount,
                                                 preferred: slot, avoid: takenSlots) {
            return bayForSlot(claimed)
        }
        return bayForSlot(slot)
    }

    private func myToken() -> String {
        return "\(ProcessInfo.processInfo.processIdentifier)-\(seq)"
    }

    /// window?.screen can become available shortly after the view is created; re-check
    /// during the first seconds.
    private func scheduleResolveRetry() {
        if resolveRetryScheduled { return }
        resolveRetryScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            guard let self = self else { return }
            self.resolveRetryScheduled = false
            self.layoutBays()
            if self.unresolvedExternal && nowSeconds() - self.registeredAt < 10 {
                self.scheduleResolveRetry()
            }
        }
    }

    private func layoutBays() {
        let names = bayNames()
        let sig = names.joined(separator: ",")
        if sig == baySig && !bays.isEmpty { return }
        let changed = !bays.isEmpty
        baySig = sig
        if changed {
            // Drop anything loaded for the old carousel.
            generation += 1
        }
        bays = names.map { Bay(name: $0, phase: (names.count == 2 && $0 == "right") ? kRightBayPhase : 0) }
        applyConfig()
        needsDisplay = true
    }

    private func observeScreenChanges() {
        guard screenObserver == nil, let win = window else { return }
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didChangeScreenNotification, object: win, queue: .main) { [weak self] _ in
            guard let self = self else { return }
            self.layoutBays()
        }
    }

    private func bayRects() -> [NSRect] {
        if bays.count == 2 {
            let half = ((bounds.width - kDividerWidth) / 2).rounded(.down)
            return [NSRect(x: bounds.minX, y: bounds.minY, width: half, height: bounds.height),
                    NSRect(x: bounds.minX + half + kDividerWidth, y: bounds.minY,
                           width: bounds.width - half - kDividerWidth, height: bounds.height)]
        }
        return [bounds]
    }

    // MARK: lifecycle

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil {
            observeScreenChanges()
            layoutBays()
            refreshConfigIfNeeded(force: false)
        }
    }

    override func layout() {
        super.layout()
        observeScreenChanges()
        layoutBays()
    }

    override func startAnimation() {
        super.startAnimation()
        running = true
        startedAt = nowSeconds()
        observeScreenChanges()
        layoutBays()
        refreshConfigIfNeeded(force: true)
        needsDisplay = true
    }

    override func stopAnimation() {
        running = false
        stopAllCameras()
        generation += 1
        unregisterSelf()
        CrossProcessSlots.release(token: myToken())
        super.stopAnimation()
    }

    deinit {
        for b in bays { b.camTask?.cancel() }
        HAL9000View.liveViews.removeAll { $0 === self }
    }

    override func viewWillMove(toWindow newWindow: NSWindow?) {
        if newWindow == nil {
            running = false
            generation += 1
            stopAllCameras()
            // A closed window must not keep an unresolved-slot claim.
            unregisterSelf()
            unresolvedExternal = false
            CrossProcessSlots.release(token: myToken())
        }
        super.viewWillMove(toWindow: newWindow)
    }

    override func animateOneFrame() {
        let now = nowSeconds()
        layoutBays()
        refreshConfigIfNeeded(force: false)
        for b in bays { step(b, now: now) }
        needsDisplay = true
    }

    // MARK: configuration

    private func refreshConfigIfNeeded(force: Bool) {
        let setup = currentSetup()
        let server = currentServer()
        let now = nowSeconds()
        if setup != configSetup || server != configServer {
            configSetup = setup
            configServer = server
            config = nil
            loadCachedConfig()
            lastConfigFetch = -1000
        }
        if configLoading { return }
        if !force && now - lastConfigFetch < kConfigRefresh { return }
        lastConfigFetch = now
        configLoading = true
        layoutBays()
        let gen = generation
        var q = "?v=1.2&bay=" + baySig + "&preview=" + (isPreview ? "1" : "0")
            + "&w=" + String(Int(bounds.width)) + "&h=" + String(Int(bounds.height))
        if !debugInfo.isEmpty { q += "&" + debugInfo }
        let allowed = CharacterSet.urlQueryAllowed.subtracting(CharacterSet(charactersIn: ";@,"))
        q = q.addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
        PageStore.shared.fetch(server, "/hal/screensaver/config/" + setup + q) { [weak self] data, _ in
            guard let self = self else { return }
            self.configLoading = false
            guard gen == self.generation else { return }
            if let d = data, let c = try? JSONDecoder().decode(SetupConfig.self, from: d), c.bays != nil {
                self.config = c
                PageStore.shared.storeData("config-" + setup + ".json", d)
                self.applyConfig()
                self.prefetchAll()
            } else if self.config == nil {
                self.loadCachedConfig()
            }
        }
    }

    private func loadCachedConfig() {
        guard config == nil,
              let d = PageStore.shared.cachedData("config-" + currentSetup() + ".json"),
              let c = try? JSONDecoder().decode(SetupConfig.self, from: d) else { return }
        config = c
        usedCache = true
        applyConfig()
    }

    private func applyConfig() {
        guard let c = config, let all = c.bays else { return }
        for b in bays {
            guard let cc = all[b.name] ?? all["left"], let cid = cc.id else { continue }
            let rot = (cc.rotation ?? []).filter { ($0.id ?? "").isEmpty == false }
            let sig = cid + "|" + rot.map { ($0.id ?? "") + ":" + String($0.dwell_s ?? 0) }.joined(separator: ",")
            if sig == b.rotSig { continue }
            let first = b.rotSig.isEmpty
            b.rotSig = sig
            b.clientId = cid
            b.rotation = rot
            if b.idx >= rot.count { b.idx = 0 }
            if !first {
                let t = nowSeconds()
                b.clearUntil = t + kCutSeconds
                b.pageStart = b.clearUntil
            }
        }
    }

    /// Warm the disk cache with every page of this setup so the Mac keeps playing offline.
    private func prefetchAll() {
        guard let c = config, let all = c.bays, PageStore.shared.online else { return }
        var want: [(String, String)] = []
        for cc in all.values {
            guard let cid = cc.id else { continue }
            for r in cc.rotation ?? [] {
                if let p = r.id, !p.isEmpty { want.append((cid, p)) }
            }
        }
        let sig = want.map { $0.0 + "/" + $0.1 }.joined(separator: ",")
        if sig == prefetchSig { return }
        prefetchSig = sig
        for (cid, pid) in want {
            loadPage(cid, pid, fresh: false) { _ in }
        }
    }

    // MARK: pages

    private func metaPath(_ cid: String, _ pid: String) -> String {
        let c = cid.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? cid
        let p = pid.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? pid
        return "/hal/screensaver/page/" + c + "/" + p + ".json"
    }

    /// Loads metadata + foreground + background. fresh = true bypasses nothing on the
    /// server but always asks the network for current metadata.
    private func loadPage(_ cid: String, _ pid: String, fresh: Bool, completion: @escaping (LoadedPage?) -> Void) {
        let server = currentServer()
        let store = PageStore.shared
        let metaKey = "meta-" + cid + "-" + pid + ".json"
        store.fetch(server, metaPath(cid, pid)) { data, _ in
            var metaData = data
            var metaCached = false
            if let d = data, (try? JSONDecoder().decode(PageMeta.self, from: d)) != nil {
                store.storeData(metaKey, d)
            } else {
                metaData = store.cachedData(metaKey)
                metaCached = true
            }
            guard let md = metaData, let meta = try? JSONDecoder().decode(PageMeta.self, from: md) else {
                completion(nil)
                return
            }
            let hash = meta.hash ?? "nohash"
            let palette = meta.palette ?? "teal"
            let fgPath = meta.fg_url ?? ("/hal/screensaver/fg/" + cid + "/" + pid + ".png")
            let bgPath = meta.bg_url ?? ("/hal/screensaver/bg/" + palette + ".png")
            store.image(server: server, path: fgPath, key: "fg-" + cid + "-" + pid + "-" + hash + ".png") { fg, fgCached in
                guard let fgImg = fg else { completion(nil); return }
                store.image(server: server, path: bgPath, key: "bg-" + palette + ".png") { bg, bgCached in
                    guard let bgImg = bg else { completion(nil); return }
                    let baseCached = metaCached || fgCached || bgCached
                    guard let stages = meta.stages, stages.count >= 2 else {
                        completion(LoadedPage(clientId: cid, pageId: pid, meta: meta, fg: fgImg, bg: bgImg,
                                              stageImages: nil, fromCache: baseCached))
                        return
                    }
                    let group = DispatchGroup()
                    let lock = NSLock()
                    var results = [CGImage?](repeating: nil, count: stages.count)
                    var anyCached = baseCached
                    for (idx, st) in stages.enumerated() {
                        let stNum = st.stage ?? (idx + 1)
                        if stNum == 4 {
                            results[idx] = fgImg
                            continue
                        }
                        guard let stPath = st.url, !stPath.isEmpty else { continue }
                        group.enter()
                        store.image(server: server, path: stPath,
                                    key: "fg-" + cid + "-" + pid + "-" + hash + "-s" + String(stNum) + ".png") { img, sc in
                            lock.lock()
                            results[idx] = img
                            if sc { anyCached = true }
                            lock.unlock()
                            group.leave()
                        }
                    }
                    group.notify(queue: .main) {
                        let full = results.compactMap { $0 }
                        let okStages = full.count == stages.count ? full : nil
                        completion(LoadedPage(clientId: cid, pageId: pid, meta: meta, fg: fgImg, bg: bgImg,
                                              stageImages: okStages, fromCache: anyCached))
                    }
                }
            }
        }
    }

    private func advance(_ b: Bay, now: Double) {
        if b.loading || b.rotation.isEmpty || b.clientId.isEmpty { return }
        b.loading = true
        tryAdvance(b, startIdx: b.idx, k: 0, clientId: b.clientId, generation: generation)
    }

    /// Tries carousel entries in order starting at startIdx until one loads.
    private func tryAdvance(_ b: Bay, startIdx: Int, k: Int, clientId cid: String, generation gen: Int) {
        let n = b.rotation.count
        if k >= n || n == 0 {
            b.loading = false
            b.lastFailAt = nowSeconds()
            return
        }
        let i = (startIdx + k) % n
        let entry = b.rotation[i]
        guard let pid = entry.id, !pid.isEmpty else {
            tryAdvance(b, startIdx: startIdx, k: k + 1, clientId: cid, generation: gen)
            return
        }
        loadPage(cid, pid, fresh: true) { [weak self] page in
            guard let self = self, gen == self.generation else { b.loading = false; return }
            guard let p = page else {
                self.tryAdvance(b, startIdx: startIdx, k: k + 1, clientId: cid, generation: gen)
                return
            }
            let hadPage = b.page != nil
            let t = nowSeconds()
            b.page = p
            b.idx = (i + 1) % n
            b.clearUntil = hadPage ? t + kCutSeconds : t
            b.pageStart = b.clearUntil
            b.pageDwell = max(5, entry.dwell_s ?? 25)
            b.lastDataRefresh = t
            b.started = true
            b.loading = false
            if p.fromCache { self.usedCache = true }
            self.needsDisplay = true
        }
    }

    // MARK: live camera frames

    private static let camSession: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.timeoutIntervalForRequest = 6
        c.timeoutIntervalForResource = 8
        c.urlCache = nil
        return URLSession(configuration: c)
    }()

    private func cameraSnapshotPath(_ page: LoadedPage) -> String? {
        guard let v = page.meta.video else { return nil }
        if let s = v.snapshot_url, !s.isEmpty { return s }
        let pid = page.pageId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? page.pageId
        return "/hal/screensaver/cam/" + pid + ".jpg"
    }

    private func stopCamera(_ b: Bay) {
        b.camToken += 1
        b.camTask?.cancel()
        b.camTask = nil
        b.camInFlight = false
        b.camKey = ""
        b.camImage = nil
        b.camFailures = 0
    }

    private func stopAllCameras() {
        for b in bays { stopCamera(b) }
    }

    /// Polls the server's latest JPEG frame about 3 times a second while a camera
    /// page is showing in this bay. At most one request is in flight per bay.
    private func updateCamera(_ b: Bay, now: Double) {
        guard let page = b.page, let path = cameraSnapshotPath(page) else {
            if !b.camKey.isEmpty || b.camImage != nil { stopCamera(b) }
            return
        }
        let key = page.clientId + "/" + page.pageId
        if key != b.camKey {
            stopCamera(b)
            b.camKey = key
        }
        if b.camInFlight { return }
        let interval = b.camFailures > 3 ? 1.5 : 0.33
        if now - b.camLastStart < interval { return }
        guard let url = URL(string: currentServer() + path) else { return }
        b.camInFlight = true
        b.camLastStart = now
        let token = b.camToken
        var req = URLRequest(url: url)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let task = HAL9000View.camSession.dataTask(with: req) { [weak self, weak b] data, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            let img: CGImage? = (ok && data != nil) ? decodePNG(data!) : nil
            DispatchQueue.main.async {
                guard let self = self, let b = b, b.camToken == token else { return }
                b.camInFlight = false
                b.camTask = nil
                if let i = img {
                    b.camImage = i
                    b.camImageAt = nowSeconds()
                    b.camFailures = 0
                } else {
                    b.camFailures += 1
                }
                self.needsDisplay = true
            }
        }
        b.camTask = task
        task.resume()
    }

    private func refreshData(_ b: Bay, now: Double) {
        guard let cur = b.page, now - b.lastDataRefresh >= kDataRefresh else { return }
        b.lastDataRefresh = now
        let gen = generation
        loadPage(cur.clientId, cur.pageId, fresh: true) { [weak self] p in
            guard let self = self, gen == self.generation, let np = p, b.page === cur else { return }
            if np.fromCache { self.usedCache = true } else { self.usedCache = false }
            if np.hash != cur.hash {
                // In-place live data update on the same page: skip stage replay so it never flickers.
                b.page = LoadedPage(clientId: np.clientId, pageId: np.pageId, meta: np.meta,
                                    fg: np.fg, bg: np.bg, stageImages: nil, skipReveal: true, fromCache: np.fromCache)
            }
        }
    }

    private func step(_ b: Bay, now: Double) {
        updateCamera(b, now: now)
        if !b.started && !b.loading && !b.rotation.isEmpty {
            if b.firstAt == nil { b.firstAt = now + b.phase }
            if let f = b.firstAt, now >= f, now - b.lastFailAt > 3 { advance(b, now: now) }
        }
        guard b.page != nil else { return }
        if b.started && !b.loading && now >= b.pageStart + b.pageDwell {
            advance(b, now: now)
        }
        if now >= b.clearUntil { refreshData(b, now: now) }
    }

    // MARK: drawing

    override func draw(_ rect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.setFillColor(NSColor.black.cgColor)
        ctx.fill(bounds)
        layoutBays()
        let rects = bayRects()
        let now = nowSeconds()
        if !running {
            // Some hosts (e.g. the System Settings preview) may draw without ticking
            // animateOneFrame; keep loading and advancing pages from draw in that case.
            refreshConfigIfNeeded(force: false)
            for b in bays { step(b, now: now) }
            if !redrawScheduled {
                redrawScheduled = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.0 / 30.0) { [weak self] in
                    guard let self = self, !self.running else { return }
                    self.redrawScheduled = false
                    self.needsDisplay = true
                }
            }
        }
        var anyPage = false
        for (i, b) in bays.enumerated() where i < rects.count {
            if drawBay(ctx, b, rects[i], now: now) { anyPage = true }
        }
        if bays.count == 2 && rects.count == 2 {
            let x = rects[0].maxX
            ctx.setFillColor(NSColor(white: 0.02, alpha: 1).cgColor)
            ctx.fill(NSRect(x: x, y: bounds.minY, width: kDividerWidth, height: bounds.height))
            ctx.setFillColor(NSColor(white: 0.10, alpha: 1).cgColor)
            ctx.fill(NSRect(x: x, y: bounds.minY, width: 1, height: bounds.height))
        }
        if !anyPage {
            drawStatus(now: now)
        } else if usedCache || !PageStore.shared.online {
            drawBadge("CACHED")
        }
    }

    /// Maps a 1920x1080 top-left-origin page rect into this non-flipped view.
    private func destRect(_ fit: NSRect, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat,
                          logicalW: CGFloat, logicalH: CGFloat) -> NSRect {
        let sx = fit.width / logicalW
        let sy = fit.height / logicalH
        return NSRect(x: fit.minX + x * sx,
                      y: fit.minY + (logicalH - y - h) * sy,
                      width: w * sx,
                      height: h * sy)
    }

    /// Crops an image in top-left pixel coordinates (CGImage cropping uses top-left origin).
    private func crop(_ img: CGImage, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat,
                      logicalW: CGFloat, logicalH: CGFloat) -> CGImage? {
        let px = CGFloat(img.width) / logicalW
        let py = CGFloat(img.height) / logicalH
        var r = CGRect(x: (x * px).rounded(), y: (y * py).rounded(),
                       width: (w * px).rounded(), height: (h * py).rounded())
        r = r.intersection(CGRect(x: 0, y: 0, width: img.width, height: img.height))
        if r.isNull || r.width < 1 || r.height < 1 { return nil }
        return img.cropping(to: r)
    }

    private func drawPart(_ ctx: CGContext, _ img: CGImage, fit: NSRect,
                          _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat,
                          logicalW: CGFloat, logicalH: CGFloat, alpha: CGFloat = 1) {
        guard w > 0, h > 0, let part = crop(img, x, y, w, h, logicalW: logicalW, logicalH: logicalH) else { return }
        let d = destRect(fit, x, y, w, h, logicalW: logicalW, logicalH: logicalH)
        if alpha < 1 {
            ctx.saveGState()
            ctx.setAlpha(alpha)
            ctx.draw(part, in: d)
            ctx.restoreGState()
        } else {
            ctx.draw(part, in: d)
        }
    }

    private func fitRect(_ area: NSRect) -> NSRect {
        let s = min(area.width / kLogicalW, area.height / kLogicalH)
        let w = (kLogicalW * s).rounded()
        let h = (kLogicalH * s).rounded()
        return NSRect(x: (area.minX + (area.width - w) / 2).rounded(),
                      y: (area.minY + (area.height - h) / 2).rounded(),
                      width: w, height: h)
    }

    /// Returns true if a page was drawn.
    private func drawBay(_ ctx: CGContext, _ b: Bay, _ area: NSRect, now: Double) -> Bool {
        guard let page = b.page else { return false }
        let fit = fitRect(area)
        let lw = CGFloat(page.fg.width)
        let lh = CGFloat(page.fg.height)
        ctx.saveGState()
        ctx.clip(to: area)
        ctx.interpolationQuality = .high
        ctx.draw(page.bg, in: fit)
        if now < b.clearUntil {
            ctx.restoreGState()
            return true
        }
        let el = (now - b.pageStart) * 1000.0   // milliseconds since the page started printing

        if page.skipReveal {
            ctx.draw(page.fg, in: fit)
            ctx.restoreGState()
            return true
        }

        if let stageImgs = page.stageImages, let stages = page.meta.stages,
           stageImgs.count == stages.count, !stages.isEmpty {
            var idx = 0
            for (i, st) in stages.enumerated() {
                if el >= (st.t0 ?? 0) { idx = i }
            }
            let cur = stages[idx]
            let fade = max(0, cur.fade ?? 0)
            let dt = el - (cur.t0 ?? 0)
            if idx > 0 && fade > 0 && dt < fade {
                let p = max(0, min(1, dt / fade))
                let ease = p * p * (3.0 - 2.0 * p)
                ctx.draw(stageImgs[idx - 1], in: fit)
                ctx.saveGState()
                ctx.setAlpha(CGFloat(ease))
                ctx.draw(stageImgs[idx], in: fit)
                ctx.restoreGState()
            } else {
                ctx.draw(stageImgs[idx], in: fit)
            }
            ctx.restoreGState()
            return true
        }

        if let reveals = page.meta.reveals, !reveals.isEmpty {
            for r in reveals {
                let t0 = r.t0 ?? 0
                if el < t0 { continue }
                let x = CGFloat(r.x ?? 0), y = CGFloat(r.y ?? 0)
                var rw = CGFloat(r.w ?? 0), rh = CGFloat(r.h ?? 0)
                let dur = r.dur ?? 0
                if dur > 0 && el < t0 + dur {
                    let p = CGFloat((el - t0) / dur)
                    if (r.dir ?? 0) == 1 { rw = (rw * p).rounded(.down) }
                    else if (r.dir ?? 0) == 2 { rh = (rh * p).rounded(.down) }
                }
                drawPart(ctx, page.fg, fit: fit, x, y, rw, rh, logicalW: lw, logicalH: lh)
            }
        } else {
            // No reveal metadata: print in horizontal bands, ~0.2 s each.
            let bands = 24
            let bandH = (lh / CGFloat(bands)).rounded(.up)
            let shown = min(bands, Int(el / 200.0) + 1)
            drawPart(ctx, page.fg, fit: fit, 0, 0, lw, CGFloat(shown) * bandH, logicalW: lw, logicalH: lh)
        }

        if let v = page.meta.video, el >= 350 {
            drawCamera(ctx, b, v, fit: fit, logicalW: lw, logicalH: lh, now: now)
        }

        for bl in page.meta.blinks ?? [] {
            let t0 = bl.t0 ?? 0
            if el < t0 { continue }
            let burst = bl.burst ?? 0
            let period = bl.period ?? 0
            let idle = bl.idle_burst ?? 0
            var inFlicker = false
            if el < t0 + burst {
                inFlicker = true
            } else if period > 0 && idle > 0 {
                let ph = (el - t0 - burst).truncatingRemainder(dividingBy: period)
                if ph < idle { inFlicker = true }
            }
            if !inFlicker { continue }
            let seed = UInt32(truncatingIfNeeded: Int64(bl.seed ?? 0))
            if flickerLit(seed: seed, el: el) { continue }
            let x = CGFloat(bl.x ?? 0), y = CGFloat(bl.y ?? 0)
            let w = CGFloat(bl.w ?? 0), h = CGFloat(bl.h ?? 0)
            let pct = CGFloat(max(0, min(100, bl.dim ?? 25)) / 100.0)
            drawPart(ctx, page.bg, fit: fit, x, y, w, h, logicalW: lw, logicalH: lh)
            drawPart(ctx, page.fg, fit: fit, x, y, w, h, logicalW: lw, logicalH: lh, alpha: pct)
        }
        ctx.restoreGState()
        return true
    }

    /// Draws the latest camera frame aspect-filled inside the HAL optical frame
    /// (video rect inset by 2 logical pixels), or a HAL-styled status if none yet.
    private func drawCamera(_ ctx: CGContext, _ b: Bay, _ v: VideoSpec, fit: NSRect,
                            logicalW: CGFloat, logicalH: CGFloat, now: Double) {
        let vx = CGFloat(v.x ?? 80) + 2
        let vy = CGFloat(v.y ?? 280) + 2
        let vw = CGFloat(v.w ?? 1240) - 4
        let vh = CGFloat(v.h ?? 680) - 4
        if vw <= 0 || vh <= 0 { return }
        let box = destRect(fit, vx, vy, vw, vh, logicalW: logicalW, logicalH: logicalH)
        ctx.saveGState()
        ctx.clip(to: box)
        let stale = b.camImage != nil && now - b.camImageAt > 6
        if let img = b.camImage, !stale {
            let iw = CGFloat(img.width), ih = CGFloat(img.height)
            let scale = max(box.width / iw, box.height / ih)
            let dw = iw * scale, dh = ih * scale
            let r = NSRect(x: box.midX - dw / 2, y: box.midY - dh / 2, width: dw, height: dh)
            ctx.interpolationQuality = .high
            ctx.draw(img, in: r)
        } else {
            ctx.setFillColor(NSColor(calibratedRed: 0.03, green: 0.09, blue: 0.13, alpha: 1).cgColor)
            ctx.fill(box)
            let unavailable = b.camFailures >= 3 || stale
            let text = unavailable ? "SIGNAL UNAVAILABLE" : "ACQUIRING FEED..."
            let size = max(10, box.height * 0.045)
            let color = unavailable
                ? NSColor(calibratedRed: 0.75, green: 0.50, blue: 0.15, alpha: 1)
                : NSColor(calibratedRed: 0.35, green: 0.75, blue: 0.85, alpha: 1)
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedSystemFont(ofSize: size, weight: .medium),
                .foregroundColor: color,
                .kern: size * 0.2,
            ]
            let str = NSAttributedString(string: text, attributes: attrs)
            let sz = str.size()
            str.draw(at: NSPoint(x: box.midX - sz.width / 2, y: box.midY - sz.height / 2))
        }
        ctx.restoreGState()
    }

    private func flickerLit(seed: UInt32, el: Double) -> Bool {
        let step = UInt32(truncatingIfNeeded: Int64(max(0, (el / 110.0).rounded(.down))))
        var hash = seed &* 7919 &+ step &* 2654435761
        hash = hash ^ (hash >> 13)
        hash = hash &* 1274126177
        return ((hash >> 16) % 100) < 52
    }

    private func monoFont(_ size: CGFloat) -> NSFont {
        return NSFont.monospacedSystemFont(ofSize: size, weight: .regular)
    }

    private func drawText(_ s: String, at p: NSPoint, size: CGFloat, color: NSColor, centered: Bool) {
        let attrs: [NSAttributedString.Key: Any] = [
            .font: monoFont(size),
            .foregroundColor: color,
            .kern: size * 0.15,
        ]
        let str = NSAttributedString(string: s, attributes: attrs)
        var origin = p
        if centered { origin.x -= str.size().width / 2 }
        str.draw(at: origin)
    }

    private func drawStatus(now: Double) {
        let unit = max(bounds.height / 1080.0, 0.12)
        let store = PageStore.shared
        let mid = NSPoint(x: bounds.midX, y: bounds.midY)
        if store.online || now - startedAt < 8 || store.lastError.isEmpty {
            if now - startedAt < 0.5 && !store.online { return }
            drawText("GAIA GARDENS · CONNECTING...", at: NSPoint(x: mid.x, y: mid.y),
                     size: 22 * unit, color: NSColor(calibratedRed: 0.10, green: 0.42, blue: 0.48, alpha: 1), centered: true)
            return
        }
        let amber = NSColor(calibratedRed: 0.55, green: 0.36, blue: 0.08, alpha: 1)
        drawText("GAIA GARDENS · DISPLAY SERVER UNREACHABLE", at: NSPoint(x: mid.x, y: mid.y + 30 * unit),
                 size: 22 * unit, color: amber, centered: true)
        drawText(store.lastErrorURL, at: NSPoint(x: mid.x, y: mid.y - 5 * unit),
                 size: 16 * unit, color: amber, centered: true)
        drawText(store.lastError, at: NSPoint(x: mid.x, y: mid.y - 35 * unit),
                 size: 16 * unit, color: amber, centered: true)
    }

    private func drawBadge(_ s: String) {
        let unit = max(bounds.height / 1080.0, 0.12)
        let size = 12 * unit
        let attrs: [NSAttributedString.Key: Any] = [.font: monoFont(size), .kern: size * 0.15]
        let w = NSAttributedString(string: s, attributes: attrs).size().width
        drawText(s, at: NSPoint(x: bounds.maxX - 14 * unit - w, y: bounds.minY + 10 * unit),
                 size: size, color: NSColor(white: 0.23, alpha: 1), centered: false)
    }

    // MARK: options sheet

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
            var s = normalizeServer(serverField?.stringValue ?? "")
            if s.isEmpty { s = currentServer() }
            d.set(s, forKey: kServerKey)
            d.synchronize()
        }
        closeSheet()
        lastConfigFetch = -1000
        needsDisplay = true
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
