import Foundation
import Testing
@testable import LetItCookCore

@Suite struct ProtocolTests {
    @Test func decodesServiceEventsWithoutRoundingTaskIDsOrParsingUnknownBodies() throws {
        func read(_ type: String, _ data: String, id: String = "e", ts: String = "0") throws -> BrainEvent {
            let raw = #"{"type":"\#(type)","id":"\#(id)","ts":\#(ts),"session":"s","data":\#(data)}"#
            return try JSONDecoder().decode(BrainEvent.self, from: Data(raw.utf8))
        }
        let event = try read(EventType.taskUpdated, #"{"state":"active","task_id":9007199254740993,"extra":"ok"}"#)
        #expect((event.payload as? TaskUpdated)?.task_id == "9007199254740993")
        #expect(try read("future", #"{"cmds":[{"cmd_id":"x","line":"done"}]}"#).payload == nil)
        #expect(throws: DecodingError.self) { try read(EventType.commands, #"{"cmds":[{"line":"done"}]}"#) }
        #expect(throws: DecodingError.self) { try read(EventType.axQuery, #"{"query_id":"x"}"#, id: "") }
        #expect(throws: DecodingError.self) { try read(EventType.liveState, #"{"on":true}"#, ts: "-1") }
    }

    @Test func typedEventsKeepTheExistingWireFormat() throws {
        func check(_ kind: String, _ data: some Encodable) throws {
            let typed = WireEnvelope(type: kind, id: "e", session: "s", ts: 1.25, data: data)
            let old = Envelope(type: kind, id: "e", session: "s", ts: 1.25, data: try JSONValue.from(data))
            let text = try typed.encoded()
            #expect(try text.utf8.elementsEqual(old.encoded().utf8))
            #expect(try Envelope.decode(text) == old)
        }
        let row = AXElementInfo(role: "AXButton", title: "查找… / Find", x: 12, y: 1, w: 5, h: 40, n: 1, enabled: false)
        try check(EventType.axElements, AXElements(table: "a", frameSeq: .max, frame: [960, 600], elements: [row]))
        try check(EventType.mediaFrameMeta, FrameMeta(seq: 4, width: 960, height: 600, display: 1, scale: 2, changedRect: [],
                                                  region: [-480, -0.25, 480, 300], windows: 1, captured: 1.2))
        try check(EventType.inputTextAppend, InputTextAppend(text: "hello\n👩‍💻 “你好” \\ \""))
        try check(EventType.inputAudioCancel, [String: String]())
        try check(EventType.commandResults, CommandResults(results: [.init(cmdID: "c", ok: true, at: 0.1, observed: ["x": 1])]))
    }

    @Test func envelopeRoundTrip() throws {
        let create = SessionCreate(
            displays: [DisplayInfo(id: 1, widthPt: 1512, heightPt: 982, scale: 2, originX: 0, originY: 0)],
            mode: .background, inputBackend: "ax+pid", targetApp: "FixtureApp")
        let env = Envelope(type: EventType.sessionCreate, session: nil, ts: 0.0, data: try JSONValue.from(create))
        let text = try env.encoded()
        #expect(text.contains("\"type\":\"session.create\""))
        #expect(text.contains("\"modes\":[\"dry-run\",\"background\"]"))
        let back = try Envelope.decode(text)
        #expect(back == env)
        let p = try back.payload(SessionCreate.self)
        #expect(p.displays.first?.width_pt == 1512)
        #expect(p.mode == "background")
    }

    @Test func decodeBrainCommands() throws {
        let text = """
        {"type":"computer.commands","id":"evt_1","session":"s_1","ts":12.5,
         "data":{"cmds":[{"cmd_id":"c1","line":"click 10 20","target":{"x":10,"y":20,"display":1}},
                         {"cmd_id":"c2","line":"type \\"Jev\\"","frame_seq":7}]}}
        """
        let env = try Envelope.decode(text)
        let cmds = try env.payload(CommandsEvent.self)
        #expect(cmds.cmds.count == 2)
        #expect(cmds.cmds[0].target?.display == 1)
        #expect(cmds.cmds[1].frame_seq == 7)
        #expect(CommandParser.parse(cmds.cmds[1].line)?.command == .type(text: "Jev"))
    }

    @Test func taskUpdatedAcceptsIntIDsAndStringNotes() throws {
        let env = try Envelope.decode(#"{"type":"task.updated","id":"e","ts":1,"data":{"task_id":3,"state":"active","title":"Search","notes":"one"}}"#)
        let t = try env.payload(TaskUpdated.self)
        #expect(t.task_id == "3")
        #expect(t.notes == ["one"])
    }

    @Test func nackAndResultsEncode() throws {
        let nack = InputNack(scope: .escape, cmdIDs: ["c3", "c4"], released: ["shift", "mouse_left"])
        let v = try JSONValue.from(nack)
        #expect(v["scope"]?.string == "escape")
        #expect(v["released"]?.array?.count == 2)
        let r = CommandResults(results: [CommandResult(cmdID: "c1", ok: false, at: 1.25, error: "stale_target")])
        let rv = try JSONValue.from(r)
        #expect(rv["results"]?.array?.first?["error"]?.string == "stale_target")
    }

    @Test func labelKnownValues() {
        #expect(LabelUpdated(label: "Waiting for you").known == .waiting)
        #expect(LabelUpdated(label: "Something new").known == .working)
    }

    @Test func jsonValueNumbersStayIntegers() throws {
        let v: JSONValue = ["a": 3, "b": 1.5, "c": [true, nil, "x"]]
        let s = String(decoding: try JSONEncoder().encode(v), as: UTF8.self)
        #expect(s.contains("\"a\":3"))
        #expect(s.contains("1.5"))
        #expect(v["c"]?.array?.count == 3)
        for n in [9007199254740993, -9007199254740993, Int.min, Int.max] {
            let text = #"{"type":"task.updated","id":"t","session":"s","ts":0,"data":{"task_id":\#(n),"state":"done"}}"#
            let env = try Envelope.decode(text)
            #expect(env.data["task_id"]?.int == n)
            #expect(try env.payload(TaskUpdated.self).task_id == String(n))
            #expect(try env.encoded().contains(String(n)))
        }
        #expect(JSONValue.string("NaN").int == nil && JSONValue.number(1e70).int == nil)
    }

    @Test func mediaFrameRoundTripBigEndian() throws {
        let f = MediaFrame(kind: .jpeg, ts: 1350.478, seq: 258, payload: Data([0xFF, 0xD8, 0xFF]))
        let data = f.encoded()
        #expect(data.count == 16)
        #expect(data[0] == 0x01)
        // seq 258 big-endian = 00 00 01 02 at bytes 9..12
        #expect(Array(data[9...12]) == [0, 0, 1, 2])
        // ts big-endian: first byte of 1350.478 as float64 is 0x40
        #expect(data[1] == 0x40)
        let back = try MediaFrame.decode(data)
        #expect(back == f)
        #expect(throws: MediaFrame.DecodeError.tooShort) { try MediaFrame.decode(Data([1, 2])) }
        #expect(throws: MediaFrame.DecodeError.unknownKind(9)) { try MediaFrame.decode(Data(repeating: 9, count: 13)) }
    }

    @Test func slicedMediaHasUnalignedHeadersAndZeroBasedPayloads() throws {
        for offset in 0...16 {
            let packet = MediaFrame(kind: .voice, ts: -0.0, seq: .max, payload: Data(repeating: 5, count: offset * 16))
            let buffer = Data(count: offset) + packet.encoded()
            let frame = try MediaFrame.decode(buffer.dropFirst(offset))
            #expect(frame == packet && frame.ts.bitPattern == packet.ts.bitPattern)
            #expect(frame.payload.startIndex == 0)
        }
    }
}
