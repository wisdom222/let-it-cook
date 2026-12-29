import Foundation

/// "Signed in on this Mac": which agent CLIs are installed and signed in,
/// found by running each CLI's own status command. Onboarding shows these
/// first, so a user with a plan already set up does not paste a key.
///
/// Same boundary as `ChatGPTPlan`: Let it Cook finds the CLI in the usual
/// install folders and absolute PATH folders, runs it only if `trustedExecutable`
/// passes, with a trimmed environment (no keys) and the home folder as working
/// folder. It never reads, copies or opens another tool's credential files or
/// tokens; the CLI keeps its own state. The status output is reduced to a
/// category and thrown away (it can hold an email address or a masked key).
/// The probes run at the same time, each with its own deadline.
public enum AgentCLI: String, CaseIterable, Sendable {
    case codex, claude, antigravity

    /// Each card stays paired with its noninteractive status check and allowed route.
    private var details: (binary: String, status: [String], account: String, route: AgentRoute, line: String) {
        switch self {
        case .codex:
            return ("codex", ["login", "status"], "ChatGPT", .provider(ChatGPTPlan.providerName),
                    "Your ChatGPT plan through the Codex CLI. No API key.")
        case .claude:
            // Anthropic restricts Claude plans to its own apps (docs/onboarding.md).
            return ("claude", ["auth", "status"], "Claude", .manual("Anthropic"),
                    "Anthropic lets only its own apps use a Claude plan. Add an Anthropic API key instead.")
        case .antigravity:
            return ("agy", ["login", "--status"], "Antigravity", .manual("Gemini"),
                    "Let it Cook cannot use Antigravity yet. A Gemini API key works today.")
        }
    }

    public var binary: String { details.binary }
    public var statusArguments: [String] { details.status }
    public var accountName: String { details.account }
    public var route: AgentRoute { details.route }
    public var cardLine: String { details.line }
    public var buttonTitle: String {
        switch route {
        case .provider: return "Use \(accountName)"
        case .manual(let name): return "Add \(name) key"
        }
    }

    /// An explicit path for this CLI (absolute; nothing else is tried).
    public var explicitVariable: String? { self == .codex ? "LET_IT_COOK_CODEX_BIN" : nil }

    /// Status output -> a category. The text itself is never kept.
    public func classify(exitCode: Int32, output: String) -> AgentAccount {
        switch self {
        case .codex:
            switch ChatGPTPlan.classify(exitCode: exitCode, output: output) {
            case .chatgpt: return .signedIn
            case .apiKey: return .apiKeyOnly
            case .signedOut: return .signedOut
            default: return .unknown
            }
        case .claude:
            guard exitCode == 0 else { return .signedOut }
            struct Status: Decodable { let loggedIn: Bool }
            guard let start = output.firstIndex(of: "{"), let end = output.lastIndex(of: "}"), start < end,
                  let status = try? JSONDecoder().decode(Status.self, from: Data(output[start...end].utf8))
            else { return .unknown }
            return status.loggedIn ? .signedIn : .signedOut
        case .antigravity:
            return exitCode == 0 ? .signedIn : .signedOut
        }
    }
}

/// What the card's button does.
public enum AgentRoute: Equatable, Sendable {
    /// Switch to this provider now (no key needed).
    case provider(String)
    /// Open Configure manually with this provider's key field.
    case manual(String)
}

public enum AgentAccount: Equatable, Sendable {
    case checking, missing, signedIn, apiKeyOnly, signedOut, unknown, timedOut

    /// Shown under "Signed in on this Mac".
    public var signedIn: Bool { self == .signedIn }
}

/// Runs a short status command and keeps at most `limit` bytes of its output.
///
/// The CLI starts in a process group of its own (posix_spawn with
/// POSIX_SPAWN_SETPGROUP), so a timeout stops the whole group: a child it
/// left behind is stopped too, as `run_status` does in src/letitcook/accounts.py.
/// No other descriptor of this app reaches it (POSIX_SPAWN_CLOEXEC_DEFAULT).
public enum CLIProbe {
    public static let outputLimit = 64 * 1024

    public struct Result: Equatable, Sendable {
        public var exitCode: Int32
        public var output: String
        var complete = true
    }

