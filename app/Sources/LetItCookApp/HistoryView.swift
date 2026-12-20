import LetItCookClient
import LetItCookCore
import SwiftUI

/// History: tasks by day, each action with its six clocks
/// (See, Send, Think, Act, App, Check). 780 x 520.
struct HistoryView: View {
    @ObservedObject var state: AppState
    @ViewState var selection: String?
    @ViewState var query = ""
    @ViewState var clearing = false

    var filtered: [TaskRecord] {
        Self.filter(state.tasks, matching: query)
    }

    private static func searchTerm(_ query: String) -> String {
        query.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func filter(_ tasks: [TaskRecord], matching query: String) -> [TaskRecord] {
        let term = searchTerm(query)
        return term.isEmpty ? tasks : tasks.filter { $0.title.localizedCaseInsensitiveContains(term) }
    }

    var groups: [(String, [TaskRecord])] {
        let cal = Calendar.current
        var today: [TaskRecord] = [], yesterday: [TaskRecord] = [], earlier: [TaskRecord] = []
        for t in filtered {
            if cal.isDateInToday(t.started) { today.append(t) } else if cal.isDateInYesterday(t.started) { yesterday.append(t) } else { earlier.append(t) }
        }
        return [("Today", today), ("Yesterday", yesterday), ("Earlier", earlier)].filter { !$0.1.isEmpty }
    }

    static func detailTask(from tasks: [TaskRecord], matching query: String, selection: String?) -> TaskRecord? {
        let visible = filter(tasks, matching: query)
        return visible.first { $0.id == selection } ?? visible.first { $0.state != "active" } ?? visible.first
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $selection) {
                ForEach(groups, id: \.0) { g in
                    Section(g.0) {
                        ForEach(g.1) { t in row(t).tag(t.id) }
                    }
                }
            }
            .searchable(text: $query, placement: .sidebar, prompt: "Search tasks")
            .navigationSplitViewColumnWidth(230)
            .safeAreaInset(edge: .bottom) {
                Button("Clear history…", role: .destructive) { clearing = true }
                    .buttonStyle(.borderless).padding(10)
                    .disabled(state.tasks.isEmpty)
                    .confirmationDialog("Clear saved task history?", isPresented: $clearing, titleVisibility: .visible) {
                        Button("Clear history", role: .destructive) {
                            state.clearHistory()
                            selection = nil
                        }
                    } message: {
                        Text("Removes saved runs and suggestions. Current work and personal memory are kept.")
                    }
            }
        } detail: {
            if let t = Self.detailTask(from: state.tasks, matching: query, selection: selection) {
                detail(t)
            } else {
                Text(Self.searchTerm(query).isEmpty ? "No tasks yet" : "No tasks match your search").font(T.body).foregroundStyle(P.ink2)
            }
        }
        .tint(P.canopy)
        .frame(width: 780, height: 520)
        .onAppear {
            if selection == nil { selection = Self.detailTask(from: state.tasks, matching: query, selection: nil)?.id }
        }
    }

    func row(_ t: TaskRecord) -> some View {
        HStack(spacing: 8) {
            StepGlyph(status: t.status)
            VStack(alignment: .leading, spacing: 1) {
                Text(t.title).font(T.body).lineLimit(1)
                Text(t.started.formatted(date: .omitted, time: .shortened)).font(T.caption).foregroundStyle(P.ink3)
            }
            Spacer()
            Text(t.summary).font(T.mono.monospacedDigit()).foregroundStyle(P.ink3).fixedSize()
        }
        .frame(height: 34)
        .accessibilityElement(children: .combine)
    }

    func detail(_ t: TaskRecord) -> some View {
        let scale = max(1, t.steps.map(\.totalMs).max() ?? 1)
        let waited = t.steps.compactMap(\.waitedMs).reduce(0, +)
        return ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(t.title).font(T.title).foregroundStyle(P.ink)
                    Text(meta(t, waited: waited)).font(T.caption).foregroundStyle(P.ink2)
                }
                if !t.notes.isEmpty {
                    Text(t.notes.joined(separator: " ")).font(T.body).foregroundStyle(P.ink2)
                        .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surfaceSunken))
                }
                if state.suggestRoutines, let plan = t.routine {
                    RoutineReview(state: state, task: t, original: plan) { source in
                        if !filtered.contains(where: { $0.id == source.id }) { query = "" }
                        selection = source.id
                    }.id(t.id)
                }
                legend
                VStack(spacing: 0) {
                    ForEach(Array(t.steps.enumerated()), id: \.1.id) { i, s in
                        actionRow(i + 1, s, scale: scale)
                        if i < t.steps.count - 1 { Divider().overlay(P.hairline) }
                    }
                }
                HStack(spacing: 8) {
                    Button("Dry-run original request") {
                        state.mode = .dryRun
                        state.ask(t.title, replay: true)  // never remembered: the title may be model text
                    }.buttonStyle(SecondaryButton()).disabled(!t.canReplay)
                    Button("Copy log") {
                        let log = t.steps.map { "\($0.line)\t\(String(format: "%.2f s", $0.totalMs / 1000))" }.joined(separator: "\n")
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(log, forType: .string)
                    }.buttonStyle(SecondaryButton())
                }
            }
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(P.surface)
    }

    func meta(_ t: TaskRecord, waited: Double) -> String {
        let cal = Calendar.current
        let day = cal.isDateInToday(t.started) ? "Today" : cal.isDateInYesterday(t.started) ? "Yesterday"
            : t.started.formatted(.dateTime.day().month(.abbreviated))
        var s = "\(day) \(t.started.formatted(date: .omitted, time: .shortened)) · \(t.mode.capitalized) · \(t.steps.count) actions · \(String(format: "%.1f s", t.duration))"
        if waited > 0 { s += String(format: ", %.1f s of it waiting for you", waited / 1000) }
        return s
    }

    static let clockNames = ["See", "Send", "Think", "Act", "App", "Check"]
    static let clockColors: [Color] = [P.ink3, P.ink3.opacity(0.5), P.canopy, P.canopyHi.opacity(0.6), P.sky, P.sky.opacity(0.45)]

    var legend: some View {
        HStack(spacing: 12) {
            ForEach(0..<6) { i in
                HStack(spacing: 4) {
                    RoundedRectangle(cornerRadius: 2).fill(Self.clockColors[i]).frame(width: 8, height: 8)
                    Text(Self.clockNames[i]).font(T.caption).foregroundStyle(P.ink2)
                }
            }
            HStack(spacing: 4) {
                Hatch().frame(width: 8, height: 8).clipShape(RoundedRectangle(cornerRadius: 2))
                Text("Waited for you").font(T.caption).foregroundStyle(P.ink2)
            }
        }
        .accessibilityHidden(true)
    }

    func actionRow(_ n: Int, _ s: Step, scale: Double) -> some View {
        let values = [s.see, s.send, s.think, s.act, s.app, s.check].map { $0 ?? 0 }
        let width: Double = 230
        return HStack(spacing: 10) {
            Text("\(n)").font(T.mono).foregroundStyle(P.ink3).frame(width: 16, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
                Text(s.line).font(T.mono).foregroundStyle(P.ink).lineLimit(1)
                Text(s.text).font(T.caption).foregroundStyle(P.ink3).lineLimit(1)
            }
            .frame(width: 170, alignment: .leading)
            Image(systemName: s.ok ? "checkmark" : "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(s.ok ? P.canopy : P.cutaway)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 1) {
                    ForEach(0..<6) { i in
                        let w = max(0, values[i] / scale * width)
                        if w > 0 {
                            if i == 3, let waited = s.waitedMs, waited > 0 {
                                let ww = min(w, waited / scale * width)
                                HStack(spacing: 0) {
                                    RoundedRectangle(cornerRadius: 2).fill(Self.clockColors[3]).frame(width: max(1, w - ww))
                                    Hatch().frame(width: ww).clipShape(RoundedRectangle(cornerRadius: 2))
                                }
                            } else {
                                RoundedRectangle(cornerRadius: 2).fill(Self.clockColors[i]).frame(width: max(1.5, w))
                            }
                        }
                    }
                }
                .frame(width: width, height: 10, alignment: .leading)
                if let waited = s.waitedMs, waited > 0 {
                    Text(String(format: "waited %.1f s for you", waited / 1000)).font(.system(size: 9.5)).foregroundStyle(P.hold)
                }
            }
            .help(zip(Self.clockNames, values).map { "\($0) \(Int($1)) ms" }.joined(separator: "  "))
            Spacer()
            Text(String(format: "%.2f s", s.totalMs / 1000)).font(T.monoStrong.monospacedDigit()).foregroundStyle(P.ink)
                .fixedSize().frame(width: 58, alignment: .trailing)
        }
        .padding(.vertical, 9)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Action \(n), \(s.text), \(String(format: "%.1f", s.totalMs / 1000)) seconds: think \(Int(s.think ?? 0)) milliseconds, act \(Int(s.act ?? 0))")
    }
}

