import Foundation

/// What the client remembers about an element when it lists it in an
/// `ax.elements` table, and reads again right before acting on it. Pure
/// value, so the stale check is testable without the Accessibility API.
public struct ElementSnapshot: Equatable, Sendable {
    public var role: String
    /// Title, description, placeholder and identifier: what the element is
    /// called. Its value (typed text, a label's text) is not part of it, so
    /// typing into a field does not make the field stale.
    public var name: String
    /// Frame in Quartz global points: x, y, w, h.
    public var frame: [Double]
    public var enabled: Bool
    public var pid: Int32
    /// A second press can undo a selection. Never retain text field values here.
    public var selection: Int8?

    public init(role: String, name: String, frame: [Double], enabled: Bool, pid: Int32, selection: Int8? = nil) {
        self.role = role
        self.name = name
        self.frame = frame
        self.enabled = enabled
        self.pid = pid
        self.selection = selection
    }

    public var center: (x: Double, y: Double)? {
        guard frame.count == 4 else { return nil }
        return (frame[0] + frame[2] / 2, frame[1] + frame[3] / 2)
    }
}

public enum ElementCheck {
    /// Frames may differ by this much (points) from rounding alone.
    public static let tolerance = 1.0

    /// nil when `now` is still the element the table listed; otherwise why
    /// not (the client reports any of these as `stale_target`).
    public static func changed(_ then: ElementSnapshot, _ now: ElementSnapshot?) -> String? {
        guard let now else { return "element gone" }
        if now.pid != then.pid { return "element in another process" }
        if now.role != then.role { return "role changed" }
        if now.name != then.name { return "label changed" }
        if now.selection != then.selection { return "selection changed" }
        guard now.frame.count == 4, then.frame.count == 4 else { return "frame unknown" }
        for i in 0..<4 where abs(now.frame[i] - then.frame[i]) > tolerance { return "frame changed" }
        return nil
    }
}

/// One listed element: what goes on the wire, plus the client's handle and
/// snapshot for the re-check.
public struct ElementEntry<Ref> {
    public var info: AXElementInfo
    public var actionable: Bool
    public var snapshot: ElementSnapshot
    public var ref: Ref
    public var window: Ref?

    public init(info: AXElementInfo, actionable: Bool, snapshot: ElementSnapshot, ref: Ref, window: Ref? = nil) {
        self.info = info
        self.actionable = actionable
        self.snapshot = snapshot
        self.ref = ref
        self.window = window
    }
}

public enum ElementOrdering {
    public static let defaultLimit = 150

    /// What sits in an open menu, popover, sheet or dialog first (`layer`):
    /// it is on top, and a cap must never cut it for controls behind it.
    /// Then, within each, visible and actionable first (enabled controls,
    /// then disabled ones, then text and images), each group in reading
    /// order; capped at `limit` and numbered from 1. Returns the entries and
    /// whether any were cut.
    public static func numbered<Ref>(_ items: [ElementEntry<Ref>], limit: Int = defaultLimit) -> ([ElementEntry<Ref>], Bool) {
        // Sort small keys, keeping the original index as the last tie-break.
        // Only copy the rows that fit in the wire table.
        let order = items.enumerated().map { i, e in
            let group = (e.info.layer == nil ? 3 : 0) + (e.actionable ? (e.snapshot.enabled ? 0 : 1) : 2)
            return (group, e.info.y / 8, e.info.x, i)
        }.sorted(by: <)
        var out = order.prefix(max(0, limit)).map { items[$0.3] }
        for i in out.indices {
            out[i].info.n = i + 1
            out[i].info.enabled = out[i].snapshot.enabled ? nil : false
        }
        return (out, items.count > out.count)
    }

    public static func sameTable<Ref>(_ a: [ElementEntry<Ref>], _ b: [ElementEntry<Ref>],
                                      sameRef: (Ref, Ref) -> Bool = { _, _ in true }) -> Bool {
        a.count == b.count && zip(a, b).allSatisfy { old, new in
            guard old.info == new.info, old.snapshot == new.snapshot, sameRef(old.ref, new.ref) else { return false }
            if let first = old.window, let second = new.window { return sameRef(first, second) }
            return old.window == nil && new.window == nil
        }
    }
}

