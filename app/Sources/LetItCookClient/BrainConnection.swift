import Foundation
import LetItCookCore

/// One WebSocket to the brain. Decode on the session queue, deliver on main.
public final class BrainConnection: NSObject, URLSessionWebSocketDelegate {
    public let url: URL
    public var onEvent: ((Envelope) -> Void)? { didSet { onMessage = nil } }
    var onMessage: ((BrainEvent) -> Void)?
    public var onMedia: ((MediaFrame) -> Void)?
    public var onOpen: (() -> Void)?
    public var onClose: ((String) -> Void)?
    var task: URLSessionWebSocketTask?
    public private(set) var isOpen = false
    public private(set) var sentFrames = 0
    public private(set) var sentEvents = 0

    public init(url: URL) { self.url = url }

    public func connect() {
        close()
        let session = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: nil)
        let socket = session.webSocketTask(with: url)
        socket.maximumMessageSize = 16 << 20
        task = socket
        socket.resume()
        session.finishTasksAndInvalidate() // release the delegate when this one socket ends
        receive(socket, typed: onMessage != nil)
    }

    public func close() {
        task?.cancel(with: .normalClosure, reason: nil)
        task = nil
        isOpen = false
    }

    /// Tests read outgoing events here (no socket needed).
    var sentTap: ((Envelope) -> Void)?

    public func send(_ env: Envelope) {
        if let text = try? env.encoded() { send(encoded: text) }
    }

    func send(encoded text: String) {
        sentEvents += 1
        if let sentTap, let event = try? Envelope.decode(text) { sentTap(event) }
        write(.string(text))
    }

    public func send(media: MediaFrame) {
        sentFrames += 1
        write(.data(media.encoded()))
    }

    private func write(_ message: URLSessionWebSocketTask.Message) {
        guard let task else { return }
        task.send(message) { [weak self] error in
            if error != nil { self?.closed(task, "Could not send to the service.") }
        }
    }

    private func receive(_ socket: URLSessionWebSocketTask, typed: Bool) {
        socket.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .failure(let error):
                self.closed(socket, "Connection lost (\((error as NSError).code)).")
                return
            case .success(.string(let s)):
                if typed {
                    let event = try? JSONDecoder().decode(BrainEvent.self, from: Data(s.utf8))
                    self.deliver(socket) { c in
                        if let receive = c.onMessage { event.map(receive) }
                        else if let raw = c.onEvent { (try? Envelope.decode(s)).map(raw) }
                    }
                } else if let event = try? Envelope.decode(s) {
                    self.deliver(socket) { $0.onEvent?(event) }
                }
            case .success(.data(let d)):
                if let media = try? MediaFrame.decode(d) { self.deliver(socket) { $0.onMedia?(media) } }
            @unknown default: break
            }
            self.receive(socket, typed: typed)
        }
    }

    private func deliver(_ socket: URLSessionWebSocketTask, _ action: @escaping (BrainConnection) -> Void) {
        DispatchQueue.main.async { [weak self] in
            guard let self, self.task === socket else { return }
            action(self)
        }
    }

    private func closed(_ socket: URLSessionWebSocketTask, _ why: String) {
        deliver(socket) { $0.close(); $0.onClose?(why) }
    }

    // Only the address shown for consent may receive the session or its media.
    public func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                           newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        if let socket = task as? URLSessionWebSocketTask {
            closed(socket, "The service redirected the connection. Check its address in Settings → Models.")
        }
        completionHandler(nil)
    }

    public func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) {
        deliver(webSocketTask) { $0.isOpen = true; $0.onOpen?() }
    }

    public func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                           didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        closed(webSocketTask, "Connection closed (\(closeCode.rawValue)).")
    }
}
