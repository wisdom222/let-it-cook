import Foundation
import Testing
@testable import LetItCookCore

@Suite struct WebLookupTests {
    @Test func serviceSessionsKeepRequestsOnTheApprovedRoute() throws {
        let session = ServiceSession.make()
        defer { session.invalidateAndCancel() }
        let config = session.configuration
        #expect(config.httpCookieStorage == nil && config.urlCache == nil && config.urlCredentialStorage == nil)
        let delegate = try #require(session.delegate as? ServiceSession)
        let origin = URL(string: "https://service.invalid/")!
        let response = HTTPURLResponse(url: origin, statusCode: 307, httpVersion: nil, headerFields: nil)!
        let request = URLRequest(url: URL(string: "https://other.invalid/")!)
        var refused = false
        delegate.urlSession(session, task: session.dataTask(with: origin), willPerformHTTPRedirection: response,
                            newRequest: request) { refused = $0 == nil }
        #expect(refused)
    }

    @Test func separateHostsAndNoImplicitKey() throws {
        let q = try #require(WebLookup(.wikipedia, query: "Swift & 中文"))
        let r = try q.request(key: "placeholder")
        #expect(r.url?.host == "zh.wikipedia.org")
        #expect(r.value(forHTTPHeaderField: "Authorization") == nil && r.httpBody == nil)
        #expect(r.url?.query?.contains("%26") == true)
        let api = try #require(WebLookup(.web, query: "A public topic"))
        #expect(throws: URLError.self) { try api.request(key: nil) }
        let request = try api.request(key: "placeholder")
        let json = try #require(JSONSerialization.jsonObject(with: request.httpBody!) as? [String: Any])
        #expect(request.url?.host == "api.openai.com")
        #expect(json["store"] as? Bool == false && json["input"] as? String == api.query)
        #expect(json["tool_choice"] as? String == "required")
        #expect(WebLookup(.web, query: "password: xyz") == nil)
        #expect(WebLookup(.wikipedia, query: String(repeating: "x", count: 257)) == nil)
    }

    @Test(arguments: ["file:///tmp/hi", "javascript:alert(1)", "http://a.com", "https://localhost/test",
                      "https://user@example.org", "https://127.0.0.1", "https://[::1]", "https://a.local",
                      "https://a.com:3000", "https://server.internal", "https://2130706433"])
    func neverTrustPageLinks(_ link: String) {
        #expect(WebLookup.source(link) == nil)
    }

    @Test func onlyStructuredCitationsProduceClickableText() throws {
        let api = try #require(WebLookup(.web, query: "Test"))
        func reply(_ url: String, _ end: Int, searched: Bool = true) throws -> Data {
            let ann: [String: Any] = ["type": "url_citation", "start_index": 3, "end_index": end, "url": url, "title": "Example"]
            let part: [String: Any] = ["type": "output_text", "text": "中文🙂[1] [evil](file:///tmp)", "annotations": [ann]]
            let output: [[String: Any]] = [["type": "web_search_call", "status": searched ? "completed" : "failed"],
                                           ["type": "message", "role": "assistant", "content": [part]]]
            return try JSONSerialization.data(withJSONObject: ["status": "completed", "output": output])
        }
        let url = "https://www.example.org/article"
        let v = try api.parse(reply(url, 6))
        #expect(v.runs.compactMap(\.link) == [URL(string: url)!])
        #expect(String(v.characters).hasPrefix("中文🙂 [www.example.org]"))
        #expect(throws: URLError.self) { try api.parse(reply("file:///tmp", 6)) }
        #expect(throws: URLError.self) { try api.parse(reply(url, 600)) }
        #expect(throws: URLError.self) { try api.parse(reply(url, 6, searched: false)) }
        #expect(throws: URLError.self) { try api.parse(Data("{}".utf8)) }
    }

    @Test func wikipediaExcerptIsPlainText() throws {
        let wiki = try #require(WebLookup(.wikipedia, query: "Swift"))
        let fixture = #"{"pages":[{"title":"Swift","key":"Swift_(programming_language)","excerpt":"<b>Swift</b> &amp; macOS"}]}"#
        let result = try wiki.parse(Data(fixture.utf8))
        #expect(String(result.characters) == "Swift\nSwift & macOS")
        #expect(result.runs.compactMap(\.link).first?.host == "en.wikipedia.org")
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["COOK_TEST_PUBLIC_SEARCH"] == "1"))
    func publicWikipedia() async throws {
        let query = try #require(WebLookup(.wikipedia, query: "Swift programming language"))
        let text = try await query.run()
        #expect(String(text.characters).contains("Swift"))
        #expect(text.runs.compactMap(\.link).contains { $0.host == "en.wikipedia.org" })
    }
}
