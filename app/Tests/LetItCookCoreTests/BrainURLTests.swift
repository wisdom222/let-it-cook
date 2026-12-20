import Foundation
import Testing
import LetItCookCore

@Test(arguments: ["", "local-brain", "http://localhost:8785/v1/session", "ws:/v1/session", "ws://localhost:99999"])
func brainURLRejectsInvalidWebSockets(_ value: String) {
    #expect(BrainLaunch.sessionURL(value) == nil)
}

@Test(arguments: ["ws://127.0.0.1:8785/v1/session", "wss://brain.example/v1/session"])
func brainURLAcceptsLocalAndSecureRemoteWebSockets(_ value: String) {
    #expect(BrainLaunch.sessionURL(" \(value) \n")?.absoluteString == value)
}

@Test(arguments: ["localhost.", "127.0.0.2", "[::1]", "[::1%25lo0]", "[::ffff:127.0.0.1]", "127.0.0.1.example", "service.example"])
func automaticStartAndConsentAgreeOnWhichAddressesAreLocal(_ host: String) throws {
    let url = try #require(BrainLaunch.sessionURL("ws://\(host):9043/v1/session"))
    let ep = BrainLaunch.localEndpoint(url.absoluteString)
    #expect((ep == nil) == (Disclosure.remoteBrain(url) != nil))
    if host == "localhost." { #expect(ep?.host == "127.0.0.1") }
}