/// Amber diagonal stripes for time spent waiting on a confirmation.
struct Hatch: View {
    var body: some View {
        Canvas { ctx, size in
            ctx.fill(Path(CGRect(origin: .zero, size: size)), with: .color(P.hold.opacity(0.25)))
            var x: CGFloat = -size.height
            while x < size.width {
                var p = Path()
                p.move(to: CGPoint(x: x, y: size.height))
                p.addLine(to: CGPoint(x: x + size.height, y: 0))
                ctx.stroke(p, with: .color(P.hold), lineWidth: 1.6)
                x += 4
            }
        }
    }
}

private struct RoutineReview: View {
    @ObservedObject var state: AppState
    let task: TaskRecord
    let original: RoutinePlan
    let openSource: (TaskRecord) -> Void
    @ViewState private var forgetting: Set<String>?
    @ViewState private var edited: String?
    @ViewState private var confirming: TaskBook.Review?

    private var ready: Bool {
        state.suggestRoutines && state.status == .connected && state.session?.supportsRoutines == true && state.sharedApp == original.target
            && (!original.needsQuery || (!state.sharesOwnWindows && state.session?.supportsQuery == true))
            && state.session?.config.mode == state.mode && state.current == nil && state.disclosureAccepted
            && !state.live && !state.listening && (state.mode.rawValue == task.mode || state.mode == .dryRun)
    }

