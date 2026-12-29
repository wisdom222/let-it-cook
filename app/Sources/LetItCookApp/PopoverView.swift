import LetItCookClient
import LetItCookCore
import SwiftUI

/// Menu-bar popover: ask, pick a mode, watch the steps. Width 360.
struct PopoverView: View {
    @ObservedObject var state: AppState
    var openSettings: () -> Void = {}
    var openHistory: () -> Void = {}
    /// The tallest the box may be on the screen it opens on
    /// (`CommandBox.maxHeight`); nil for previews and `--shot` renders.
    var maximumHeight: CGFloat?
    @ViewState private var activityHeight: CGFloat = 0
    @FocusState var askFocused: Bool
    private static let prompt = "Ask Let it Cook to do something"
    private static let question = "Ask about this text"

    /// Focus the request in the window being presented. Off-screen layout should never take the keyboard.
    @MainActor static func focusRequest(in window: NSWindow) {
        guard let root = window.contentView else { return }
        root.layoutSubtreeIfNeeded()
        func find(_ view: NSView) -> NSTextField? {
            if view.isHidden { return nil }
            if let field = view as? NSTextField, field.isEditable, field.isEnabled,
               let hint = field.placeholderString ?? field.placeholderAttributedString?.string,
               hint == prompt || hint == question { return field }
            return view.subviews.lazy.compactMap { find($0) }.first
        }
        if let field = find(root), field.currentEditor() == nil { window.makeFirstResponder(field) }
    }

    /// The controller for the popover or the floating window. AppKit places
    /// the popover from the view's size when the controller is attached, so
    /// the measured size is set first: a size that changed after placing
    /// pushed the box past the screen edge or under the menu bar (#854, #1007).
    func makeController() -> NSHostingController<PopoverView> {
        let host = NSHostingController(rootView: self)
        host.sizingOptions = [.preferredContentSize]
        host.view.setFrameSize(host.preferredContentSize)
        return host
    }

