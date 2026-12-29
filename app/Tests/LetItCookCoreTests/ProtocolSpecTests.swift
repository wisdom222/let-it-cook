import Foundation
import Testing
@testable import LetItCookCore

/// Every example in the machine-readable protocol (protocol/let-it-cook-protocol.v1.json)
/// decodes into the Swift type the spec names for it (`x-swift`), and client
/// payloads the app builds encode only keys the spec knows.
/// tests/test_protocol_spec.py checks the same file against the brain and the
/// field lists in Protocol.swift.
@Suite struct ProtocolSpecTests {
    static func specURL() throws -> URL {
        var dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<6 {
            let candidate = dir.appendingPathComponent("protocol/let-it-cook-protocol.v1.json")
            if FileManager.default.fileExists(atPath: candidate.path) { return candidate }
            dir = dir.deletingLastPathComponent()
        }
        throw CocoaError(.fileNoSuchFile)
    }

    static func defs() throws -> [String: [String: Any]] {
        let spec = try JSONSerialization.jsonObject(with: Data(contentsOf: specURL())) as? [String: Any]
        return spec?["$defs"] as? [String: [String: Any]] ?? [:]
    }

    static let types: [any Decodable.Type] = [
        SessionCreate.self, DisplayInfo.self, CommandResults.self, CommandResult.self, InputNack.self,
        ConfirmReply.self, DrawEvent.self, InputTextAppend.self, ClientState.self, FrameMeta.self,
        LiveStart.self, AXElementInfo.self, AXResult.self, AXElements.self, MemoryLookup.self, MemoryReview.self,
        SessionCreated.self, LabelUpdated.self, CommandsEvent.self, WireCommand.self, SafetyEvent.self,
        ConfirmRequest.self, InkDraw.self, SayEvent.self, AnswerPreview.self, TaskUpdated.self, ClockReport.self, ErrorEvent.self,
        LiveState.self, LiveTranscript.self, LiveActivity.self, AXQuery.self, SpeechLocal.self, PointCheck.self, PointResult.self,
    ]
    static let decoders = Dictionary(uniqueKeysWithValues: types.map { (String(describing: $0), $0) })

    @Test func everySpecExampleDecodesIntoItsSwiftType() throws {
        let defs = try Self.defs()
        var decoded = 0
        for (name, def) in defs {
            guard let swift = def["x-swift"] as? String else { continue }
            let type = try #require(Self.decoders[swift], "no Swift decoder registered for \(swift) (\(name))")
            for example in def["examples"] as? [Any] ?? [] {
                _ = try JSONDecoder().decode(type, from: JSONSerialization.data(withJSONObject: example))
                decoded += 1
            }
        }
        #expect(decoded >= 25)
        #expect(Set(defs.values.compactMap { $0["x-swift"] as? String }) == Set(Self.decoders.keys))
    }

    @Test func clientPayloadsEncodeOnlySpecKeys() throws {
        let defs = try Self.defs()
        func keys(_ value: some Encodable) throws -> Set<String> {
            let obj = try JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any]
            return Set(obj?.keys ?? [:].keys)
        }
        func known(_ def: String) -> Set<String> {
            Set((defs[def]?["properties"] as? [String: Any])?.keys ?? [:].keys)
        }
        let create = SessionCreate(displays: [DisplayInfo(id: 1, widthPt: 10, heightPt: 10, scale: 2, originX: 0, originY: 0)],
                                   mode: .background, inputBackend: "ax+pid", targetApp: "FixtureApp")
        #expect(try keys(create).isSubset(of: known("SessionCreate")))
        let state = ClientState(held: [], frontmostApp: nil, pointerX: 1, pointerY: 2, axFocus: (role: "AXButton", title: "Go"),
                                focusContext: "Delete it?", focusAfterCmd: "c_000000000001")
        let stateProps = defs["ClientState"]?["properties"] as? [String: Any]
        let focusProps = (stateProps?["ax_focus"] as? [String: Any])?["properties"] as? [String: Any]
        #expect(try keys(state.ax_focus!) == Set(focusProps?.keys ?? [:].keys))
        #expect(try keys(state).isSubset(of: known("ClientState")))
        let meta = FrameMeta(seq: 1, width: 2, height: 3, display: 1, scale: 2, changedRect: [], region: [0, 0, 1, 1], windows: 1,
                             captured: 0.5)
        #expect(try keys(meta).isSubset(of: known("FrameMeta")))
        let el = AXElementInfo(role: "AXButton", title: "Go", x: 1, y: 2, w: 3, h: 4, n: 1, enabled: false,
                               help: "Go there", ancestor: "Toolbar", dialog: "Delete it?")
        #expect(try keys(AXElements(table: "t", frameSeq: 1, frame: [2, 3], elements: [el], truncated: true)).isSubset(of: known("AXElements")))
        #expect(try keys(el).isSubset(of: known("AXElement")))
        #expect(try keys(CommandResult(cmdID: "c", ok: true, at: 1, error: "x", observed: [:])).isSubset(of: known("CommandResult")))
        #expect(try keys(InputNack(scope: .escape, cmdIDs: [], released: [])).isSubset(of: known("InputNack")))
    }
}