/// One copy of each numbered table. A new ID never revives a discarded handle.
public struct ElementTableStore<Ref> {
    public var capacity: Int
    private var tables: [(id: String, entries: [ElementEntry<Ref>], truncated: Bool)] = []
    private var counter = 0
    public var latest: String? { tables.last?.id }
    public var order: [String] { tables.map(\.id) }

    public init(capacity: Int = 8) { self.capacity = capacity }

    public func matching(_ entries: [ElementEntry<Ref>], truncated: Bool, sameRef: (Ref, Ref) -> Bool) -> String? {
        guard let t = tables.last, t.truncated == truncated,
              ElementOrdering.sameTable(t.entries, entries, sameRef: sameRef) else { return nil }
        return t.id
    }

    public mutating func add(_ entries: [ElementEntry<Ref>], truncated: Bool = false) -> String {
        counter += 1
        let id = "e\(counter)"
        tables.append((id, entries, truncated))
        if tables.count > capacity { tables.removeFirst(tables.count - max(0, capacity)) }
        return id
    }

    public func lookup(table: String, n: Int, axOnly: Bool = false, empty: Bool = false) -> ElementEntry<Ref>? {
        guard n > 0, let t = tables.last(where: { $0.id == table }) else { return nil }
        let rows = t.entries
        let row = n <= rows.count && rows[n - 1].info.n == n ? rows[n - 1] : rows.last { $0.info.n == n }
        if let row, empty || (axOnly && row.info.role == "AXButton") {
            guard latest == table, row.snapshot.enabled, !t.truncated || (!empty && row.info.unique_button == true),
                  row.info.inexact != true, row.window != nil else { return nil }
            if empty {
                guard axOnly, row.info.role == "AXTextField" || row.info.role == "AXSearchField",
                      row.info.value?.isEmpty != false else { return nil }
            }
        }
        return row
    }

    /// A row may move when typing changes the list. Both original handles must survive.
    public func searchField(_ ref: WireCommand.ElementRef, button: ElementEntry<Ref>,
                            sameRef: (Ref, Ref) -> Bool) -> ElementEntry<Ref>? {
        guard let search = ref.search, latest == ref.table, search.table != ref.table,
              button.info.role == "AXButton", let window = button.window,
              let field = lookup(table: ref.table, n: search.current_field),
              field.info.role == "AXSearchField" || field.info.role == "AXTextField",
              field.info.value?.isEmpty == false else { return nil }
        for (n, row) in [(search.field, field), (search.button, button)] {
            guard let original = lookup(table: search.table, n: n),
                  let then = original.window, let now = row.window, sameRef(then, window), sameRef(now, window),
                  original.info.inexact != true, row.info.inexact != true,
                  original.snapshot == row.snapshot, sameRef(original.ref, row.ref) else { return nil }
        }
        return field
    }

    /// A same-sized replacement window can expose identical labels, values and coordinates.
    /// Only attest to rows from the original Mac window with both original controls still present.
    public func followsSearch(_ ref: WireCommand.ElementRef, in rows: [ElementEntry<Ref>], sameRef: (Ref, Ref) -> Bool) -> Bool {
        guard let search = ref.search, let field = lookup(table: ref.table, n: search.current_field),
              let button = lookup(table: ref.table, n: ref.n), let window = field.window, let other = button.window,
              sameRef(window, other) else { return false }
        var hasField = false, hasButton = false
        for row in rows {
            guard let source = row.window, sameRef(source, window) else { return false }
            if row.info.role == field.info.role && sameRef(row.ref, field.ref) { hasField = true }
            if row.info.role == button.info.role && sameRef(row.ref, button.ref) { hasButton = true }
        }
        return hasField && hasButton
    }

    public mutating func removeAll() { tables.removeAll() }
}