    var body: some View {
        VStack(spacing: 0) {
            header.padding(.horizontal, 14).padding(.top, 12).padding(.bottom, 10)
            if let note = state.brainNote, state.status != .connected {
                brainProblem(note).padding(.horizontal, 14).padding(.bottom, 10)
            }
            if state.status == .connected {
                sending.padding(.horizontal, 14).padding(.bottom, 10)
            }
            if let offer = state.modelOffer {
                modelOffer(offer).padding(.horizontal, 14).padding(.bottom, 10)
            }
            if let quote = state.quote {
                selectionEditor(quote).padding(.horizontal, 14).padding(.bottom, 12)
            } else {
                askField.padding(.horizontal, 14)
                if state.sharingPaused {
                    Text(sharingHint).font(T.callout).foregroundStyle(P.ink2)
                        .frame(maxWidth: .infinity, alignment: .leading).fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 14).padding(.top, 6)
                } else if state.draft.isEmpty {
                    talkHint.padding(.horizontal, 14).padding(.top, 6)
                } else {
                    Text("Return to submit · Option-Return for a new line")
                        .font(T.caption).foregroundStyle(P.ink2)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 14).padding(.top, 6)
                }
                if let note = state.talkMovedNote ?? state.shortcutNote {
                    shortcutNotice(note, dismissable: state.talkMovedNote != nil).padding(.horizontal, 14).padding(.top, 6)
                }
                if let note = state.updateNote {
                    updateNotice(note).padding(.horizontal, 14).padding(.top, 6)
                }
                mode.padding(.horizontal, 14).padding(.top, 10).padding(.bottom, 12)
            }
            if state.quote == nil || state.answerIsProblem { activityArea }
            Divider().overlay(P.hairline)
            footer.padding(.horizontal, 14).padding(.vertical, 9)
        }
        .confirmationDialog("Send this query to a search service?", isPresented: $state.web.confirming,
                            presenting: state.web.prompt) { request in
            if request.followUp {
                Button("One more OpenAI search · paid API") { state.search(request) }
            } else {
                Button("Wikipedia") { state.search(request) }
                if state.keyIsSaved("OPENAI_API_KEY"), let web = WebLookup(.web, query: request.query) {
                    Button("OpenAI Web Search · paid API") { state.search(web) }
                }
            }
            Button("Cancel", role: .cancel) { state.web.prompt = nil }
        } message: { request in
            Text("Only these words will be sent for search.\n\n\(request.query)")
        }
        .frame(width: 360)
        .frame(maxHeight: maximumHeight)
        .fixedSize(horizontal: false, vertical: true)
        .background(P.surface.opacity(Theme.Accessibility.reduceTransparency ? 1 : 0))
    }

    private func submit() {
        guard state.quote == nil, BuddyModel.liveInjectedReason() == nil else { return }
        let text = state.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard text.lowercased().hasPrefix("/search") else { state.ask(text); return }
        state.discardMemoryCard()
        let suffix = text.dropFirst(7)
        guard suffix.first?.isWhitespace == true, let q = WebLookup(.wikipedia, query: String(suffix)) else {
            state.showProblem("Enter /search followed by up to 256 characters. Leave out passwords and keys.")
            return
        }
        state.web.clear()
        state.web.prompt = q
    }

    // Keep the controls in place when the answer, steps and Recent need to scroll.
    @ViewBuilder private var activityArea: some View {
        if maximumHeight != nil {
            ScrollView {
                activity.onGeometryChange(for: CGFloat.self, of: { $0.size.height }) { activityHeight = $0 }
            }
            .id(state.answerKind == .live ? state.answer : nil)
            .frame(idealHeight: activityHeight, maxHeight: activityHeight)
            .scrollBounceBehavior(.basedOnSize)
        } else { activity }
    }

    private var activity: some View {
        VStack(spacing: 0) {
            if let lookup = state.web.lookup {
                Divider().overlay(P.hairline)
                VStack(alignment: .leading, spacing: 8) {
                    SectionHeader(text: lookup.service.rawValue, trailing: AnyView(
                        Button(state.web.task != nil ? "Cancel" : "Dismiss") { state.web.clear() }.buttonStyle(LinkButton())))
                    Text(verbatim: lookup.query).font(T.headline).foregroundStyle(P.ink).fixedSize(horizontal: false, vertical: true)
                    ForEach(Array(state.web.reports.enumerated()), id: \.offset) { i, report in
                        if i > 0 { SectionHeader(text: "Second search") }
                        SearchReport(report: report)
                    }
                    if state.web.failed {
                        Text("No usable sources returned. Check the service or try a different query.").font(T.callout).foregroundStyle(P.ink2)
                    } else if state.web.task != nil {
                        ProgressView("Looking up sources…").controlSize(.small)
                    } else if let next = state.web.reports.last?.next {
                        Button("Check again with OpenAI · paid API…") { state.web.prompt = next }.buttonStyle(LinkButton(color: P.canopy))
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading).padding(14)
            }
            if let a = state.answer {
                Divider().overlay(P.hairline)
                answerCard(a).padding(14)
            }
            if let t = state.current {
                Divider().overlay(P.hairline)
                now(t).padding(14)
            }
            Divider().overlay(P.hairline)
            recent.padding(14)
        }
    }

    var statusText: (String, Color) {
        switch state.status {
        case .off: return ("Not connected", P.ink3)
        case .connecting: return ("Connecting", P.hold)
        case .unreachable: return ("Not reachable", P.cutaway)
        case .connected:
            let s = state.menuBarActivity.displayLabel
            return s == .idle ? ("Ready", P.landed) : (s.word, s.dot)
        }
    }

    var sharingHint: String {
        if state.captureMode == .screen { return "Sharing is off. Resume to share the display under your pointer." }
        guard let app = state.sharedApp else { return "Sharing is off. Pick an app in Settings → Privacy." }
        return "Sharing is off. Resume to share only \(app)."
    }

    /// Why the brain is not there, in plain words, with a retry.
    func brainProblem(_ note: String) -> some View {
        let failed: Bool = { if case .unreachable = state.status { return true }; return false }()
        return HStack(alignment: .top, spacing: 8) {
            if failed {
                Image(systemName: "exclamationmark.triangle.fill").font(.system(size: 11)).foregroundStyle(P.cutaway)
            } else {
                ProgressView().controlSize(.mini)
            }
            Text(note).font(T.callout).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            Spacer(minLength: 0)
            if failed { Button("Retry") { state.connect() }.buttonStyle(LinkButton()) }
        }
        .accessibilityElement(children: .combine)
    }

    /// The selected model cannot do real work (the Demo model, or no key):
    /// say so plainly and offer one click to a model that can.
    func modelOffer(_ offer: ModelChoice.Offer) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill").font(.system(size: 11)).foregroundStyle(P.hold)
                Text(offer.note).font(T.callout).foregroundStyle(P.ink).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .accessibilityElement(children: .combine)
            HStack(spacing: 10) {
                Button(offer.title) { if !state.acceptModelOffer() { openSettings() } }.buttonStyle(PrimaryButton())
                if offer.provider != nil {
                    Button("Other models") { openSettings() }.buttonStyle(LinkButton())
                }
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surfaceSunken))
        .overlay(RoundedRectangle(cornerRadius: Theme.Radius.card).stroke(P.hold.opacity(0.6), lineWidth: 1))
        .onAppear { if state.chatgptSignIn == .unchecked { state.checkChatGPTPlan() } }
    }

    /// What streams, and to whom, while connected.
    var sending: some View {
        HStack(spacing: 6) {
            Circle().fill(P.canopy).frame(width: 6, height: 6)
            Text(state.sendingText).font(T.callout).foregroundStyle(P.ink2).lineLimit(2)
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .combine)
    }

    var header: some View {
        HStack(spacing: 8) {
            CookMark(size: 16)
            Text("Let it Cook").font(T.headline).foregroundStyle(P.ink)
            Spacer()
            if state.sharingPaused {
                Button("Resume sharing") { state.reconnect() }.buttonStyle(LinkButton(color: P.canopy))
                    .help("Reconnect and share with the current privacy settings")
            } else {
                HStack(spacing: 5) {
                    Circle().fill(statusText.1).frame(width: 6, height: 6)
                    Text(statusText.0).font(T.caption).foregroundStyle(P.ink2)
                }
                .accessibilityElement(children: .combine)
            }
            Button(action: openSettings) {
                Image(systemName: "gearshape").font(.system(size: 13)).foregroundStyle(P.ink2).frame(width: 24, height: 24)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Settings")
        }
    }

    private func selectionEditor(_ quote: SelectedText) -> some View {
        let problem = state.selectionProblem
        let disabled = state.draft.isEmpty || problem != nil
        let scope = state.notesRecipient.map { "Ask sends only these two fields to \($0) for a read-only answer." }
            ?? "Both fields stay on this Mac for a read-only answer."
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("From \(quote.source)").font(T.headline).foregroundStyle(P.ink).lineLimit(1)
                Spacer()
                if !quote.omitted {
                    Text("\(quote.text.unicodeScalars.count) / 2,000").font(T.mono)
                        .foregroundStyle(SelectedText.valid(quote.text) ? P.ink2 : P.cutaway)
                        .help("Counted in Unicode scalars. Some emoji count more than once.")
                }
                Button("Remove") { state.discardQuote() }.buttonStyle(LinkButton())
                    .accessibilityLabel("Remove selection and question")
            }
            if !quote.omitted {
                TextEditor(text: Binding(get: { quote.text }, set: { state.quote?.text = $0 }))
                    .font(T.body).foregroundStyle(P.ink).scrollContentBackground(.hidden)
                    .frame(height: 112).padding(7)
                    .background(P.surfaceSunken, in: RoundedRectangle(cornerRadius: Theme.Radius.field))
                    .accessibilityLabel("Edit selected text before sending").autocorrectionDisabled()
                HStack {
                    TextField(Self.question, text: $state.draft, axis: .vertical)
                        .lineLimit(1...3).focused($askFocused).onSubmit { state.submitSelection() }
                    Button("Ask") { state.submitSelection() }.buttonStyle(PrimaryButton())
                        .disabled(disabled).opacity(disabled ? 0.5 : 1)
                }.controlSize(.large)
            }
            Text(verbatim: problem ?? scope)
                .font(T.callout).foregroundStyle(problem == nil ? P.ink2 : P.cutaway)
                .fixedSize(horizontal: false, vertical: true)
        }
        .privacySensitive()
    }

    var askField: some View {
        HStack(spacing: 8) {
            Button { state.listening ? state.stopListening() : state.startListening() } label: {
                ZStack {
                    Circle().fill(state.listening ? P.canopy : Color.clear)
                    Circle().stroke(state.listening ? Color.clear : P.canopy, lineWidth: 1.2)
                    Image(systemName: "mic.fill").font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(state.listening ? .white : P.canopy)
                }
                .frame(width: 28, height: 28)
            }
            .buttonStyle(.plain)
            .disabled(state.sharingPaused)
            .accessibilityLabel(state.listening ? "Stop listening" : "Talk")
            .help(state.talkHint)
            TextField(Self.prompt, text: $state.draft, axis: .vertical)
                .textFieldStyle(.plain)
                .lineLimit(1...4)
                .font(T.body)
                .foregroundStyle(P.ink)
                .focused($askFocused)
                .onSubmit { submit() }
            Button {
                if !state.draft.hasPrefix("/search ") { state.draft = "/search " + state.draft }
                askFocused = true
            } label: {
                Image(systemName: "globe").foregroundStyle(P.ink2).frame(width: 24, height: 26)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Search the web")
            .help("Enter a query, then press Return to choose a service. Only the query is sent.")
        }
        .padding(.leading, 6)
        .padding(.trailing, 8)
        .padding(.vertical, 6)
        .frame(minHeight: 40)
        .background(RoundedRectangle(cornerRadius: Theme.Radius.field).fill(P.surfaceSunken))
        .overlay(RoundedRectangle(cornerRadius: Theme.Radius.field).stroke(askFocused ? P.canopy.opacity(0.6) : P.hairline, lineWidth: askFocused ? 1.5 : 0.5))
    }

    /// The talk shortcut, in words, right under the field (users asked for a
    /// shortcut that already existed), plus the instant commands.
    var talkHint: some View {
        HStack(spacing: 6) {
            if state.talkAvailable {
                Text("Hold").font(T.caption).foregroundStyle(P.ink2)
                Keycap(text: state.talkDisplay)
                Text("to talk from any app").font(T.caption).foregroundStyle(P.ink2)
            } else {
                Text(state.talkHint).font(T.caption).foregroundStyle(P.ink2)
            }
            Spacer(minLength: 4)
            Text("Instant: \u{201C}scroll down\u{201D}").font(T.caption).foregroundStyle(P.ink3).lineLimit(1)
                .help("Instant commands need no model: " + LetItCook.instantExamples.joined(separator: ", "))
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel(state.talkAvailable ? "Hold \(state.talkWords) to talk from any app" : state.talkHint)
    }

    /// Under the talk hint: the shortcut was changed for this Mac, or the
    /// chosen one is held by macOS or another app (also in Settings > Shortcuts).
    func shortcutNotice(_ note: String, dismissable: Bool) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: "keyboard").font(.system(size: 10)).foregroundStyle(P.hold)
            Text(note).font(T.caption).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if dismissable {
                Button("OK") { state.talkMovedNote = nil }.buttonStyle(LinkButton())
            } else {
                Button("Change") { openSettings() }.buttonStyle(LinkButton())
            }
        }
    }

    /// The opt-in daily check found a newer release: it only tells, the user downloads.
    func updateNotice(_ note: String) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: "arrow.down.circle").font(.system(size: 10)).foregroundStyle(P.sky)
            Text(note).font(T.caption).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            Button("Download…") { state.openUpdate() }.buttonStyle(LinkButton())
            Button("Later") { state.updateNote = nil }.buttonStyle(LinkButton())
        }
        .accessibilityElement(children: .contain)
    }

    /// Live: always-on voice + screen session (README: Live mode).
    var liveToggle: some View {
        HStack(spacing: 8) {
            Circle().fill(state.live ? P.canopy : P.ink3).frame(width: 6, height: 6)
            VStack(alignment: .leading, spacing: 1) {
                Text("Live").font(T.label).foregroundStyle(P.ink)
                Text(state.live ? (state.liveDetail ?? "Listening and watching") : "Talk while it watches and acts")
                    .font(T.caption).foregroundStyle(P.ink2).lineLimit(1)
            }
            Spacer()
            if state.latestLiveReply != nil {
                Button("Read latest") { state.readLatestLiveReply() }.buttonStyle(LinkButton())
                    .help("Read the latest complete Live reply. It stays here until you dismiss it or disconnect.")
            }
            Toggle("", isOn: Binding(get: { state.live }, set: { state.setLive($0) }))
                .toggleStyle(.switch).controlSize(.small).labelsHidden()
                .accessibilityLabel("Live mode")
        }
    }

    var mode: some View {
        VStack(alignment: .leading, spacing: 7) {
            if !state.sharingPaused { liveToggle.padding(.bottom, 3) }
            ModeSegments(mode: $state.mode, driveAllowed: state.driveConsent)
            Text(BrainLaunch.provider(named: state.provider).scripted && state.mode != .guide
                 ? "The Demo model always runs as a dry run (or Guide): it plans and clicks nothing."
                 : state.mode.note).font(T.callout).foregroundStyle(P.ink2)
                .fixedSize(horizontal: false, vertical: true)
                .animation(Theme.Motion.snappy, value: state.mode)
        }
    }

    func answerCard(_ text: String) -> some View {
        let memory = state.answerKind == .memory
        let heading = memory ? "Memory" : state.answerKind == .live ? "Live reply" : state.answerIsProblem ? "What happened" : "Answer"
        let body = Text(verbatim: text).font(T.body).foregroundStyle(P.ink)
            .frame(maxWidth: .infinity, alignment: .leading)
        return VStack(alignment: .leading, spacing: 8) {
            SectionHeader(text: heading,
                          trailing: AnyView(Button("Dismiss") { state.dismissAnswer() }.buttonStyle(LinkButton())))
            if let review = state.nameReview {
                PreferenceField(state: state, scope: review.scope, review: review, text: text).id(review.id)
            } else if memory { body.privacySensitive() }
            else { body.fixedSize(horizontal: false, vertical: true).textSelection(.enabled) }
            HStack(spacing: 8) {
                if !memory { Button("Copy") { state.copyAnswer() }.buttonStyle(SecondaryButton()) }
                if state.answerKind == .reply {
                    Button("Insert") { state.insertAnswer() }.buttonStyle(SecondaryButton())
                        .help("Types the answer into the field you were in, through the safety checks, in the current mode.")
                }
                Spacer()
                if let note = state.answerNote { Text(note).font(T.caption).foregroundStyle(P.ink2) }
            }
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surfaceSunken))
    }

    func now(_ t: TaskRecord) -> some View {
        TimelineView(.periodic(from: .now, by: 0.25)) { ctx in
            VStack(alignment: .leading, spacing: 8) {
                SectionHeader(text: "Now")
                VStack(alignment: .leading, spacing: 0) {
                    HStack {
                        Text(t.title).font(T.headline).foregroundStyle(P.ink).lineLimit(1)
                        Spacer()
                        Text(elapsed(t.duration)).font(T.mono.monospacedDigit()).foregroundStyle(P.ink2)
                        Button { state.stop() } label: {
                            HStack(spacing: 4) {
                                RoundedRectangle(cornerRadius: 1.5).fill(P.cutaway).frame(width: 7, height: 7)
                                Text("Stop").font(T.label).foregroundStyle(P.ink)
                            }
                            .padding(.horizontal, 7).frame(height: 22)
                            .background(Capsule().fill(P.surface))
                            .overlay(Capsule().stroke(P.hairlineStrong, lineWidth: 0.5))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Stop task")
                    }
                    .padding(.bottom, 8)
                    ZStack(alignment: .topLeading) {
                        Rectangle().fill(P.hairlineStrong).frame(width: 1).padding(.leading, 7.5).padding(.vertical, 8)
                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(t.steps) { s in
                                stepRow(s, time: ctx.date.timeIntervalSinceReferenceDate)
                                    .transition(.move(edge: .top).combined(with: .opacity))
                            }
                        }
                    }
                }
                .padding(10)
                .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surfaceSunken))
                .animation(Theme.Motion.soft, value: t.steps)
            }
        }
    }

    func stepRow(_ s: Step, time: Double) -> some View {
        HStack(spacing: 8) {
            StepGlyph(status: s.status, time: time).background(Circle().fill(P.surfaceSunken))
            Text(s.text).font(s.status == .active || s.status == .waiting ? T.headline : T.body)
                .foregroundStyle(s.status == .todo ? P.ink3 : P.ink).lineLimit(1)
            Spacer()
            if s.status == .waiting {
                Text("in \(state.countdown) s").font(T.mono).foregroundStyle(P.hold)
            } else if s.totalMs > 0 {
                Text(String(format: "%.1f s", s.totalMs / 1000)).font(T.mono.monospacedDigit()).foregroundStyle(P.ink3)
            }
        }
        .frame(height: 24)
        .accessibilityElement(children: .combine)
        .accessibilityValue("\(s.status.rawValue), \(String(format: "%.1f", s.totalMs / 1000)) seconds")
    }

    var recent: some View {
        VStack(alignment: .leading, spacing: 6) {
            SectionHeader(text: "Recent", trailing: AnyView(Button("See all", action: openHistory).buttonStyle(LinkButton())))
            if state.recent.isEmpty {
                Text("Nothing yet. Ask for something above.").font(T.callout).foregroundStyle(P.ink2).frame(height: 26)
            }
            ForEach(state.recent) { t in
                HStack(spacing: 8) {
                    StepGlyph(status: t.status)
                    Text(t.title).font(T.body).foregroundStyle(P.ink).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    Text(t.summary).font(T.mono.monospacedDigit()).foregroundStyle(P.ink3).fixedSize()
                    Text(ago(t.started)).font(T.caption).foregroundStyle(P.ink3).frame(width: 34, alignment: .trailing)
                }
                .frame(height: 26)
                .accessibilityElement(children: .combine)
            }
        }
    }

    var footer: some View {
        HStack(spacing: 14) {
            Button("History", action: openHistory).buttonStyle(LinkButton())
            Button("Settings", action: openSettings).buttonStyle(LinkButton())
            Spacer()
            Button("Quit") { NSApp.terminate(nil) }.buttonStyle(LinkButton())
        }
    }

    func elapsed(_ s: Double) -> String { String(format: "%d:%02d", Int(s) / 60, Int(s) % 60) }

    func ago(_ d: Date) -> String {
        let s = Date().timeIntervalSince(d)
        if s < 3600 { return "\(max(1, Int(s / 60))) m" }
        if s < 86400 { return "\(Int(s / 3600)) h" }
        let f = DateFormatter()
        f.dateFormat = "EEE"
        return f.string(from: d)
    }
}

