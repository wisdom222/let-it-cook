import CoreGraphics
import Foundation
import LetItCookCore

/// Listen-only CGEventTap: tells the session when the user touches the mouse
/// or keyboard (stop, NACK) and when Esc is pressed twice (stop everything).
/// It never modifies or blocks events. Events Let it Cook posts carry
/// `LetItCook.eventTag` and are ignored.
public final class UserInputTap {
    public var onDecision: ((InputArbiter.Decision, ObservedInput) -> Void)?
    /// Every Esc the user presses (not ours): stops speech and clears ink.
    public var onEscape: (() -> Void)?
    var onUnavailable: (() -> Void)?
    /// Whether the session is planning or running a command the user can interrupt.
    public var agentBusy: () -> Bool = { false }
    public private(set) var arbiter = InputArbiter()
    public private(set) var error: String?
    let clock: SessionClock
    var tap: CFMachPort?

    public init(clock: SessionClock) { self.clock = clock }

    public static let mask: CGEventMask = {
        let types: [CGEventType] = [.keyDown, .keyUp, .flagsChanged, .leftMouseDown, .rightMouseDown, .otherMouseDown,
                                    .leftMouseUp, .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged, .scrollWheel]
        return types.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << $1.rawValue) }
    }()

    /// Reduce a CGEvent to what the arbiter needs. Pure; tests feed synthetic events.
    public static func observe(_ type: CGEventType, _ event: CGEvent, time: Double) -> ObservedInput? {
        let kind: ObservedInput.Kind
        switch type {
        case .keyDown: kind = .keyDown
        case .keyUp: kind = .keyUp
        case .flagsChanged: kind = .flagsChanged
        case .leftMouseDown, .rightMouseDown, .otherMouseDown: kind = .mouseDown
        case .leftMouseUp, .rightMouseUp, .otherMouseUp: kind = .mouseUp
        case .mouseMoved: kind = .mouseMove
        case .leftMouseDragged, .rightMouseDragged, .otherMouseDragged: kind = .mouseDrag
        case .scrollWheel: kind = .scroll
        default: return nil
        }
        let isKey = kind == .keyDown || kind == .keyUp || kind == .flagsChanged
        let code = (kind == .keyDown || kind == .keyUp) ? UInt16(event.getIntegerValueField(.keyboardEventKeycode)) : nil
        let p = isKey ? nil : Optional(event.location)
        let flags = kind == .flagsChanged ? Optional(event.flags.rawValue & modifierMask) : nil
        return ObservedInput(kind: kind, keyCode: code, userData: event.getIntegerValueField(.eventSourceUserData), time: time,
                             x: p.map { Double($0.x) }, y: p.map { Double($0.y) }, flags: flags)
    }

    /// The device-independent modifier bits: caps lock, shift, control,
    /// option, command and fn. Side (left/right) and coalescing bits are left
    /// out, so a remapper's virtual keyboard reporting the same modifiers
    /// counts as the same state (#371).
    public static let modifierMask: UInt64 = (CGEventFlags.maskAlphaShift.rawValue | CGEventFlags.maskShift.rawValue
        | CGEventFlags.maskControl.rawValue | CGEventFlags.maskAlternate.rawValue | CGEventFlags.maskCommand.rawValue
        | CGEventFlags.maskSecondaryFn.rawValue)

    /// How much pointer motion counts as the user taking over.
    public var tolerance: PointerTolerance = .standard {
        didSet { arbiter.apply(tolerance) }
    }

    /// Feed one event through the arbiter (also used by tests).
    @discardableResult
    public func handle(_ input: ObservedInput) -> InputArbiter.Decision {
        if input.kind == .keyDown, input.keyCode == 53, !input.isOurs { onEscape?() }
        let d = arbiter.observe(input, agentBusy: agentBusy())
        if d != .ignore { onDecision?(d, input) }
        return d
    }

    public func resetKillSwitch() { arbiter.killSwitch.reset() }

    func enable(using activate: (CFMachPort) -> Bool = {
        CGEvent.tapEnable(tap: $0, enable: true)
        return CGEvent.tapIsEnabled(tap: $0)
    }) -> Bool {
        guard let tap else { return false }
        guard CFMachPortIsValid(tap), activate(tap) else {
            error = "input monitoring unavailable"
            stop()
            return false
        }
        return true
    }

    /// Install on the main run loop. Needs Accessibility or Input Monitoring;
    /// returns false (and sets `error`) when the system refuses.
    @discardableResult
    public func start() -> Bool {
        if tap != nil { return enable() }
        error = nil
        let ref = Unmanaged.passUnretained(self).toOpaque()
        let cb: CGEventTapCallBack = { _, type, event, refcon in
            guard let refcon else { return Unmanaged.passUnretained(event) }
            let me = Unmanaged<UserInputTap>.fromOpaque(refcon).takeUnretainedValue()
            guard me.tap != nil else { return Unmanaged.passUnretained(event) }
            if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
                if !me.enable() { me.onUnavailable?() }
            } else if let o = UserInputTap.observe(type, event, time: me.clock.now()) {
                me.handle(o)
            }
            return Unmanaged.passUnretained(event)
        }
        guard let t = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                        eventsOfInterest: Self.mask, callback: cb, userInfo: ref)
        else {
            error = "Cannot monitor input. Check Input Monitoring or \(AXPermission.settings.page) in System Settings."
            return false
        }
        tap = t
        guard let source = CFMachPortCreateRunLoopSource(nil, t, 0) else {
            error = "cannot schedule input monitoring"
            stop()
            return false
        }
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        return enable()
    }

    public func stop() {
        guard let t = tap else { return }
        tap = nil
        CFMachPortInvalidate(t)  // Also removes all of its run loop sources.
    }

    deinit { stop() }
}
