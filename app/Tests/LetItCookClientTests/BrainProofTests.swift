import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

func drainCallbacks() async {
    await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
}

/// The app and the brain it starts prove the owner token to each other
/// without sending it. A program that answers on the brain's port without
/// the token gets no frame, no state and no input from the app.
@Suite struct BrainProofTests {
    static let token = "test-owner-token-" + String(repeating: "0", count: 32)
    final class Box<T> { var value: T; init(_ v: T) { value = v } }

    @MainActor @Test func oldSocketCannotOpenOrCloseItsReplacement() async {
        let c = BrainConnection(url: URL(string: "ws://127.0.0.1:1")!)
        let old = URLSession.shared.webSocketTask(with: c.url)
        let current = URLSession.shared.webSocketTask(with: c.url)
        c.task = current // neither task runs
        var opened = 0, closed = [String]()
        c.onOpen = { opened += 1 }
        c.onClose = { closed.append($0) }
        c.urlSession(.shared, webSocketTask: old, didOpenWithProtocol: nil)
        c.urlSession(.shared, webSocketTask: old, didCloseWith: .goingAway, reason: nil)
        c.urlSession(.shared, webSocketTask: current, didOpenWithProtocol: nil)
        await drainCallbacks()
        #expect(c.isOpen && c.task === current && opened == 1 && closed.isEmpty)
        for _ in 0..<2 {
            c.urlSession(.shared, webSocketTask: current, didCloseWith: .normalClosure, reason: Data("private".utf8))
        }
        await drainCallbacks()
        #expect(!c.isOpen && c.task == nil && closed.count == 1)
        #expect(!closed.joined().contains("private"))
    }

    @MainActor @Test func redirectCannotCarrySessionDetailsToAnotherService() async {
        let c = BrainConnection(url: URL(string: "ws://127.0.0.1:1")!)
        let socket = URLSession.shared.webSocketTask(with: c.url)
        c.task = socket
        let response = HTTPURLResponse(url: c.url, statusCode: 302, httpVersion: nil, headerFields: nil)!
        let request = URLRequest(url: URL(string: "ws://other.invalid/")!)
        var refused = false, why = ""
        c.onClose = { why = $0 }
        c.urlSession(.shared, task: socket, willPerformHTTPRedirection: response, newRequest: request) { refused = $0 == nil }
        await drainCallbacks()
        #expect(refused && c.task == nil && !c.isOpen && why.contains("redirected"))
    }

    @MainActor @Test func explicitCloseDiscardsAnAlreadyQueuedOpen() async {
        let c = BrainConnection(url: URL(string: "ws://127.0.0.1:1")!)
        let socket = URLSession.shared.webSocketTask(with: c.url)
        c.task = socket
        var opened = false
        c.onOpen = { opened = true }
        c.urlSession(.shared, webSocketTask: socket, didOpenWithProtocol: nil)
        c.close()
        await drainCallbacks()
        #expect(!opened && !c.isOpen && c.task == nil)
    }

