import Darwin
import Foundation
import LetItCookCore

/// Starts the local brain when nothing listens on the brain port, and stops it
/// when the app quits. Keys come in as environment variables for the child
/// only (never arguments, files, logs or the WebSocket), and are read from the
/// Keychain only when this class starts or checks its own brain: a brain
/// someone else runs never gets them. Output goes to
/// ~/Library/Logs/Let it Cook/brain.log. The child exits when the app goes away
/// (its stdin closes), so a crash never leaves a brain with stale keys behind.
public final class BrainProcess {
    public enum Outcome: Equatable {
        case alreadyRunning  // someone else's brain answered; we use it as is
        case started
        case failed(String)  // plain words for the UI
    }

    public private(set) var process: Process?
    public private(set) var spec: String?
    public private(set) var args: [String] = []
    /// The command of the brain this object started last (nil before the first start).
    public private(set) var lastCommand: BrainLaunch.Command?
    private(set) var keysPrint: Int?
    private var stdinPipe: Pipe?
    private var exited: DispatchSemaphore?
    /// The owner token of the brain this object started, and where it
    /// listens (public #958). Behind a lock: start() runs on `queue` and can
    /// take seconds, while sessions read the token on the main thread.
    private let tokenLock = NSLock()
    private typealias Owner = (token: String, host: String, port: Int, requested: Int, child: Process)
    private var owner: Owner?
    public var startTimeout: TimeInterval = 25
    /// Overrides for tests; the app uses the defaults.
    public var install: BrainLaunch.Install? = BrainProcess.readInstall()
    public var bundlePath = Bundle.main.bundlePath
    public var logURL = BrainProcess.defaultLogURL
    public var baseEnvironment = ProcessInfo.processInfo.environment
    let queue = DispatchQueue(label: "ai.letitcook.brain")

    public static var defaultLogURL: URL {
        let dir = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Logs/Let it Cook")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return dir.appendingPathComponent("brain.log")
    }

