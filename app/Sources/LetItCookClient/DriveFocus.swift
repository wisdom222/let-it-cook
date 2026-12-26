import Foundation
import LetItCookCore

/// Local evidence for a single foreground request. Two other apps both look like
/// "no front app" on the wire. Switching between them still cancels the request.
final class DriveFocus {
    private(set) var revision = 0
    private(set) var front: pid_t?
    private var changedAt = -Double.infinity
    private var documents: [AppWindow] = []
    private var layout: Int?
    private var first: UInt32?
    private var captured = -Double.infinity
    var request: (from: ProcessIdentity, to: ProcessIdentity, until: Double, recording: Bool)?

    func cancel() {
        request = nil
        revision &+= 1
    }

    func observe(_ pid: pid_t?, now: Double) {
        guard pid != front else { return }
        if revision != 0 { changedAt = now }
        front = pid
        first = nil
        cancel()
    }

    func record(_ frame: CapturedFrame) {
        if layout != frame.windowRevision || documents != frame.documents {
            if !documents.isEmpty { request = nil }
            layout = frame.windowRevision
            documents = frame.documents
            first = nil
            revision &+= 1
        }
        captured = frame.captured ?? -.infinity
        if layout == nil || !captured.isFinite || captured < changedAt || captured > frame.ts {
            cancel()
            first = nil
        } else if first == nil { first = frame.seq }
    }

    /// The click, its frame and the front app must still refer to the same view.
    func take(_ seq: UInt32?, at point: CGPoint, target: ProcessIdentity, now: Double)
        -> (from: ProcessIdentity, document: AppWindow, until: Double)? {
        guard let request, !request.recording else { return nil }
        self.request = nil
        let until = min(request.until, captured + 1.5)
        guard request.to == target, request.from.pid == front, request.from.pid != target.pid,
              let first, let seq, seq >= first, now >= captured, now <= until,
              let document = documents.first(where: { $0.frame.contains(point) }), document.pid == target.pid else { return nil }
        return (request.from, document, until)
    }
}