    var body: some View {
        let evidence = TaskBook.evidence(for: task, in: state.tasks)
        let action = state.mode == .dryRun ? "Try in Dry-run" : "Run these steps"
        let query = original.needsQuery && RoutinePlan.validQuery(edited) ? edited : nil
        let plan = original.needsQuery || edited == nil ? original : evidence.search?.replacing(edited ?? "", in: original)
        if evidence.count >= 2 {
            VStack(alignment: .leading, spacing: 7) {
                DisclosureGroup {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Same steps in \(task.mode.capitalized) over the last 30 days. Replays don’t count.")
                        ForEach(evidence.sources.filter { $0.id != task.id }.prefix(3)) { source in
                            Button {
                                openSource(source)
                            } label: {
                                HStack {
                                    Text(source.title).lineLimit(1)
                                    Spacer()
                                    Text(source.started.formatted(date: .abbreviated, time: .shortened))
                                    Image(systemName: "chevron.right")
                                }
                            }.buttonStyle(.link).accessibilityHint("Open this run in History")
                        }
                        Button("Forget these steps…", role: .destructive) { forgetting = evidence.ids }
                            .buttonStyle(.bordered).controlSize(.small)
                            .confirmationDialog("Forget these steps in \(original.target)?",
                                                isPresented: Binding(get: { forgetting != nil }, set: { if !$0 { forgetting = nil } }),
                                                titleVisibility: .visible, presenting: forgetting) { sources in
                                Button("Forget steps", role: .destructive) { state.forgetSteps(task, sources: sources) }
                                Button("Cancel", role: .cancel) {}
                            } message: { _ in
                                Text("Keeps your task history and personal memory. Two new successful runs can suggest these steps again.")
                            }
                    }.padding(.leading, 14)
                } label: {
                    Label("Learned from \(evidence.count) runs in \(original.target)", systemImage: "repeat")
                        .font(T.headline).foregroundStyle(P.ink)
                }.font(T.callout)
                if original.needsQuery || evidence.search != nil {
                    LabeledContent("Search term") {
                        TextField("Search term", text: Binding(get: { edited ?? evidence.search?.term ?? "" }, set: { edited = $0 }))
                            .textFieldStyle(.roundedBorder).labelsHidden().accessibilityLabel("Search term for this run")
                            .disableAutocorrection(true)
                            .disabled(original.needsQuery && !ready)
                    }
                    if original.needsQuery, ready {
                        Text(query == nil
                             ? "Use 2–40 characters with at least two English or Chinese letters, single spaces and up to three digits. Leave out private details."
                             : "History saves the steps without this term.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                if let plan {
                    ForEach(Array(plan.steps.enumerated()), id: \.offset) { index, step in
                        Text("\(index + 1). \(TaskBook.stepText(step, in: plan.request, query: query) ?? "Unknown step")")
                            .font(T.body).foregroundStyle(P.ink2)
                    }
                    if ready, let session = state.brainSession {
                        Button(action + "…") {
                            confirming = .init(plan: plan, mode: state.mode, session: session, query: query, sources: evidence.ids)
                        }
                            .disabled(original.needsQuery && query == nil)
                            .confirmationDialog(query.map { "Search for “\($0)” in \(plan.target)?" } ?? "Run “\(plan.request)” in \(plan.target)?",
                                                isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }),
                                                titleVisibility: .visible, presenting: confirming) { approved in
                                Button(action) {
                                    defer { edited = nil }
                                    guard ready, approved.plan == plan, approved.query == query,
                                          approved.valid(task, in: state.tasks, mode: state.mode, session: state.brainSession) else {
                                        state.showProblem("This review expired or the matching runs changed. Review the steps again.")
                                        return
                                    }
                                    state.session?.runReviewed(approved.plan, query: approved.query)
                                }
                                Button("Cancel", role: .cancel) { edited = nil }
                            } message: { _ in
                                Text("The run stops if a control changes. Each step goes through the safety checks.")
                            }
                    } else if original.needsQuery && state.sharesOwnWindows {
                        Text("Stop sharing Let it Cook windows before entering a search term.").font(T.callout)
                    } else {
                        Text("Connect to \(plan.target) in Private mode using \(task.mode.capitalized) or Dry-run to repeat these steps.").font(T.callout)
                    }
                } else {
                    Text("Use one non-sensitive term of 2–40 Latin letters or Chinese characters.").font(T.callout)
                }
            }
            .padding(12).frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.canopySoft))
            .onChange(of: state.brainSession) { _, _ in edited = nil; confirming = nil }
            .onChange(of: ready) { _, _ in edited = nil; confirming = nil }
            .onDisappear { edited = nil; confirming = nil }
        }
    }
}
