import LetItCookClient
import LetItCookCore
import SwiftUI

private extension ConnectionStatus {
    var presentation: (String, Color) {
        switch self {
        case .connected: ("Connected", P.landed)
        case .connecting: ("Connecting", P.hold)
        case .unreachable: ("Not reachable", P.cutaway)
        case .off: ("Not connected", P.ink3)
        }
    }
}

/// Build from fixed labels. Raw errors, logs, endpoint and model names never enter the preview.
struct Diagnostics {
    let text: String

    init(_ state: AppState, screen: Bool, accessibility: Bool, microphone: Bool) {
        let os = ProcessInfo.processInfo.operatingSystemVersion
        let session = state.session?.config
        let service = session.map { $0.ownerToken == nil ? "external" : "built-in" } ?? "no session"
        let mode = session?.mode ?? state.effectiveMode
        let capture = session?.captureMode ?? state.captureMode
        text = """
        Let it Cook \(LetItCook.version) · macOS \(os.majorVersion).\(os.minorVersion).\(os.patchVersion)
        \(state.status.presentation.0) · \(service)
        Input \(mode.rawValue) · Share \(capture.rawValue)
        Screen Recording \(screen ? "yes" : "no") · \(AXPermission.settings.name) \(accessibility ? "yes" : "no")
        Microphone \(microphone ? "yes" : "no")
        """
    }

    func copy(to board: PasteboardWriting, injected: String? = BuddyModel.liveInjectedReason()) -> Bool {
        injected == nil && board.write(text)
    }
}

/// A partial edit must never replace the active endpoint or change its sharing notice.
struct BrainDraft {
    var address, model: String?
    var pending: Bool { address != nil || model != nil }
    var error: String? {
        if let address, BrainLaunch.sessionURL(address) == nil { return "Enter a ws:// or wss:// service address." }
        if model?.rangeOfCharacter(from: .controlCharacters) != nil { return "Use a single-line model ID." }
        return nil
    }

    @discardableResult
    mutating func apply(_ state: AppState, injected: String? = BuddyModel.liveInjectedReason()) -> Bool {
        guard pending else { return true }
        guard error == nil, injected == nil else { return false }
        let url = address?.trimmingCharacters(in: .whitespacesAndNewlines) ?? state.brainURL
        let id = BrainLaunch.provider(named: state.provider).modelID(model ?? state.model)
        self = BrainDraft()
        if url != state.brainURL || id != state.model {
            state.brainURL = url
            state.model = id
            state.applyBrainSettings()
        }
        return true
    }
}

