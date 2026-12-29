import CoreGraphics
import Foundation
import Testing
@testable import LetItCookClient
import LetItCookCore

@Suite struct CredentialWindowTests {
    typealias Guard = CredentialWindows

    @Test func vaultsAreRecognizedByBundleOrName() {
        for id in ["com.apple.Passwords", "COM.APPLE.SECURITYAGENT", "com.apple.keychainaccess",
                   "com.1password.1password", "com.agilebits.onepassword-osx", "com.agilebits.onepassword7",
                   "com.bitwarden.desktop", "org.keepassxc.keepassxc", "me.proton.pass.electron",
                   "com.lastpass.LastPass", "com.dashlane.Dashlane", "ch.protonmail.pass",
                   "com.markmcguill.strongbox.mac", "com.markmcguill.strongbox", "com.hicknhacksoftware.MacPass",
                   "com.keepassium.mac", "com.keepassium.ios", "com.apple.Passwords-Settings.extension"] {
            #expect(Guard.protected(id, "Renamed"))
        }
        for name in ["1Password 8", "KeePassXC", "Proton Pass", "Bitwarden", "Dashlane", "Keychain Access",
                     "LastPass", "Passwords", "密码", "密碼", "钥匙串访问", "鑰匙圈存取",
                     "Strongbox Pro", "Strong Box", "Mac-Pass", "KeePassium"] {
            #expect(Guard.protected(nil, name))
        }
        for name in ["Safari", "Mail", "Discuss Passwords", "My 1Password notes", "Passwords.txt", ""] {
            #expect(!Guard.protected("com.example.editor", name))
        }
    }

    func row(_ pid: Int32, _ name: String, _ title: String = "", _ rect: CGRect? = SecureFieldMaskTests.field) -> NSDictionary {
        var data: [String: Any] = [kCGWindowOwnerPID as String: pid, kCGWindowOwnerName as String: name,
                                  kCGWindowName as String: title, kCGWindowLayer as String: 3]
        if let rect { data[kCGWindowBounds as String] = rect.dictionaryRepresentation }
        return data as NSDictionary
    }

    @Test func checksEveryPanelWithoutSubtractingOverlappingWindows() {
        let field = SecureFieldMaskTests.field
        let second = field.offsetBy(dx: -5, dy: 30)
        let rows: NSArray = [row(1, "Notes", "Passwords"), row(2, "Renamed"), row(3, "Proton Pass", "", second)]
        var reads = [Int32]()
        func bundle(_ pid: Int32) -> String? {
            reads.append(pid)
            return pid == 2 ? "com.apple.Passwords" : nil
        }
        #expect(Guard.rects(rows, bundle: bundle) == [field, second])
        reads = []
        #expect(Guard.rects(rows, only: 1, bundle: bundle) == [])
        #expect(reads == [1])
        #expect(Guard.rects(nil, bundle: bundle) == nil)
        for rect: CGRect? in [nil, .zero, CGRect(x: CGFloat.nan, y: 1, width: 5, height: 5)] {
            #expect(Guard.rects([row(2, "Renamed", "", rect)], bundle: bundle) == nil)
        }
    }

    @Test func paneTranslationsOnlyExtendTheBuiltInNames() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let fallback = Guard.paneTitles(in: root.path)
        #expect(fallback.contains("密码") && fallback.contains("autofillpasswords"))
        let folder = root.appendingPathComponent("fr.lproj"), file = folder.appendingPathComponent("InfoPlist.strings")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try Data("broken".utf8).write(to: file)
        #expect(Guard.paneTitles(in: root.path) == fallback)
        let names = ["CFBundleDisplayName": "Mots de passe", "AutoFill & Passwords": "Remplissage…", "other": "About"]
        try PropertyListSerialization.data(fromPropertyList: names, format: .binary, options: 0).write(to: file)
        #expect(Guard.paneTitles(in: root.path) == fallback.union(["motsdepasse", "remplissage"]))
    }

    @Test func passwordPanesAreSpecificToSystemSettings() {
        for title in ["Passwords", "密码", "密碼", " Passwords…", "密 碼", "（密码）",
                      "AutoFill & Passwords", "自动填充与密码", "自動填寫與密碼"] {
            let rows: NSArray = [row(1, "Settings", title), row(1, "Settings", "Accessibility"), row(2, "Mail", title)]
            let rects = Guard.rects(rows) { $0 == 1 ? "com.apple.systempreferences" : "com.apple.mail" }
            #expect(rects == [SecureFieldMaskTests.field])
        }
    }

    @Test func unknownPrivateOwnerHoldsTheFrameWithoutReadingOtherApps() {
        var mask = Guard()
        let decision = mask.mask(.app(0), .mask([])) {
            Issue.record("A private check must not read other windows")
            return []
        }
        #expect(decision == .hold(.credentials))
        #expect(!Guard.readable(-1))
    }

    @Test func everyFrameMasksTheCurrentWindowsBeforeJPEGEncoding() throws {
        let area = SecureFieldMaskTests.area
        let first = SecureFieldMaskTests.field, second = first.offsetBy(dx: -10, dy: 30)
        let text = CGRect(x: -235, y: 64, width: 12, height: 5)
        var frames = [CapturedFrame]()
        let capture = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { frames.append($0) }
        var windows: [CGRect]? = [first]
        var mask = Guard()
        capture.secureFields = { scope, _ in mask.mask(scope, .mask([text])) { windows } }
        let white = try SecureFieldMaskTests.white()
        func send() { capture.emit(white, width: 160, height: 120, changed: [], area: area) }
        send()
        windows = nil
        send()
        #expect(capture.lastHold == .credentials && frames.count == 1)
        windows = [second]
        send()
        try #require(frames.count == 2)
        send()
        try #require(frames.count == 3)
        let a = MaskTests.luma(frames[0].jpeg).px, b = MaskTests.luma(frames[1].jpeg).px
        let c = MaskTests.luma(frames[2].jpeg).px
        #expect(a[20 * 160 + 60] < 10 && b[20 * 160 + 60] < 10 && c[20 * 160 + 60] > 240)
        #expect(a[80 * 160 + 40] > 240 && b[80 * 160 + 40] < 10)
        #expect(a[53 * 160 + 20] < 10 && b[53 * 160 + 20] < 10)
        #expect(mask.mask(.screen(front: nil), .hold(.noAccess)) { [] } == .hold(.noAccess))
        windows = []
        send()
        send()
        try #require(frames.count == 5)
        #expect(MaskTests.luma(frames[3].jpeg).px[80 * 160 + 40] < 10)
        #expect(MaskTests.luma(frames[4].jpeg).px[80 * 160 + 40] > 240)
    }
}