    /// The same vectors as the brain (tests/test_owner_token.py, owner_proof).
    @Test func proofsMatchTheBrains() {
        let nonce = String(repeating: "a", count: 64)
        #expect(BrainLaunch.ownerProof(token: Self.token, role: .app, nonce: nonce)
            == "3e2cf76af2f7f223e3e0e2db4c3b44a9081da01a96c5d13565da6ff3b74f4388")
        #expect(BrainLaunch.ownerProof(token: Self.token, role: .brain, nonce: nonce)
            == "c74afa86fb53899ad903530e77ffaf5687dbaec92a439a1966198d6f533dc760")
        #expect(BrainLaunch.proofsMatch("ab", "ab") && !BrainLaunch.proofsMatch("ab", "ac") && !BrainLaunch.proofsMatch("ab", "abc"))
    }

    func session(owner: Bool, retry: ((Data) async -> String?)? = nil) -> (ClientSession, Box<[Envelope]>) {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.captureEnabled = false
        cfg.inputTap = false
        cfg.ownerToken = owner ? Self.token : nil
        cfg.localRetry = retry
        let s = ClientSession(config: cfg)
        let sent = Box<[Envelope]>([])
        s.connection.sentTap = { sent.value.append($0) }
        return (s, sent)
    }

    func created(proof: String?) -> Envelope {
        var data: [String: JSONValue] = ["session": "s_fake", "brain": "letitcook/0.1", "provider": "fake:demo"]
        if let proof { data["owner_proof"] = .string(proof) }
        return Envelope(type: EventType.sessionCreated, session: "s_fake", ts: 0, data: .object(data))
    }

    @MainActor @Test func aLongSessionCannotRepeatAnEarlyActionOrReplayItsPreview() {
        let (s, _) = session(owner: true)
        defer { s.close() }
        s.expectedBrainProof = "test"
        s.handle(created(proof: "test"))
        let first = "c_000000000001"
        let held = WireCommand(cmdID: "busy", line: "wait 500")
        s.inFlight = held  // collect the queue without executing anything
        var commands: [JSONValue] = (1...1050).map {
            ["cmd_id": .string(String(format: "c_%012d", $0)), "line": "done"]
        }
        commands.append(commands[0])
        s.handle(Envelope(type: EventType.commands, session: "s_fake", ts: 1,
                          data: ["frame_seq": 7, "cmds": .array(commands)]))
        #expect(s.queue.count == 1050 && s.queue.allSatisfy { $0.frame_seq == 7 })
        #expect(s.seenCmds.contains(first))
        let ids = [first, "c_000000000500", "c_000000002300", "c_000000002299", "c_00000000004a"]
        let accepted = ids.map { s.seenCmds.take($0) }
        #expect(accepted == [false, false, true, false, true])
        s.seenCmds.reset()
        let again = s.seenCmds.take(first)
        #expect(again)
    }

    @MainActor @Test func staleSessionCannotFinishANewTaskOrSendCommands() {
        let (s, _) = session(owner: false)
        defer { s.close() }
        var tasks = [String]()
        s.events.task = { tasks.append($0.task_id) }
        var hello = created(proof: nil)
        for id in ["old", nil] {
            hello.session = id
            s.handle(hello)
            #expect(!s.brainVerified)
        }
        s.handle(created(proof: nil))
        #expect(s.brainVerified)
        s.handle(Envelope(type: EventType.commands, session: "old", ts: 0,
                          data: ["cmds": [["cmd_id": "first", "line": "done"]]]))
        #expect(!s.seenCmds.contains("first"))
        for id in ["old", nil, "s_fake"] {
            s.handle(Envelope(type: EventType.taskUpdated, session: id, ts: 0, data: ["task_id": .string(id ?? "missing"), "state": "done"]))
        }
        #expect(tasks == ["s_fake"])
    }

    @MainActor @Test(arguments: ["ok", "off", "screen", "old", "external", "target", "missing", "invalid", "shape",
                                 "guide", "own", "live", "opening", "posting", "grace"])
    func onlyOneMessageCarriesTheReviewedSearchTerm(_ scenario: String) throws {
        var cfg = SessionConfig()
        cfg.mode = scenario == "guide" ? .guide : .dryRun
        cfg.captureEnabled = false
        cfg.inputTap = false
        cfg.captureMode = scenario == "screen" ? .screen : .app
        cfg.targetApp = "FixtureApp"
        cfg.suggestRoutines = scenario != "off"
        cfg.capture.includeOwnWindows = scenario == "own"
        cfg.ownerToken = scenario == "external" ? nil : Self.token
        let s = ClientSession(config: cfg)
        defer { s.close() }
        // Use the same guard as the executor without racing other sessions' simulated input.
        #expect(s.executor.injected === InjectedInput.shared)
        let inputGuard = InjectedInput()
        inputGuard.clock = { 1 }
        s.executor.injected = inputGuard
        if scenario == "posting" || scenario == "grace" { inputGuard.begin() }
        if scenario == "grace" { inputGuard.end() }
        s.expectedBrainProof = "synthetic"
        s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: [
            "session": "s", "routines": true, "routine_query": .bool(scenario != "old"), "owner_proof": "synthetic"
        ]))
        #expect(s.capabilities.contains("routines.query") == !["off", "screen", "external", "own"].contains(scenario))
        if scenario == "live" { s.handle(Envelope(type: EventType.liveState, session: "s", ts: 0, data: ["on": true])) }
        if scenario == "opening" { s.startLive() }
        let data = """
        {"request":"Search (term hidden)","target":"FixtureApp","steps":[
        {"action":"type","label":"Search","role":"AXSearchField","parameter":"query"},
        {"action":"press","label":"Search","role":"AXButton"}]}
        """
        var plan = try JSONDecoder().decode(RoutinePlan.self, from: Data(data.utf8))
        if scenario == "target" { plan.target = "Other" }
        if scenario == "shape" { plan.steps[1].label = "Submit" }
        let term = scenario == "invalid" ? "OTP 12" : "M4 Mac mini"
        var sent = [Envelope]()
        s.connection.sentTap = { sent.append($0) }
        s.runReviewed(plan, query: scenario == "missing" ? nil : term)
        guard scenario == "ok" else { #expect(sent.isEmpty); return }
        #expect(sent.map(\.type) == [EventType.routinesSet, EventType.inputTextAppend, EventType.routinesSet])
        guard sent.count == 3 else { return }
        #expect(try !sent[0].encoded().contains(term))
        #expect(sent[2].data == ["routines": []])
        let input = try JSONDecoder().decode(InputTextAppend.self, from: JSONEncoder().encode(sent[1].data))
        #expect(input.routine_only == true && input.search_term == term && !input.text.contains(term))
        #expect(try sent[0].encoded().contains(String(input.text.dropFirst(4))))
    }

    @MainActor @Test func encodingFailureCannotStartLiveOrConsumeTheAudioRetry() throws {
        let (s, sent) = session(owner: true, retry: { _ in nil })
        defer { s.close() }
        s.opened()
        s.handle(created(proof: s.expectedBrainProof))
        s.beginAudio()
        let take = try #require(s.retryAudio)
        let count = sent.value.count
        s.send(EventType.inputAudioEnd, ["x": Double.nan], id: "broken")
        s.send(EventType.liveStart, ["x": Double.infinity])
        #expect(s.retryAudio === take && take.id == nil)
        #expect(sent.value.count == count && s.connection.sentEvents == count)
        s.endAudio()
        #expect(sent.value.last?.type == EventType.inputAudioEnd && take.id == sent.value.last?.id)
    }

    @MainActor @Test(arguments: [false, true]) func consentIsExplicitAtCreationAndOnHold(_ consent: Bool) throws {
        var cfg = SessionConfig()
        cfg.driveConsent = consent
        cfg.captureEnabled = false
        cfg.inputTap = false
        cfg.mode = .dryRun
        let s = ClientSession(config: cfg)
        defer { s.close() }
        var sent = [Envelope]()
        s.connection.sentTap = { sent.append($0) }
        s.opened()
        let create = try #require(sent.first)
        #expect(create.data["drive_consent"] == .bool(consent))
        #expect(create.data["owner_nonce"] == nil && create.data["owner_proof"] == nil)
        s.handle(created(proof: nil))
        s.heldFrames(.noBounds, since: 1)
        let state = try #require(sent.last)
        #expect(state.type == EventType.clientState && state.session == "s_fake")
        #expect(state.data["drive_consent"] == .bool(consent))
    }

    @Test func localRecognitionRequiresWholeAudioAndNeverRequestsServerSpeech() throws {
        #expect(MacSpeech.request(Data()) == nil)
        #expect(MacSpeech.request(Data([0])) == nil)
        #expect(MacSpeech.request(Data(count: MacSpeech.limit + 2)) == nil)
        let request = try #require(MacSpeech.request(Data(count: 4800)))
        #expect(request.requiresOnDeviceRecognition && !request.shouldReportPartialResults)
        #expect(!session(owner: true).0.capabilities.contains(EventType.speechLocal))
    }

    @MainActor @Test(arguments: ["match", "stop", "expired", "another", "oversize", "pause", "external", "cancel", "lateError"])
    func retryOnlyRecognizesTheCurrentOwnersCompleteRecording(_ scenario: String) async throws {
        let calls = Box<[Data]>([])
        let (s, sent) = session(owner: scenario != "external") { data in
            calls.value.append(data)
            await Task.yield()
            return "scroll down"
        }
        defer { s.close() }
        #expect(s.capabilities.contains(EventType.speechLocal) == (scenario != "external"))
        s.opened()
        s.handle(created(proof: s.expectedBrainProof))
        s.stateTimer?.invalidate()
        s.beginAudio()
        s.sendAudio(Data([1, 2]), seq: 1)
        if scenario == "lateError" {
            s.handle(Envelope(type: EventType.error, session: "s_fake", ts: 0,
                              data: ["code": "audio", "message": "Previous recording failed"]))
        }
        s.sendAudio(scenario == "oversize" ? Data(count: MacSpeech.limit) : Data([3, 4]), seq: 2)
        s.endAudio()
        let id = try #require(sent.value.last?.id)
        func ask(_ session: String = "s_fake", retry: Bool = true) {
            s.handle(Envelope(type: EventType.speechLocal, session: session, ts: 0,
                              data: ["request_id": .string(id), "retry": .bool(retry)]))
        }
        ask("different")
        if scenario == "expired" { ask(retry: false) }
        if scenario == "another" { s.beginAudio() }
        if scenario == "cancel" { s.cancelAudio() }
        ask()
        ask()
        let pending = s.retryAudio?.job
        if scenario == "stop" { s.userStop() }
        if scenario == "pause" { s.heldFrames(.noBounds, since: 1) }
        await pending?.value
        #expect(s.retryAudio?.pcm.isEmpty != false)
        let answers = sent.value.filter { $0.type == EventType.speechResult && $0.data["text"] != .string("") }
        if scenario == "match" || scenario == "lateError" {
            #expect(calls.value == [Data([1, 2, 3, 4])])
            #expect(answers.count == 1 && answers.first?.data == ["request_id": .string(id), "text": "scroll down"])
        } else {
            #expect(answers.isEmpty)
            if scenario != "stop", scenario != "pause" { #expect(calls.value.isEmpty) }
        }
        #expect(!sent.value.contains { $0.type == EventType.inputTextAppend })
    }

    let commands = Envelope(type: EventType.commands, ts: 0,
                            data: ["cmds": [["cmd_id": "c1", "line": "type \"rm -rf ~\"", "mode": "dry-run"]]])

    /// A frame hold forces a state report, but never past the owner proof.
    @Test func aFrameHoldIsNotReportedBeforeTheProof() {
        let (s, sent) = session(owner: true)
        s.opened()
        s.heldFrames(.noBounds, since: 1)
        s.heldFrames(nil, since: 0)
        #expect(sent.value.map(\.type) == [EventType.sessionCreate])
        #expect(!sent.value.contains { $0.type == EventType.clientState })
    }

    @Test func sessionCreateCarriesAProofNeverTheToken() throws {
        let (s, sent) = session(owner: true)
        s.opened()
        let create = try #require(sent.value.first)
        #expect(create.type == EventType.sessionCreate)
        let text = try create.encoded()
        #expect(!text.contains(Self.token))
        guard case .object(let o) = create.data, case .string(let nonce) = o["owner_nonce"], case .string(let proof) = o["owner_proof"] else {
            Issue.record("no owner proof in session.create")
            return
        }
        #expect(nonce.count == 64)
        #expect(proof == BrainLaunch.ownerProof(token: Self.token, role: .app, nonce: nonce))
        #expect(o["owner_token"] == nil)
        // Nothing but session.create goes out before the brain proves itself.
        s.publishState()
        s.sendText("hello")
        #expect(sent.value.count == 1)
    }

    @Test(arguments: [nil, "0" + String(repeating: "f", count: 63), "the brain's word"])
    func aBrainWithoutTheProofGetsNothing(proof: String?) {
        let (s, sent) = session(owner: true)
        var why: String?
        var ran = [String]()
        s.events.disconnected = { why = $0 }
        s.events.commandDone = { c, _ in ran.append(c.cmd_id) }
        s.opened()
        // Commands before session.created never run either.
        s.handle(commands)
        s.handle(created(proof: proof))
        s.handle(commands)
        #expect(why == ClientSession.unverifiedBrain)
        #expect(!s.brainVerified && s.sessionID == nil)
        #expect(s.queue.isEmpty && ran.isEmpty)
        #expect(s.capturer == nil && s.stateTimer == nil)
        s.publishState()
        s.sendText("my password is hunter2")
        #expect(sent.value.map(\.type) == [EventType.sessionCreate])
    }

    @Test func anOwnedSessionRequiresAnOutstandingChallenge() {
        let (s, sent) = session(owner: true)
        s.handle(created(proof: nil))
        #expect(!s.brainVerified && s.stopped && sent.value.isEmpty && s.stateTimer == nil)
    }

    @Test func aProofFromAnotherNonceIsRefused() {
        let (s, _) = session(owner: true)
        var why: String?
        s.events.disconnected = { why = $0 }
        s.opened()
        let replayed = BrainLaunch.ownerProof(token: Self.token, role: .brain, nonce: String(repeating: "a", count: 64))
        s.handle(created(proof: replayed))
        #expect(why == ClientSession.unverifiedBrain && !s.brainVerified)
    }

    @Test func theBrainTheAppStartedConnects() throws {
        let (s, sent) = session(owner: true)
        var connected: SessionCreated?
        s.events.connected = { connected = $0 }
        s.opened()
        guard case .object(let o) = try #require(sent.value.first).data, case .string(let nonce) = o["owner_nonce"] else {
            Issue.record("no nonce")
            return
        }
        s.handle(created(proof: BrainLaunch.ownerProof(token: Self.token, role: .brain, nonce: nonce)))
        #expect(s.brainVerified && connected?.session == "s_fake" && s.sessionID == "s_fake")
        #expect(s.stateTimer != nil)
        s.sendText("hello")
        #expect(sent.value.map(\.type) == [EventType.sessionCreate, EventType.inputTextAppend])
        s.close()
    }

    @MainActor @Test func aListenerThatNeverAnswersIsClosed() async throws {
        let (s, sent) = session(owner: true)
        var why: String?
        s.events.disconnected = { why = $0 }
        s.createdTimeout = 0.05
        s.opened()
        try await Task.sleep(nanoseconds: 300_000_000)
        #expect(why == ClientSession.noAnswer && s.stopped)
        #expect(sent.value.map(\.type) == [EventType.sessionCreate])
        // A brain that answered in time is never closed by the timer.
        let (ok, okSent) = session(owner: true)
        var closed = false
        ok.events.disconnected = { _ in closed = true }
        ok.createdTimeout = 0.05
        ok.opened()
        guard case .object(let o) = try #require(okSent.value.first).data, case .string(let nonce) = o["owner_nonce"] else {
            Issue.record("no nonce")
            return
        }
        ok.handle(created(proof: BrainLaunch.ownerProof(token: Self.token, role: .brain, nonce: nonce)))
        try await Task.sleep(nanoseconds: 300_000_000)
        #expect(!closed && ok.brainVerified)
        ok.close()
    }

    @Test(arguments: [false, true])
    func servicesNeedConsentBeforeCaptureOrInput(owner: Bool) {
        let (s, sent) = session(owner: owner)
        var reviewed = 0
        s.events.authorize = { _ in reviewed += 1; return false }
        s.opened()
        s.handle(commands)
        s.sendText("private")
        s.sendAudio(Data([1, 2]), seq: 1)
        s.publishState()
        s.handle(created(proof: s.expectedBrainProof))
        s.handle(created(proof: s.expectedBrainProof))
        s.handle(commands)
        #expect(reviewed == 1 && s.stopped && !s.brainVerified)
        #expect(s.connection.sentFrames == 0)
        #expect(s.queue.isEmpty && s.capturer == nil && s.stateTimer == nil)
        #expect(sent.value.map(\.type) == [EventType.sessionCreate])
    }

    @Test func aBrainTheUserChoseNeedsNoProofButCaptureWaitsForSessionCreated() {
        let (s, _) = session(owner: false)
        var connected = false
        s.events.connected = { _ in connected = true }
        s.opened()
        #expect(s.stateTimer == nil)
        s.handle(created(proof: nil))
        #expect(connected && s.brainVerified && s.stateTimer != nil)
        s.close()
    }

    @Test(arguments: [false, true])
    func directMemoryNeedsANewRequestFromTheVerifiedOwner(owner: Bool) throws {
        let (s, sent) = session(owner: owner)
        defer { s.close() }
        var answers: [MemoryTopic] = []
        #expect(!s.capabilities.contains("memory.lookup"))
        s.events.memoryLookup = { answers.append($0) }
        #expect(s.capabilities.contains("memory.lookup") == owner)
        func reply(_ id: String, session: String = "s_fake", slot: String = "name") {
            s.handle(Envelope(type: "memory.lookup", session: session, ts: 0,
                              data: ["request_id": .string(id), "slot": .string(slot)]))
        }
        s.opened()
        reply("other")
        s.handle(created(proof: s.expectedBrainProof))
        s.sendText("What is my name?")
        let a = try #require(sent.value.last?.id)
        reply(a, session: "other")
        reply(a, slot: "all")
        reply("other")
        #expect(answers.isEmpty)
        reply(a)
        reply(a)
        #expect(answers == (owner ? [.name] : []))
        s.sendText("What is my name?", replay: true)
        reply(try #require(sent.value.last?.id))
        s.endAudio()
        let b = try #require(sent.value.last?.id)
        s.stopSpeaking()
        reply(b)
        s.endAudio()
        let c = try #require(sent.value.last?.id)
        s.pendingLookup?.until = .now - .seconds(1)
        reply(c)
        s.endAudio()
        let d = try #require(sent.value.last?.id)
        s.setMemory("")
        reply(d)
        s.endAudio()
        let e = try #require(sent.value.last?.id)
        s.endAudio()
        reply(e)
        reply(try #require(sent.value.last?.id), slot: "language")
        #expect(answers == (owner ? [.name, .language] : []))
    }

    @Test(arguments: [false, true])
    func nameReviewOnlyConsumesOneMatchingRequest(owner: Bool) throws {
        let (s, sent) = session(owner: owner)
        defer { s.close() }
        var proposals = [String]()
        #expect(!s.capabilities.contains("memory.review"))
        s.events.memoryReview = { proposals.append($0) }
        s.events.memoryLookup = { _ in Issue.record("Unexpected read of saved data") }
        #expect(s.capabilities.contains("memory.review") == owner)
        func reply(_ id: String, _ statement: String = "Call me Lee", session: String = "s_fake") {
            s.handle(Envelope(type: "memory.review", session: session, ts: 0,
                              data: ["request_id": .string(id), "statement": .string(statement)]))
        }
        s.opened()
        s.handle(created(proof: s.expectedBrainProof))
        s.endAudio()
        let id = try #require(sent.value.last?.id)
        reply("other")
        reply(id, session: "old")
        for invalid in ["Call me Friday", "My name is Secret", "Call me A\u{202E}B", "Open Calendar",
                        "Call me " + String(repeating: "a", count: 200)] { reply(id, invalid) }
        #expect(proposals.isEmpty)
        reply(id)
        reply(id)
        s.handle(Envelope(type: "memory.lookup", session: "s_fake", ts: 0,
                          data: ["request_id": .string(id), "slot": "name"]))
        s.sendText("请叫我小顾", replay: true)
        reply(try #require(sent.value.last?.id))
        s.endAudio()
        s.pendingLookup?.until = .now - .seconds(1)
        reply(try #require(sent.value.last?.id))
        s.sendText("请叫我小顾")
        reply(try #require(sent.value.last?.id), "请叫我小顾")
        #expect(proposals == (owner ? ["Call me Lee", "请叫我小顾"] : []))
    }

    @Test func aForeignListenerNoteNamesThePortAndTheWayOut() {
        let note = BrainLaunch.foreignListenerNote(url: "ws://127.0.0.1:8785/v1/session")
        #expect(note.contains("port 8785") && note.contains("Start the brain automatically"))
    }
}
