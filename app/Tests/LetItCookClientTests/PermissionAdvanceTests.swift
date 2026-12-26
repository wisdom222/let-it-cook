import Foundation
@testable import LetItCookClient
import Testing

@Test func appControlPointsToTheSettingsPageForThisMac() {
    for (major, minor, page) in [(14, 0, "Accessibility"), (26, 6, "Accessibility"),
                                 (27, 0, "Device Control and Data Access"), (27, 2, "Device Control and Data Access"),
                                 (27, 3, "System & App Protection Override"), (28, 0, "System & App Protection Override")] {
        let guide = AXPermission.guide(for: .init(majorVersion: major, minorVersion: minor, patchVersion: 1))
        #expect(guide.page == page)
        #expect(guide.name == (page.hasPrefix("Device") ? "Accessibility" : page))
        if page.hasPrefix("System") { #expect(guide.note?.contains("choose") == true) }
        if page.hasPrefix("Device") { #expect(guide.note?.contains(page) == true) }
        if page == "Accessibility" { #expect(guide.note == nil) }
    }
    #expect(AXPermission.pane == "Privacy_Accessibility")
    #expect(ScreenCapturer.needsAccessibility.contains(AXPermission.settings.page))
    #expect(SecureFieldMask.Hold.noAccess.overlayText.contains(AXPermission.settings.page))
}

@Test func pendingPermissionAdvanceDoesNotSkipAnotherPage() async {
    var approvedPage: Int? = 0
    #expect(!(await PermissionAdvance.afterDelay(from: 0, delay: {
        approvedPage = 1
    }, current: { approvedPage })))
}

@Test func revokedPermissionDoesNotAdvanceThePage() async {
    var approvedPage: Int? = 0
    #expect(!(await PermissionAdvance.afterDelay(from: 0, delay: {
        approvedPage = nil
    }, current: { approvedPage })))
}

@Test func stillGrantedPermissionAdvancesOnceTheDelayFinishes() async {
    #expect(await PermissionAdvance.afterDelay(from: 0, delay: {}, current: { 0 }))
    #expect(!(await PermissionAdvance.afterDelay(from: 0, delay: {
        throw CancellationError()
    }, current: { 0 })))
}