    /// nil when it could not start or ran past `timeout` (its whole process
    /// group is then stopped). `onStart` gets the process id (tests).
    public static func run(_ executable: String, _ arguments: [String], environment: [String: String],
                           directory: String, timeout: TimeInterval, limit: Int = outputLimit,
                           onStart: (pid_t) -> Void = { _ in }) -> Result? {
        guard timeout > 0 && timeout.isFinite else { return nil }
        let queue = kqueue()
        guard queue >= 0 else { return nil }
        defer { close(queue) }
        var fds: [Int32] = [-1, -1]
        guard pipe(&fds) == 0 else { return nil }
        let (readEnd, writeEnd) = (fds[0], fds[1])

        var actions: posix_spawn_file_actions_t?
        posix_spawn_file_actions_init(&actions)
        defer { posix_spawn_file_actions_destroy(&actions) }
        posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0)
        posix_spawn_file_actions_adddup2(&actions, writeEnd, 1)
        posix_spawn_file_actions_adddup2(&actions, writeEnd, 2)
        posix_spawn_file_actions_addchdir_np(&actions, directory)

        var attr: posix_spawnattr_t?
        posix_spawnattr_init(&attr)
        defer { posix_spawnattr_destroy(&attr) }
        posix_spawnattr_setpgroup(&attr, 0)  // a new group led by the CLI
        var none = sigset_t(), all = sigset_t()
        sigemptyset(&none)
        sigfillset(&all)
        posix_spawnattr_setsigmask(&attr, &none)
        posix_spawnattr_setsigdefault(&attr, &all)
        posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGMASK
                                                | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_CLOEXEC_DEFAULT))

        let argv = ([executable] + arguments).map { strdup($0) } + [nil]
        let envp = environment.map { strdup("\($0.key)=\($0.value)") } + [nil]
        defer { (argv + envp).forEach { free($0) } }
        var pid: pid_t = 0
        let spawned = posix_spawn(&pid, executable, &actions, &attr, argv, envp)
        close(writeEnd)
        guard spawned == 0 else {
            close(readEnd)
            return nil
        }
        onStart(pid)

        // Watch both ends on this probe's thread. Reap last so no other group
        // can reuse the pid while we close a pipe held by a lingering child.
        var changes = [
            kevent(ident: UInt(readEnd), filter: Int16(EVFILT_READ), flags: UInt16(EV_ADD), fflags: 0, data: 0, udata: nil),
            kevent(ident: UInt(pid), filter: Int16(EVFILT_PROC), flags: UInt16(EV_ADD | EV_ONESHOT),
                   fflags: UInt32(NOTE_EXIT), data: 0, udata: nil)
        ]
        var pending = Int32(changes.count), event = kevent()
        var exited = false, eof = false
        var buffer = Data(), chunk = [UInt8](repeating: 0, count: 8192)
        var deadline = DispatchTime.now() + timeout
        while !exited || !eof {
            let now = DispatchTime.now()
            guard now < deadline else { break }
            let ns = deadline.uptimeNanoseconds - now.uptimeNanoseconds
            var wait = timespec(tv_sec: Int(ns / 1_000_000_000), tv_nsec: Int(ns % 1_000_000_000))
            let count = kevent(queue, &changes, pending, &event, 1, &wait)
            pending = 0
            if count < 0 && errno == EINTR { continue }
            guard count == 1 else { break }
            if event.filter == EVFILT_PROC {
                // An immediate exit before registration reports ESRCH.
                guard event.flags & UInt16(EV_ERROR) == 0 || event.data == ESRCH else { break }
                exited = true
                deadline = min(deadline, .now() + 0.3)
            } else {
                guard event.flags & UInt16(EV_ERROR) == 0 else { break }
                let n = read(readEnd, &chunk, chunk.count)
                if n < 0 && errno == EINTR { continue }
                guard n >= 0 else { break }
                if n == 0 {
                    eof = true
                    close(readEnd)
                } else if buffer.count < limit {
                    buffer.append(contentsOf: chunk.prefix(min(n, limit - buffer.count)))
                }
            }
        }
        if (!exited || !eof) && killpg(pid, SIGKILL) != 0 { kill(pid, SIGKILL) }
        if !eof { close(readEnd) }
        var status: Int32 = 0
        while waitpid(pid, &status, 0) == -1 {
            if errno != EINTR { return nil }
        }
        guard exited else { return nil }
        let signal = status & 0x7f
        return Result(exitCode: signal == 0 ? (status >> 8) & 0xff : 128 + signal,
                      output: String(decoding: buffer, as: UTF8.self), complete: eof)
    }
}