    /// ~/Library/Application Support/Let it Cook/brain.json, written by `make app`.
    public static var installURL: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Let it Cook/brain.json")
    }

    public static func readInstall() -> BrainLaunch.Install? {
        guard let d = try? Data(contentsOf: installURL) else { return nil }
        return try? JSONDecoder().decode(BrainLaunch.Install.self, from: d)
    }

    public static var uvCandidates: [String] {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return [home + "/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", home + "/.cargo/bin/uv"]
    }

    /// A `letitcook` subcommand run with the installed brain's Python.
    public static func tool(_ arguments: [String]) throws -> BrainLaunch.Command {
        try BrainLaunch.tool(install: readInstall(), bundlePath: Bundle.main.bundlePath, uvCandidates: uvCandidates,
                             arguments: arguments, exists: { FileManager.default.fileExists(atPath: $0) })
    }

    public init() {}

    private var active: Owner? { tokenLock.withLock { owner?.child.isRunning == true ? owner : nil } }
    public var running: Bool { active != nil }
    public var movedNote: String? {
        guard let o = active, o.requested != o.port else { return nil }
        return "Port \(o.requested) was busy. Let it Cook started its own service on port \(o.port) for this session."
    }

    /// The owner token for a session to `brainURL`, only when that is the
    /// brain this object started and it still runs; never for a remote brain
    /// or one someone else started.
    public func ownerToken(for brainURL: URL) -> String? {
        ownerConnection(for: brainURL)?.token
    }

    /// The session URL and owner token for the brain this object started:
    /// the URL names the literal address that brain bound (127.0.0.1, not
    /// "localhost"), so the name cannot resolve to another listener such
    /// as one on [::1] that would relay the proof. nil for any other brain.
    public func ownerConnection(for brainURL: URL) -> (url: URL, token: String)? {
        guard let o = active, let ep = BrainLaunch.localEndpoint(brainURL.absoluteString),
              o.host == ep.host, o.requested == ep.port,
              var c = URLComponents(url: brainURL, resolvingAgainstBaseURL: false) else { return nil }
        c.percentEncodedHost = o.host.contains(":") ? "[\(o.host)]" : o.host
        c.port = o.port
        guard let url = c.url else { return nil }
        return (url, o.token)
    }

    /// True when something accepts TCP connections on host:port.
    public static func listening(host: String, port: Int) -> Bool {
        guard (1...65535).contains(port) else { return false }
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr.s_addr = inet_addr(host == "::1" ? "127.0.0.1" : host)
        let r = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        return r == 0
    }

    /// Make sure a brain answers at `brainURL`. Starts one with `providerSpec`
    /// when the URL is local and nothing listens; restarts our own child when
    /// the spec or a key changed. `keys` (the Keychain read) is called only for
    /// a brain this object starts or already owns. Calls `done` on the main queue.
    /// `arguments`: extra `serve` flags (voice settings); a change restarts our child too.
    public func ensure(brainURL: String, providerSpec: String, arguments: [String] = [], allowAlternate: Bool = false,
                       keys: @escaping () -> [String: String], done: @escaping (Outcome) -> Void) {
        guard let ep = BrainLaunch.localEndpoint(brainURL) else {
            DispatchQueue.main.async { done(.alreadyRunning) }  // remote brain: not ours to start
            return
        }
        queue.async { [self] in
            var current: [String: String]?
            if let o = active, ep.host == o.host, ep.port == o.requested, spec == providerSpec, args == arguments {
                let values = keys()
                current = values
                if keysPrint == BrainLaunch.fingerprint(values), Self.listening(host: o.host, port: o.port) {
                    DispatchQueue.main.async { done(.started) }
                    return
                }
            }
            stopNow()
            let busy = Self.listening(host: ep.host, port: ep.port)
            if busy && !allowAlternate {
                DispatchQueue.main.async { done(.alreadyRunning) }
                return
            }
            let outcome = start(host: ep.host, port: busy ? 0 : ep.port, requested: ep.port,
                                providerSpec: providerSpec, arguments: arguments, keys: current ?? keys())
            DispatchQueue.main.async { done(outcome) }
        }
    }

    func start(host: String, port: Int, requested: Int? = nil, providerSpec: String, arguments: [String] = [],
               keys: [String: String]) -> Outcome {
        let cmd: BrainLaunch.Command
        do {
            cmd = try BrainLaunch.command(
                install: install ?? Self.readInstall(), bundlePath: bundlePath, uvCandidates: Self.uvCandidates,
                host: host, port: port, providerSpec: providerSpec, extraArguments: arguments,
                exists: { FileManager.default.fileExists(atPath: $0) })
        } catch {
            return .failed(BrainLaunch.notInstalledMessage)
        }
        lastCommand = cmd
        let p = Process()
        p.executableURL = URL(fileURLWithPath: cmd.executable)
        p.arguments = cmd.arguments
        let token = BrainLaunch.newOwnerToken()
        p.environment = BrainLaunch.childEnvironment(base: baseEnvironment, keys: keys, ownerToken: token)
        p.environment?["LET_IT_COOK_READY_PIPE"] = "1"
        let ready = Pipe()
        p.standardOutput = ready
        p.standardError = newLog() ?? FileHandle.nullDevice
        let done = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in done.signal() }
        let pipe = Pipe()  // we keep the write end; it closes when this app exits
        p.standardInput = pipe
        do {
            try p.run()
        } catch {
            return .failed("Could not start the brain (\(cmd.executable)): \(error.localizedDescription)")
        }
        process = p
        exited = done
        spec = providerSpec
        args = arguments
        keysPrint = BrainLaunch.fingerprint(keys)
        stdinPipe = pipe
        let handle = ready.fileHandleForReading
        var event = pollfd(fd: handle.fileDescriptor, events: Int16(POLLIN), revents: 0)
        if poll(&event, 1, Int32(clamping: Int(startTimeout * 1000))) > 0,
           let message = String(data: handle.availableData, encoding: .utf8),
           let bound = Int(message.dropFirst(6).dropLast()), message == "ready \(bound)\n",
           (1...65535).contains(bound), (port == 0 || port == bound), p.isRunning {
            tokenLock.withLock { owner = (token, host, bound, requested ?? port, p) }
            return .started
        }
        let tail = BrainLaunch.redact(logTail(), secrets: [token] + Array(keys.values))
        stopNow()
        return .failed(BrainLaunch.explain(logTail: tail, port: port, bundled: cmd.bundled))
    }

    /// The app went away without quitting cleanly (tests only): close the
    /// brain's stdin as a crash would, and forget the child.
    func simulateAppExit() {
        try? stdinPipe?.fileHandleForWriting.close()
        stdinPipe = nil
    }

    // Create a private log atomically. Never truncate a link or read a replacement.
    private func newLog() -> FileHandle? {
        var path = Array((logURL.path + ".XXXXXX").utf8CString)
        let fd = mkstemp(&path)
        guard fd >= 0 else { return nil }
        let log = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        guard rename(path, logURL.path) == 0 else { unlink(path); return nil }
        return log
    }

    func logTail(bytes: Int = 4000) -> String {
        var info = stat()
        guard bytes > 0, let h = process?.standardError as? FileHandle,
              fstat(h.fileDescriptor, &info) == 0, info.st_size > 0 else { return "" }
        let size = min(bytes, Int(info.st_size))
        var data = [UInt8](repeating: 0, count: size)
        let n = pread(h.fileDescriptor, &data, size, info.st_size - off_t(size))
        return String(decoding: data.prefix(max(0, n)), as: UTF8.self)
    }

    func stopNow() {
        guard let p = process else { return }
        if p.isRunning {
            p.terminate()
            if exited?.wait(timeout: .now() + 3) == .timedOut, p.isRunning { kill(p.processIdentifier, SIGKILL) }
        }
        exited = nil
        try? stdinPipe?.fileHandleForWriting.close()
        stdinPipe = nil
        process = nil
        tokenLock.withLock { owner = nil }
        spec = nil
        args = []
        keysPrint = nil
    }

    /// Stop the brain we started (no-op for a brain someone else runs).
    public func stop(wait: Bool = true) {
        tokenLock.withLock { owner = nil }
        if wait { queue.sync { stopNow() } } else { queue.async { self.stopNow() } }
    }
}
