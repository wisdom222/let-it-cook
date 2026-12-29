import LetItCookClient
import LetItCookCore
import SwiftUI

/// Keep the current choice visible even if that app has quit.
struct SharedAppPicker: View {
    @Binding var selection: String
    @ViewState private var apps: [String] = []

    var body: some View {
        Picker("App to share", selection: $selection) {
            Text("Pick an app").tag("")
            if !selection.isEmpty, !apps.contains(selection) { Text(selection).tag(selection) }
            ForEach(apps, id: \.self) { Text($0).tag($0) }
        }
        .onAppear { apps = AppState.shareableApps() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            apps = AppState.shareableApps()
        }
    }
}

/// Keep Cancel and the scope of the decision visible even when the service list scrolls.
struct DisclosureView: View {
    @ObservedObject var state: AppState
    var done: () -> Void = {}

    var body: some View {
        let review = state.sharingReview
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 10) {
                CookMark(size: 28)
                Text("Review Sharing").font(T.title).accessibilityAddTraits(.isHeader)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    Text(review.plannerLabel).font(T.callout.weight(.semibold)).foregroundStyle(P.ink2)
                    Text(review.text).font(T.body).textSelection(.enabled)
                    if let new = review.change { Text(new).font(T.callout.weight(.semibold)) }
                    if review.capture == .app {
                        SharedAppPicker(selection: $state.privateApp).frame(maxWidth: 320)
                    } else {
                        Text(Disclosure.privateModeHint).font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollBounceBehavior(.basedOnSize)
            HStack(spacing: 10) {
                Button(review.capture == .screen ? "Use Private Mode" : "Choose Whole Display") {
                    state.captureMode = review.capture == .screen ? .app : .screen
                }
                .buttonStyle(LinkButton())
                Spacer()
                Button("Cancel", role: .cancel, action: done).keyboardShortcut(.cancelAction)
                Button(review.action) {
                    if state.acceptDisclosure(review) { done() }
                }
                .buttonStyle(.borderedProminent).tint(OB.action)
                .disabled(!state.hasCaptureTarget)
            }
        }
        .foregroundStyle(P.ink)
        .padding(24)
        .frame(width: 520, height: 320, alignment: .topLeading)
        .background(P.surface)
    }
}