public enum AgentAccounts {
    /// Seconds each status command may take. A CLI that hangs (a network
    /// check, a prompt) becomes `.timedOut` and never holds up the others.
    public static let timeout: TimeInterval = 5

    /// Check an explicit path alone. Otherwise try known locations before absolute PATH entries.
    public static func find(_ cli: AgentCLI, path: String?, home: String, explicit: String? = nil,
                            nvmBins: [String] = [], cwd: String? = FileManager.default.currentDirectoryPath,
                            isTrusted: (String) -> Bool) -> String? {
        if let explicit = explicit?.trimmingCharacters(in: .whitespaces), !explicit.isEmpty {
            let p = (explicit as NSString).expandingTildeInPath
            return p.hasPrefix("/") && isTrusted(p) ? p : nil
        }
        let binary = cli.binary
        var seen = Set<String>()
        for dir in ChatGPTPlan.candidateDirectories(home: home, nvmBins: nvmBins)
            + ChatGPTPlan.pathDirectories(path, cwd: cwd)
        where dir.hasPrefix("/") && seen.insert(dir).inserted {
            let candidate = (dir as NSString).appendingPathComponent(binary)
            if isTrusted(candidate) { return candidate }
        }
        return nil
    }

    /// The status of one CLI: find it, run its status command, classify.
    public static func check(_ cli: AgentCLI, env: [String: String], home: String, nvmBins: [String] = [],
                             timeout: TimeInterval = timeout,
                             isTrusted: (String) -> Bool = { ChatGPTPlan.trustedExecutable($0) }) -> AgentAccount {
        let explicit = cli.explicitVariable.flatMap { env[$0] }
        guard let exe = find(cli, path: env["PATH"], home: home, explicit: explicit, nvmBins: nvmBins, isTrusted: isTrusted)
        else { return .missing }
        var child = ChatGPTPlan.childEnvironment(env, codex: exe, home: home, nvmBins: nvmBins)
        if cli != .codex { child.removeValue(forKey: "CODEX_HOME") }
        if cli == .claude { child["CLAUDE_CONFIG_DIR"] = env["CLAUDE_CONFIG_DIR"] }
        guard let r = CLIProbe.run(exe, cli.statusArguments, environment: child, directory: home, timeout: timeout)
        else { return .timedOut }
        // A full buffer may have cut off a later sign-out or API-key status.
        guard r.complete, r.output.utf8.count < CLIProbe.outputLimit else { return .unknown }
        return cli.classify(exitCode: r.exitCode, output: r.output)
    }

    /// Every CLI at once; returns when all answered or ran out of time.
    public static func detect(_ clis: [AgentCLI] = AgentCLI.allCases, env: [String: String], home: String,
                              nvmBins: [String] = [], timeout: TimeInterval = timeout,
                              isTrusted: @escaping @Sendable (String) -> Bool = { ChatGPTPlan.trustedExecutable($0) })
        -> [AgentCLI: AgentAccount] {
        let lock = NSLock()
        let group = DispatchGroup()
        var out: [AgentCLI: AgentAccount] = [:]
        // One thread each, so a busy queue never runs them one after another.
        for cli in Set(clis) {
            group.enter()
            Thread.detachNewThread {
                let r = check(cli, env: env, home: home, nvmBins: nvmBins, timeout: timeout, isTrusted: isTrusted)
                lock.lock()
                out[cli] = r
                lock.unlock()
                group.leave()
            }
        }
        group.wait()
        return out
    }

    /// The cards under "Signed in on this Mac", in a fixed order.
    public static func signedIn(_ found: [AgentCLI: AgentAccount]) -> [AgentCLI] {
        AgentCLI.allCases.filter { found[$0]?.signedIn == true }
    }
}