/// One approved request survives a move from the menu bar into a floating panel.
struct WebSearch {
    var prompt: WebLookup? { didSet { confirming = prompt != nil } }
    var confirming = false
    var lookup: WebLookup?
    var task: Task<Void, Never>?
    var reports = [WebLookup.Report]()
    var failed = false

    mutating func clear() {
        task?.cancel()
        self = WebSearch()
    }
}

extension AppState {
    @MainActor func search(_ request: WebLookup, send: @escaping (WebLookup) async throws -> WebLookup.Report = {
        try await $0.report(key: $0.service == .web ? KeychainStore.read(account: "OPENAI_API_KEY") : nil)
    }) {
        guard quote == nil, BuddyModel.liveInjectedReason() == nil, desktop?.check() != false,
              let prompt = web.prompt, web.task == nil, !web.failed,
              request.followUp ? prompt == request && web.reports.last?.next == request && web.reports.count == 1
                  : !prompt.followUp && prompt.query == request.query && web.lookup == nil else { return }
        web.prompt = nil
        web.lookup = request
        if !request.followUp { draft = "" }
        web.task = Task { [weak self] in
            guard !Task.isCancelled else { return }
            do {
                let report = try await send(request)
                guard !Task.isCancelled else { return }
                self?.web.reports.append(report)
            } catch {
                guard !Task.isCancelled else { return }
                self?.web.failed = true
            }
            self?.web.task = nil
        }
    }
}

struct SearchReport: View {
    let report: WebLookup.Report

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(report.text).font(T.body).tint(P.canopy).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            if !report.citations.isEmpty {
                Text("Compared with search excerpts only").font(T.caption).foregroundStyle(P.ink2)
                ForEach(Array(report.citations.enumerated()), id: \.offset) { n, source in
                    DisclosureGroup {
                        VStack(alignment: .leading, spacing: 5) {
                            Text("Answer").font(T.caption).foregroundStyle(P.ink2)
                            Text(verbatim: source.claim)
                            if let excerpt = source.excerpt {
                                Text("Search excerpt").font(T.caption).foregroundStyle(P.ink2)
                                Text(verbatim: excerpt)
                            }
                            Text(verbatim: source.url.absoluteString).font(T.caption).foregroundStyle(P.ink2)
                        }
                        .font(T.callout).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    } label: {
                        Text("\(n + 1) · \(source.url.host ?? "") · \(source.check.rawValue)").font(T.callout)
                            .foregroundStyle(source.check == .different ? P.canopy : P.ink)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }
}
