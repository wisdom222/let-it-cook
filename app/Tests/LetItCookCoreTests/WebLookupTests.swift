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
        #expect(json["include"] as? [String] == ["web_search_call.results"])
        #expect(json["max_tool_calls"] as? Int == 1)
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
        let v = try api.review(reply(url, 6)).text
        #expect(v.runs.compactMap(\.link) == [URL(string: url)!])
        #expect(String(v.characters).hasPrefix("中文🙂 [1 · www.example.org]"))
        #expect(throws: URLError.self) { try api.review(reply("file:///tmp", 6)) }
        #expect(throws: URLError.self) { try api.review(reply(url, 600)) }
        #expect(throws: URLError.self) { try api.review(reply(url, 6, searched: false)) }
        #expect(throws: URLError.self) { try api.review(Data("{}".utf8)) }
    }

    @Test func wikipediaExcerptIsPlainText() throws {
        let wiki = try #require(WebLookup(.wikipedia, query: "Swift"))
        let fixture = #"{"pages":[{"title":"Swift","key":"Swift_(programming_language)","excerpt":"<b>Swift</b> &amp; macOS"}]}"#
        let result = try wiki.review(Data(fixture.utf8)).text
        #expect(String(result.characters) == "Swift\nSwift & macOS")
        #expect(result.runs.compactMap(\.link).first?.host == "en.wikipedia.org")
    }

    @Test func citationRangesCannotSplitCharactersOrDeleteFactsInBrackets() throws {
        let api = try #require(WebLookup(.web, query: "Release"))
        func annotated(_ text: String, _ start: Any, _ end: Any) throws -> AttributedString {
            let ref: [String: Any] = ["type": "url_citation", "url": "https://example.org/", "start_index": start, "end_index": end]
            let part: [String: Any] = ["type": "output_text", "text": text, "annotations": [ref]]
            let rows: [[String: Any]] = [["type": "web_search_call", "status": "completed"],
                                         ["type": "message", "role": "assistant", "content": [part]]]
            return try api.review(JSONSerialization.data(withJSONObject: ["status": "completed", "output": rows])).text
        }
        let statement = "[Update] Support ends in December."
        #expect(try String(annotated(statement, 0, statement.unicodeScalars.count).characters).contains(statement))
        #expect(throws: URLError.self) { try annotated("A👩🏽‍💻 works.", 2, 3) }
        #expect(throws: URLError.self) { try annotated("A👩🏽‍💻 works.", 1, 1) }
        #expect(throws: URLError.self) { try annotated("[1]", 0, 3) }
        #expect(throws: URLError.self) { try annotated("A[1]", true, 4) }
    }

    @Test func compareOnlySnippetsFromTheExactCitedURLAndOfferOnePaidRecheck() throws {
        let search = try #require(WebLookup(.web, query: "Kit specs"))
        let url = "https://www.example.org/kit"
        let claim = "The kit includes 16 GB."
        func report(_ lookup: WebLookup, _ snippets: [String], path: String = "") throws -> WebLookup.Report {
            let rows = snippets.map { ["type": "text_result", "url": url + path, "snippet": $0] }
            let tool: [String: Any] = ["type": "web_search_call", "status": "completed", "results": rows]
            let n = claim.unicodeScalars.count
            let ref: [String: Any] = ["type": "url_citation", "url": url, "start_index": n, "end_index": n + 3]
            let part: [String: Any] = ["type": "output_text", "text": claim + "[1]", "annotations": [ref]]
            let answer: [String: Any] = ["type": "message", "role": "assistant", "content": [part]]
            return try lookup.review(JSONSerialization.data(withJSONObject: ["status": "completed", "output": [tool, answer]]))
        }
        let matches = try report(search, ["Details. " + claim])
        #expect(matches.citations.first?.check == .same && matches.next == nil)
        let missing = try report(search, [claim], path: "?edition=older")
        #expect(missing.citations.first?.check == .linkOnly && missing.citations.first?.excerpt == nil)
        let weak = try report(search, ["The box includes 16 GB."])
        #expect(weak.citations.first?.check == .insufficient)
        let different = try report(search, [claim, "The kit includes 16 MB."])
        #expect(different.citations.first?.check == .different && different.next == nil)
        let next = try #require(weak.next)
        #expect(next.service == .web && next.query == search.query && next.followUp)
        #expect(try report(next, []).next == nil)
        let body = try #require(next.request(key: "fixture").httpBody)
        let json = try #require(JSONSerialization.jsonObject(with: body) as? [String: Any])
        #expect(json["input"] as? String == search.query && json["max_tool_calls"] as? Int == 1)
        #expect(!String(decoding: body, as: UTF8.self).contains("16 GB"))
    }

    @Test func measurementComparisonsPreserveSubjectsYearsAndUnits() {
        let url = URL(string: "https://www.example.org/")!
        func check(_ claim: String, _ excerpt: String) -> WebLookup.Citation.Check {
            let lines = WebLookup.Citation.Line.sentences(excerpt).map(WebLookup.Citation.Line.init)
            return WebLookup.Citation(url: url, claim: claim, lines: lines).check
        }
        let text = "2025 年，入门版容量为16 GB。"
        #expect(check(text, "2025 年，入门版容量为16GB。") == .same)
        #expect(check(text, "2025 年，入门版容量为16 Gb。") == .different)
        #expect(check(text, "2024 年，入门版容量为64 GB。") == .insufficient)
        #expect(check(text, "2025 年，专业版容量为64 GB。") == .insufficient)
        #expect(check("The load is 0.12 kg.", "The load is 1.2 kg.") == .different)
        #expect(check("The load is 0.12 kg.", "The load is not 0.12 kg.") == .insufficient)
        #expect(check("The load is 0.12 kg.", "The load is 0.12 kg or less.") == .insufficient)
        #expect(check("磁盘为1TB，内存为16GB。", "磁盘为1 TB，内存为６４ＧＢ。") == .different)
        #expect(check("The U.S. kit costs $200.", "The U.K. kit costs $200.") == .insufficient)
        #expect(check("Kit 1 is 10 kg; shipping is $10.", "Kit 2 is 10 kg; shipping is $10.") == .insufficient)
        #expect(check("The kit has 16 GB.", "The kit has 16 GB?") == .insufficient)
        #expect(check("The low is −5°C.", "The low is -5 °C.") == .same)
    }

    @Test func adjacentReferencesShareTheClaimButKeepSeparateExcerpts() throws {
        let lookup = try #require(WebLookup(.web, query: "Kit specs"))
        let claim = "套装容量为16 GB。"
        let first = "https://example.org/one", second = "https://example.org/two"
        let n = claim.unicodeScalars.count + 1
        let refs: [[String: Any]] = [
            ["type": "url_citation", "url": second, "start_index": n + 4, "end_index": n + 7],
            ["type": "url_citation", "url": first, "start_index": n, "end_index": n + 3],
        ]
        let rows = [["type": "text_result", "url": first, "snippet": claim],
                    ["type": "text_result", "url": second, "snippet": "套装容量为32 GB。"]]
        let part: [String: Any] = ["type": "output_text", "text": claim + "（[1]、[2]）", "annotations": refs]
        let output: [[String: Any]] = [["type": "web_search_call", "status": "completed", "results": rows],
                                       ["type": "message", "role": "assistant", "content": [part]]]
        let answer = try lookup.review(JSONSerialization.data(withJSONObject: ["status": "completed", "output": output]))
        #expect(answer.citations.map(\.check) == [.same, .different])
        #expect(answer.citations.first?.claim == answer.citations.last?.claim)
        #expect(answer.text.runs.compactMap { $0.link?.absoluteString } == [first, second])
        #expect(answer.next == nil)
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["COOK_TEST_PUBLIC_SEARCH"] == "1"))
    func publicWikipedia() async throws {
        let query = try #require(WebLookup(.wikipedia, query: "Swift programming language"))
        let text = try await query.run()
        #expect(String(text.characters).contains("Swift"))
        #expect(text.runs.compactMap(\.link).contains { $0.host == "en.wikipedia.org" })
    }
}
