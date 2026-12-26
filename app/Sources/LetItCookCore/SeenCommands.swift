/// The built-in service sends c_ plus twelve digits in increasing order.
/// Keep one ID for the entire session. Other IDs use a bounded recent set.
public struct SeenCommands: Sendable {
    public let capacity: Int
    private var last: String?
    private var ids = Set<String>()
    private var order: ArraySlice<String> = []
    public private(set) var repeats = 0

    public init(capacity: Int = 512, ordered: Bool = false) {
        self.capacity = max(1, capacity)
        last = ordered ? "" : nil
    }

    private func previous(_ id: String) -> String? {
        guard let last, id.utf8.count == 14 else { return nil }
        var id = id
        return id.withUTF8 { bytes in
            guard bytes[0] == UInt8(ascii: "c"), bytes[1] == UInt8(ascii: "_") else { return nil }
            return bytes.dropFirst(2).allSatisfy { (48...57).contains($0) } ? last : nil
        }
    }

    package func contains(_ id: String) -> Bool {
        previous(id).map { id <= $0 } ?? ids.contains(id)
    }

    public mutating func take(_ id: String) -> Bool {
        if let last = previous(id) {
            if id > last { self.last = id; return true }
        } else if ids.insert(id).inserted {
            order.append(id)
            if order.count > capacity { ids.remove(order.removeFirst()) }
            return true
        }
        repeats += 1
        return false
    }

    public mutating func reset() {
        if last != nil { last = "" }
        ids.removeAll()
        order.removeAll()
    }
}
