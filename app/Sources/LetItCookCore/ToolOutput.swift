import Darwin
import Foundation

/// One reader owns both pipes until EOF. A progress line can arrive long before
/// exit. Foundation's availableData can raise an uncatchable Objective-C exception.
package final class ToolOutput {
    private let child = Process()
    private let lock = NSLock()
    private var cancelled = false
    private let wake = Pipe()
    private let ended = DispatchSemaphore(value: 0)
    private var stopped: Bool { lock.withLock { cancelled } }

    package init(_ executable: String, _ arguments: [String], environment: [String: String]? = nil) {
        child.executableURL = URL(fileURLWithPath: executable)
        child.arguments = arguments
        child.environment = environment
        child.standardInput = FileHandle.nullDevice
    }

    package func cancel() {
        lock.withLock {
            guard !cancelled else { return }
            cancelled = true
            // The worker can be waiting for output or exit. Other processes
            // may still hold inherited output descriptors after the child exits.
            try? wake.fileHandleForWriting.close()
            ended.signal()
        }
    }

    private func terminate() {
        guard child.isRunning else { return }
        child.terminate()  // let the installer remove its partial download
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.5) { [child] in
            if child.isRunning { kill(child.processIdentifier, SIGKILL) }
        }
    }

    /// Stop when the consumer has its answer, the deadline passes, or a read
    /// fails. Return true only for clean EOF on every descriptor.
    package static func read(_ handles: [FileHandle], until deadline: DispatchTime, interrupt: FileHandle? = nil,
                             consume: (Int, Data) -> Bool) -> Bool {
        func input(_ h: FileHandle) -> pollfd { pollfd(fd: h.fileDescriptor, events: Int16(POLLIN), revents: 0) }
        var fds = handles.map(input)
        if let interrupt { fds.append(input(interrupt)) }
        var bytes = [UInt8](repeating: 0, count: 16384)
        var open = handles.count
        while open > 0 {
            let now = DispatchTime.now().uptimeNanoseconds
            guard now < deadline.uptimeNanoseconds else { return false }
            let ms = Int32(clamping: (deadline.uptimeNanoseconds - now - 1) / 1_000_000 + 1)
            let count = poll(&fds, nfds_t(fds.count), ms)
            if count < 0 && errno == EINTR { continue }
            guard count > 0, interrupt == nil || fds.last?.revents == 0 else { return false }
            for i in handles.indices where fds[i].revents != 0 {
                let n = Darwin.read(fds[i].fd, &bytes, bytes.count)
                if n < 0 && (errno == EAGAIN || errno == EINTR) { continue }
                if n == 0 { fds[i].fd = -1; open -= 1; continue }
                guard n > 0, consume(i, Data(bytes.prefix(n))) else { return false }
            }
        }
        return true
    }

    /// Speech reports on stdout. The updater writes progress on stderr and
    /// returns JSON on stdout. Keep the original bytes of a split UTF-8 line.
    package func run(timeout: TimeInterval? = nil, linesOnStdout: Bool = false, line: ((String) -> Void)? = nil)
        -> (status: Int32, data: Data)? {
        let out = Pipe()
        var streams = [out.fileHandleForReading]
        child.standardOutput = out
        if !linesOnStdout, line != nil {
            let err = Pipe()
            child.standardError = err
            streams.append(err.fileHandleForReading)
        } else { child.standardError = FileHandle.nullDevice }
        child.terminationHandler = { [ended] _ in ended.signal() }
        guard !stopped, (try? child.run()) != nil else { return nil }
        let deadline = timeout.map { DispatchTime.now() + $0 } ?? .distantFuture
        var pending = Data(), output = Data()
        var remaining = 1 << 20
        let complete = Self.read(streams, until: deadline, interrupt: wake.fileHandleForReading) { index, chunk in
            remaining -= chunk.count
            guard remaining >= 0 else { return false }
            if index == 0 && !linesOnStdout { output.append(chunk); return true }
            pending.append(chunk)
            while let nl = pending.firstIndex(of: 10) {
                guard !stopped else { return false }
                line?(String(decoding: pending[..<nl], as: UTF8.self))
                pending.removeSubrange(...nl)
            }
            return pending.count <= 65536
        }
        guard complete, ended.wait(timeout: deadline) == .success, !stopped else {
            terminate()
            return nil
        }
        if !pending.isEmpty {
            guard !linesOnStdout else { return nil }  // interrupted speech response
            line?(String(decoding: pending, as: UTF8.self))
        }
        return stopped ? nil : (child.terminationStatus, output)
    }
}