/// Settings: 700 x 520, sidebar + grouped forms.
struct SettingsView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case general = "General", voice = "Voice", models = "Models", safety = "Safety", shortcuts = "Shortcuts", privacy = "Privacy", about = "About"
        var id: String { rawValue }
        var icon: (String, Color) {
            switch self {
            case .general: return ("gearshape.fill", .gray)
            case .voice: return ("mic.fill", P.canopy)
            case .models: return ("cpu", P.sky)
            case .safety: return ("shield.fill", P.hold)
            case .shortcuts: return ("command", .gray)
            case .privacy: return ("lock.fill", P.landed)
            case .about: return ("info", .gray)
            }
        }
    }

    @ObservedObject var state: AppState
    @ViewState var pane: Pane? = .general
    @StateObject var mic = MicrophonePermission()
    @StateObject var perms = PermissionsModel()
    @StateObject var appNotes = AppNotesModel()
    @ViewState var brainDraft = BrainDraft()
    @ViewState var noteApp = ""
    @ViewState var noteText = ""
    /// The app whose notes Remove is about to delete (asks first).
    @ViewState var removeNotesApp: String?

    var body: some View {
        NavigationSplitView {
            List(Pane.allCases, selection: $pane) { p in
                Label {
                    Text(p.rawValue).font(T.body)
                } icon: {
                    Image(systemName: p.icon.0).font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 20, height: 20)
                        .background(RoundedRectangle(cornerRadius: 5).fill(p.icon.1.opacity(0.85)))
                }
                .tag(p)
            }
            .navigationSplitViewColumnWidth(170)
        } detail: {
            Group {
                switch pane ?? .general {
                case .general: general
                case .models: models
                case .safety: safety
                case .privacy: privacy
                case .shortcuts: shortcuts
                case .voice: voice
                case .about: about
                }
            }
            .formStyle(.grouped)
            .toggleStyle(CanopySwitch())
            .safeAreaInset(edge: .top, spacing: 0) {
                Text((pane ?? .general).rawValue).font(T.title).foregroundStyle(P.ink)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 20).padding(.top, 14)
            }
        }
        .tint(P.canopy)
        .frame(width: 700, height: 520)
    }

    var general: some View {
        Form {
            Section(header: FormHeader("Behaviour")) {
                LabeledContent("Input mode") {
                    ModeSegments(mode: $state.mode, driveAllowed: state.driveConsent).frame(width: 320)
                }
                VStack(alignment: .leading, spacing: 2) {
                    HStack {
                        Text("Speed").accessibilityHidden(true)
                        Spacer()
                        Text("Careful").font(T.caption).foregroundStyle(P.ink3)
                        Slider(value: $state.speed, in: 0...1, step: 0.5).frame(width: 150)
                            .accessibilityLabel("Speed")
                        Text("Fast").font(T.caption).foregroundStyle(P.ink3)
                    }
                    Text("Careful waits for the screen to settle after every step.").font(T.callout).foregroundStyle(P.ink2)
                }
                Toggle("Show the buddy", isOn: $state.showBuddy)
                    .help("Confirmation requests still appear when the buddy is hidden.")
                Picker("Idle position", selection: $state.followCursor) {
                    Text("Follow cursor").tag(true)
                    Text("Top right").tag(false)
                }
                .pickerStyle(.segmented)
            }
            Section(header: FormHeader("Drawing on screen")) {
                Toggle(isOn: $state.drawingOn) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Allow Let it Cook to draw on my screen")
                        Text("Boxes, arrows, numbered steps, notes and written answers. Esc clears them; click one to dismiss it.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Toggle(isOn: $state.drawingsVisible) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Let the model see its drawings")
                        Text("On: the drawings are in the screenshots, so the model can check where it drew. Private mode never includes them.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Picker("Pointer speed", selection: $state.cursorSpeed) {
                    Text("Slow").tag(Theme.Buddy.Speed.slow)
                    Text("Normal").tag(Theme.Buddy.Speed.normal)
                    Text("Fast").tag(Theme.Buddy.Speed.fast)
                }
                .pickerStyle(.segmented)
            }
            startupSection
            safetySection
            brainSection
            Section(header: FormHeader("Setup")) {
                LabeledContent("Onboarding") {
                    Button("Run onboarding again") { state.runOnboarding() }
                        .accessibilityHint("Opens the first-run setup from the start. Your settings and consent stay.")
                }
            }
        }
    }

    var safetySection: some View {
        Section(header: FormHeader("Safety")) {
            Toggle(isOn: $state.confirmRisky) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Ask before sending, deleting or submitting a spoken search")
                    Text("The built-in service still asks about recognized payments, signatures and credentials, and before closing or quitting with a shortcut.").font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Stepper(value: $state.countdown, in: 1...10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack { Text("Countdown"); Spacer(); Text("\(state.countdown) s").font(T.mono.monospacedDigit()).foregroundStyle(P.ink2) }
                    Text("How long a confirmation waits. If you don't choose Now, Let it Cook does not do it.").font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Toggle(isOn: $state.driveConsent) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Allow Drive mode")
                    Text("Drive uses your real mouse and keyboard. Press Esc twice to stop.").font(T.callout).foregroundStyle(P.ink2)
                }
            }
            LabeledContent("Stop") { Text("Esc twice, always on").foregroundStyle(P.ink2) }
            VStack(alignment: .leading, spacing: 4) {
                Picker("Pointer tolerance", selection: $state.pointerTolerance) {
                    ForEach(PointerTolerance.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented)
                Text(state.pointerTolerance.note + " Used in Drive and Dry-run.").font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    var brainSection: some View {
        Section(header: FormHeader("Brain")) {
            LabeledContent("Brain") {
                HStack(spacing: 8) {
                    statusDot
                    TextField("Service address", text: Binding(get: { brainDraft.address ?? state.brainURL }, set: { brainDraft.address = $0 }))
                        .privacySensitive().font(T.mono).textFieldStyle(.roundedBorder).frame(minWidth: 110, maxWidth: 230)
                        .onSubmit { brainDraft.apply(state) }
                    if !brainDraft.pending, state.status != .connected, state.status != .connecting {
                        Button(state.sharingPaused ? "Resume sharing" : state.status == .off ? "Connect" : "Retry") { state.reconnect() }
                    }
                }
            }
            if let note = state.brainNote {
                Text(note).font(T.callout).foregroundStyle(P.ink2).textSelection(.enabled)
            }
            Toggle(isOn: $state.autoStartBrain) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Start the brain automatically")
                    Text("Let it Cook starts its own local service and uses a free port if needed. Changing this closes the local session.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
            .disabled(brainDraft.pending)
            LabeledContent("Provider and model") {
                HStack {
                    Picker("Provider", selection: Binding(get: { state.provider }, set: { state.chooseModel($0) })) {
                        ForEach(BrainLaunch.providers, id: \.name) { p in
                            Text(p.name).tag(p.name).disabled(p.name == ChatGPTPlan.providerName && !state.canUseChatGPTPlan)
                        }
                    }.labelsHidden().frame(width: 110).disabled(brainDraft.pending)
                    TextField("Model ID", text: Binding(get: { brainDraft.model ?? state.model }, set: { brainDraft.model = $0 }))
                        .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 130).disabled(state.provider == "Demo")
                        .onSubmit { brainDraft.apply(state) }
                }
            }
            if brainDraft.pending {
                HStack {
                    if let error = brainDraft.error { Text(error).foregroundStyle(P.cutaway) }
                    Spacer()
                    Button("Cancel") { brainDraft = BrainDraft() }
                    Button("Apply") { brainDraft.apply(state) }.disabled(brainDraft.error != nil)
                }
            }
            ChatGPTPlanRow(state: state).disabled(brainDraft.pending)
        }
        .onChange(of: state.provider) { brainDraft = BrainDraft() }
    }

    var statusDot: some View {
        let (text, color) = state.status.presentation
        return HStack(spacing: 5) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text(text).font(T.caption).foregroundStyle(P.ink2)
        }
    }

    @ViewState var keyDraft = KeychainDraft()
    @ViewState var keyAccount = "OPENAI_API_KEY"

    var models: some View {
        Form {
            brainSection
            Section(header: FormHeader("API keys")) {
                Picker("Key", selection: $keyAccount) {
                    ForEach(BrainLaunch.keyAccounts, id: \.self) { Text($0).font(T.mono) }
                }
                .onChange(of: keyAccount) { _, _ in
                    keyDraft = KeychainDraft()
                }
                if let name = ModelChoice.providerAfterSavingKey(current: state.provider, account: keyAccount) {
                    Text("Saving this key switches from Demo to \(name).").font(T.callout).foregroundStyle(P.ink2)
                }
                if KeychainStore.has(account: keyAccount) && !keyDraft.replacing {
                    LabeledContent("Saved in Keychain") {
                        Button("Replace") { keyDraft.beginReplacement() }
                    }
                } else {
                    HStack {
                        SecureField("Paste the key", text: $keyDraft.value)
                        Button("Save") {
                            if keyDraft.save(using: { KeychainStore.save($0, account: keyAccount) }) {
                                state.keySaved(account: keyAccount)
                            }
                        }.disabled(!keyDraft.canSave)
                    }
                }
                if keyDraft.saveFailed { Text("Could not save to Keychain. Try again.").foregroundStyle(.red) }
                Text("Keys stay in your login Keychain. Let it Cook hands the selected model's key (and the OpenAI key, for voice) only to the brain it starts on this Mac, as that process's environment: never over the network, never to files or logs. Saving a key or changing the model restarts that brain. A brain you start yourself, or a remote one, uses its own environment.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
            .disabled(brainDraft.pending)
        }
    }

    var safety: some View { Form { safetySection } }

    var privacy: some View {
        Form {
            Section(header: FormHeader("What leaves your Mac")) {
                Picker("Share", selection: $state.captureMode) {
                    Text("Whole screen").tag(CaptureMode.screen)
                    Text("Private mode: one app").tag(CaptureMode.app)
                }
                if state.captureMode == .app {
                    Picker("App to share", selection: $state.privateApp) {
                        Text("Pick an app").tag("")
                        ForEach(Self.appChoices(state.privateApp), id: \.self) { Text($0).tag($0) }
                    }
                }
                Text(state.sendingText).font(T.callout).foregroundStyle(P.ink2)
                Text(state.captureMode == .screen
                     ? "The service receives the current display and can share it with the planner and safety checker. Let it Cook hides known password managers. Close other sensitive windows first."
                     : "Let it Cook shares only the selected app’s windows and limits actions to that app.")
                    .font(T.callout).foregroundStyle(P.ink2)
                if state.companion.memoryEnabled {
                    Text(state.notesRecipient == nil ? Disclosure.memoryLocal : Disclosure.memorySent)
                        .font(T.callout).foregroundStyle(P.ink2)
                }
                if appNotes.answer.enabled, !appNotes.answer.apps.isEmpty {
                    Text(Disclosure.appNotesLine(recipient: state.notesRecipient))
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Section(header: FormHeader("What the model sees")) {
                Toggle("Preview selected text on the open shortcut", isOn: $state.attachSelection)
                    .disabled(state.letModelSeeLetItCook)
                Text(state.letModelSeeLetItCook ? "Hide Let it Cook from capture to preview selected text."
                     : "Open the command box over selected text to review and edit it on this Mac. Ask sends the edited text and your question to the indicated model for a read-only answer. Each field allows 2,000 characters. The shortcut leaves the clipboard alone.")
                    .font(T.callout).foregroundStyle(P.ink2)
                Toggle("Let the model see Let it Cook", isOn: $state.letModelSeeLetItCook)
                Text("Off: the buddy, pills and popover are hidden from screen capture.").font(T.callout).foregroundStyle(P.ink2)
            }
            memorySection
            if !state.sharesOwnWindows { appNotesSection }
            Section(header: FormHeader("Permissions")) {
                permissionRow("Screen Recording", perms.screen) {
                    perms.open("Privacy_ScreenCapture")
                }
                permissionRow(AXPermission.settings.name, perms.accessibility) {
                    perms.open(AXPermission.pane)
                }
                if let note = AXPermission.settings.note { Text(note).font(T.callout).foregroundStyle(P.ink2) }
                permissionRow("Microphone", mic.status == .authorized,
                              button: mic.status == .notDetermined ? "Allow" : "Open") {
                    Task { await mic.resolve { perms.open("Privacy_Microphone") } }
                }
                .disabled(mic.requesting)
                .onAppear { mic.refresh(); perms.poll(state) }
                .onDisappear { perms.stopPolling() }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    mic.refresh()
                    perms.refresh(state)
                }
            }
        }
    }

    /// Running apps for the Private mode picker, keeping the saved one listed.
    static func appChoices(_ saved: String) -> [String] {
        var apps = AppState.shareableApps()
        if !saved.isEmpty, !apps.contains(saved) { apps.insert(saved, at: 0) }
        return apps
    }

    func permissionRow(_ name: String, _ ok: Bool, button: String = "Open", action: @escaping () -> Void) -> some View {
        LabeledContent(name) {
            HStack {
                Image(systemName: ok ? "checkmark.circle.fill" : "circle").foregroundStyle(ok ? P.landed : P.ink3)
                    .accessibilityLabel(ok ? "Allowed" : "Not yet allowed")
                Button(button, action: action)
                    .accessibilityLabel("\(button) \(name)")
            }
        }
    }

    var shortcuts: some View {
        Form {
            Section(header: FormHeader("Keys")) {
                LabeledContent("Push to talk (hold)") {
                    ShortcutRecorder(layout: state.shortcutLayout, current: state.companion.talk, others: [state.companion.stop, state.companion.open],
                                     clearable: false) { s in
                        if let s { state.companion.talk = s }
                    }
                }
                LabeledContent("Open the command box") {
                    ShortcutRecorder(layout: state.shortcutLayout, current: state.companion.open, others: [state.companion.talk, state.companion.stop],
                                     clearable: true) { s in
                        state.companion.open = s
                    }
                }
                if let note = state.openShortcutNote { Text(note).font(T.callout).foregroundStyle(P.cutaway) }
                LabeledContent("Stop everything") { Keycap(text: "Esc Esc") }
                LabeledContent("Also stop with") {
                    ShortcutRecorder(layout: state.shortcutLayout, current: state.companion.stop, others: [state.companion.talk, state.companion.open],
                                     clearable: true) { s in
                        state.companion.stop = s
                    }
                }
                LabeledContent("Cancel a confirmation") { Keycap(text: "Esc") }
                if let note = state.shortcutNote { Text(note).font(T.callout).foregroundStyle(P.cutaway) }
                Text("Esc twice always stops everything and cannot be changed. Shortcuts macOS already uses (Spotlight, screenshots, app switching and others) are refused.")
                    .font(T.callout).foregroundStyle(P.ink2)
                if state.companion.talk != .defaultTalk {
                    Button("Restore ⌃Space") { state.companion.talk = .defaultTalk }.buttonStyle(LinkButton())
                }
            }
        }
    }

    @ViewState var microphoneList: [AudioInputDevice] = []

    var voice: some View {
        Form {
            Section(header: FormHeader("Voice")) {
                Picker("Microphone", selection: Binding(get: { state.companion.microphoneUID ?? "" },
                                                        set: { state.companion.microphoneUID = $0.isEmpty ? nil : $0 })) {
                    Text("System default").tag("")
                    ForEach(microphoneList) { Text($0.name).tag($0.uid) }
                    if let uid = state.companion.microphoneUID, MicrophoneChoice.resolve(uid: uid, in: microphoneList) == nil {
                        Text("Not connected (system default)").tag(uid)
                    }
                }
                LabeledContent("Format") { Text("24 kHz mono, 40 ms chunks").font(T.mono).foregroundStyle(P.ink2) }
                Text("The microphone opens while you hold the talk keys, and stays open while Live is on. A chosen microphone that is unplugged falls back to the system default.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
            SpeechRecognitionSection(state: state)
            Section(header: FormHeader("Spoken replies")) {
                Toggle(isOn: $state.voiceOn) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Speak replies")
                        Text("Off by default. Answers are always written on screen; this reads them out loud too.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Picker("Voice engine", selection: $state.voiceEngine) {
                    Text("On this Mac").tag(SpeechSettings.Engine.system)
                    Text("OpenAI (cloud)").tag(SpeechSettings.Engine.openai)
                }
                .disabled(!state.voiceOn)
                .onChange(of: state.voiceEngine) { _, _ in state.voiceName = "" }
                Picker("Voice", selection: $state.voiceName) {
                    Text("Default").tag("")
                    if state.voiceEngine == .system {
                        ForEach(SystemSpeech.voices, id: \.id) { v in Text(v.name).tag(v.id) }
                    } else {
                        ForEach(SpeechSettings.cloudVoices, id: \.self) { Text($0.capitalized).tag($0) }
                    }
                }
                .disabled(!state.voiceOn)
                HStack {
                    Text("Rate").accessibilityHidden(true)
                    Spacer()
                    Text("Slow").font(T.caption).foregroundStyle(P.ink3)
                    Slider(value: $state.voiceRate, in: 0...1).frame(width: 150)
                        .accessibilityLabel("Speech rate")
                    Text("Fast").font(T.caption).foregroundStyle(P.ink3)
                }
                .disabled(!state.voiceOn)
                LabeledContent("Test") {
                    Button("Play a test reply") { state.playTestReply() }
                        .accessibilityHint("Speaks one sample line in the chosen voice. No microphone needed.")
                }
                .disabled(!state.voiceOn)
                Text(state.voiceEngine == .system
                     ? "Spoken on this Mac: no key, nothing leaves your computer. The talk keys or Esc stop it at once."
                     : (KeychainStore.has(account: "OPENAI_API_KEY")
                        ? "Each reply's text goes to OpenAI with your OpenAI key and plays as it streams. The talk keys or Esc stop it at once."
                        : "Needs an OpenAI key (Settings > Models). Until then replies are spoken on this Mac."))
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
        .onAppear { microphoneList = state.microphones.inputDevices() }
    }

    @ViewState var launchAtLogin = false
    @ViewState var launchNote: String?

    var startupSection: some View {
        Section(header: FormHeader("Startup")) {
            Toggle("Open Let it Cook at login", isOn: Binding(get: { launchAtLogin }, set: { on in
                state.loginItem.set(on)
                launchAtLogin = state.loginItem.isOn
                launchNote = state.loginItem.note
            }))
            if let launchNote { Text(launchNote).font(T.callout).foregroundStyle(P.ink2) }
            Toggle(isOn: $state.updateDaily) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Check for updates once a day")
                    Text("Asks GitHub for a newer signed release and only tells you; nothing downloads without your OK. Off: Let it Cook checks only when you pick Check for Updates in the menu-bar icon's right-click menu.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
        }
        .onAppear {
            launchAtLogin = state.loginItem.isOn
            launchNote = state.loginItem.note
        }
    }

    var memoryContents: MemoryStore.Contents { state.memory.contents }

    func memoryRow(_ entry: MemoryStore.Entry, preference: Bool) -> some View {
        let end = entry.expires(preference: preference)
        let date = end.formatted(date: .abbreviated, time: .omitted)
        return LabeledContent("\(preference ? "Preference" : "Task") · \(entry.scope ?? "Screen")") {
            VStack(alignment: .trailing, spacing: 2) {
                Text(entry.text).font(T.callout).foregroundStyle(P.ink).lineLimit(2).textSelection(.enabled)
                    .help("\(entry.text)\nSaved \(entry.at.formatted(date: .abbreviated, time: .shortened))")
                Text(Date() < end ? "Expires \(date)" : "Expired \(date)").font(T.caption).foregroundStyle(P.ink3)
            }
            Button {
                guard BuddyModel.liveInjectedReason() == nil else { return }
                state.clearMemory(entry)
            } label: { Image(systemName: "trash") }
                .buttonStyle(.borderless).accessibilityLabel("Forget \(entry.text)")
        }
    }

    var memorySection: some View {
        Section(header: FormHeader("Memory")) {
            Toggle(isOn: $state.companion.memoryEnabled) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Remember my recent tasks and preferences")
                    Text("Share relevant preferences and tasks with your model. Private mode keeps apps separate. Tasks match for 7 days and preferences for a year. Saved in ~/.letitcook/memory.json. Guide can use two recent turns for follow-ups even when this is off.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Toggle("Suggest repeated steps in History", isOn: $state.suggestRoutines)
                .disabled(state.current != nil || state.live || state.listening)
            Text("In Private mode, ask “What do I usually do here?” to check the last 30 days. Review each repeat in History. Turning this off removes saved plans.")
                .font(T.callout).foregroundStyle(P.ink2)
            if state.sharesOwnWindows {
                Text("Hide Let it Cook from capture to view or edit memory and app notes.").font(T.callout)
            } else {
                if state.companion.memoryEnabled {
                    if state.captureMode == .app && state.memoryScope == nil {
                        Text("Choose an app in Private mode to add a preference.").font(T.callout)
                    } else {
                        PreferenceField(state: state, scope: state.memoryScope).id(state.memoryScope)
                        Text("Ask “What’s my name?” or “What language do I prefer?” to check what you saved here.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                if memoryContents.isEmpty {
                    Text("Nothing remembered yet.").font(T.callout).foregroundStyle(P.ink3)
                } else {
                    ForEach(memoryContents.preferences) { entry in memoryRow(entry, preference: true) }
                    ForEach(memoryContents.tasks) { entry in memoryRow(entry, preference: false) }
                }
            }
            Button("Clear memory") {
                guard BuddyModel.liveInjectedReason() == nil else { return }
                state.clearMemory()
            }
            .disabled(memoryContents.isEmpty && !FileManager.default.fileExists(atPath: state.memory.url.path))
        }
    }

    /// Per-app notes (#143): the brain keeps them and sends an app's notes
    /// only while that app is the one Let it Cook works in or the one in front.
    var appNotesSection: some View {
        Section(header: FormHeader("Notes for one app")) {
            Text("Instructions the model follows in one app only, such as how to sign emails in your mail app. An app's notes are sent only with requests while that app is the one Let it Cook works in or the one in front, never for other apps. They never turn confirmations off.")
                .font(T.callout).foregroundStyle(P.ink2)
            Text(Disclosure.appNotesLine(recipient: state.notesRecipient)).font(T.callout).foregroundStyle(P.ink2)
            if !appNotes.answer.enabled {
                Text("Notes are off in the brain's config (app_notes = false), so none are sent.")
                    .font(T.callout).foregroundStyle(P.ink3)
            }
            ForEach(appNotes.answer.appNames, id: \.self) { app in
                LabeledContent(app) {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            // Keyed by position, never by the text: two equal notes
                            // would make SwiftUI log a fault that quotes them.
                            ForEach(Array((appNotes.answer.apps[app] ?? []).enumerated()), id: \.offset) { _, line in
                                Text(line).font(T.callout).lineLimit(2).textSelection(.enabled)
                            }
                        }
                        Button("Remove") { removeNotesApp = app }
                            .disabled(appNotes.working)
                    }
                }
            }
            Picker("App", selection: $noteApp) {
                Text("Choose a running app").tag("")
                ForEach(appNotes.choices, id: \.self) { Text($0).tag($0) }
            }
            TextField("Note", text: $noteText, prompt: Text("One line, up to 200 characters"))
            Button("Add note") {
                appNotes.add(app: noteApp, note: noteText) { ok in if ok { noteText = "" } }
            }
            .disabled(appNotes.working || noteApp.isEmpty || noteText.trimmingCharacters(in: .whitespaces).isEmpty)
            if let why = appNotes.error { Text(why).font(T.callout).foregroundStyle(.red) }
        }
        .confirmationDialog(
            "Remove all notes for \(removeNotesApp ?? "this app")?",
            isPresented: Binding(get: { removeNotesApp != nil }, set: { if !$0 { removeNotesApp = nil } }),
            titleVisibility: .visible
        ) {
            Button("Remove all notes", role: .destructive) {
                if let app = removeNotesApp { appNotes.remove(app: app) }
                removeNotesApp = nil
            }
            Button("Cancel", role: .cancel) { removeNotesApp = nil }
        } message: {
            Text("Every note for this app is deleted. This cannot be undone.")
        }
        .onAppear {
            appNotes.refreshChoices()
            appNotes.refresh()
        }
    }

    @ViewState private var copyResult = ""

    var about: some View {
        let report = Diagnostics(state, screen: perms.screen, accessibility: perms.accessibility, microphone: mic.status == .authorized)
        return Form {
            Section {
                HStack(spacing: 12) {
                    CookMark(size: 36)
                    VStack(alignment: .leading) {
                        Text("Let it Cook").font(T.title)
                        Text("Version \(LetItCook.version). Open source, model-agnostic.").font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
            Section(header: FormHeader("Diagnostics")) {
                Text(verbatim: report.text).font(T.mono).textSelection(.enabled)
                HStack {
                    Button("Copy Diagnostics") {
                        copyResult = report.copy(to: state.pasteboard) ? "Copied" : "Could not copy"
                    }
                    Text(copyResult).foregroundStyle(P.ink2)
                }
                Text("Only the text above is copied. Nothing is uploaded.").font(T.callout).foregroundStyle(P.ink2)
            }
        }
        .onAppear { mic.refresh(); perms.refresh(state); copyResult = "" }
        .onChange(of: report.text) { copyResult = "" }
    }
}

struct PreferenceField: View {
    let state: AppState
    let scope: String?
    var review: AppState.NameReview? = nil
    @ViewState var text = ""
    @ViewState var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(review == nil ? "New preference for \(scope ?? "Screen")" : "Check your name for \(scope ?? "Screen")").font(T.body)
            HStack {
                TextField("Preference", text: $text, prompt: Text("For example, “Reply in English”"))
                    .labelsHidden().textFieldStyle(.roundedBorder).privacySensitive().autocorrectionDisabled()
                    .onChange(of: text) { error = nil }
                Button("Save") {
                    guard BuddyModel.liveInjectedReason() == nil else { return }
                    do {
                        try state.addPreference(text, scope: scope, review: review)
                        text = ""
                    } catch MemoryError.invalidPreference {
                        error = review == nil ? "Use up to 200 characters. Leave out private details and dictation."
                            : "Use a name like “Call me Lee” or “请叫我小林”."
                    } catch {
                        self.error = "Could not save. Check the permissions of ~/.letitcook."
                    }
                }
                .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            if let error { Text(error).font(T.callout).foregroundStyle(.red) }
        }
    }
}
