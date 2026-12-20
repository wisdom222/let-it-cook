import Foundation

/// One explicit text query. No shared session, cookies, task history or actions.
public struct WebLookup: Equatable, Sendable {
    public enum Service: String, Sendable { case wikipedia = "Wikipedia", web = "OpenAI Web Search" }
    public let service: Service
    public let query: String
    public private(set) var followUp = false
    public init?(_ service: Service, query: String) {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, q.unicodeScalars.count <= 256, q.rangeOfCharacter(from: .controlCharacters) == nil,
              MemoryStore.clean(q) != nil, !q.split(whereSeparator: \.isWhitespace).contains(where: { MemoryStore.looksSecret(String($0)) })
        else { return nil }
        self.service = service
        self.query = q
    }

    private var wiki: URL {
        let chinese = query.range(of: #"[一-鿿]"#, options: .regularExpression) != nil
        return URL(string: chinese ? "https://zh.wikipedia.org" : "https://en.wikipedia.org")!
    }

    func request(key: String?) throws -> URLRequest {
        if service == .wikipedia {
            var u = URLComponents(url: wiki.appending(path: "w/rest.php/v1/search/page"), resolvingAgainstBaseURL: false)!
            u.queryItems = [.init(name: "q", value: query), .init(name: "limit", value: "3")]
            var req = URLRequest(url: u.url!)
            req.setValue("LetItCook/0.1 (https://github.com/wisdom222/let-it-cook)", forHTTPHeaderField: "User-Agent")
            return req
        }
        guard let key, !key.isEmpty else { throw URLError(.userAuthenticationRequired) }
        var req = URLRequest(url: URL(string: "https://api.openai.com/v1/responses")!)
        req.httpMethod = "POST"
        req.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let focus = followUp ? "Prefer a primary source with an explicit statement of the facts. " : ""
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "model": "gpt-5.4", "tools": [["type": "web_search"]], "tool_choice": "required", "max_tool_calls": 1,
            "store": false, "include": ["web_search_call.results"], "input": query,
            "instructions": focus + "Answer briefly in the user's language. Cite each claim inline. Keep figures and units exact. Say when sources conflict or lack evidence."
        ])
        return req
    }

    public func run(key: String? = nil) async throws -> AttributedString {
        try await report(key: key).text
    }

    public func report(key: String? = nil) async throws -> Report {
        try Task.checkCancellation()
        let session = ServiceSession.make()
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(for: request(key: key))
        guard let http = response as? HTTPURLResponse, http.statusCode == 200, http.expectedContentLength <= 262144
        else { throw URLError(.badServerResponse) }
        var data = Data()
        for try await byte in bytes {
            guard data.count < 262144 else { throw URLError(.dataLengthExceedsMaximum) }
            data.append(byte)
        }
        try Task.checkCancellation()
        return try review(data)
    }

    /// Only provider annotations create links. Never render returned Markdown or HTML.
    static func source(_ s: String) -> URL? {
        guard s.utf8.count <= 2048, let u = URL(string: s, encodingInvalidCharacters: false),
              u.scheme == "https", u.user == nil, u.password == nil, u.port == nil,
              let h = u.host?.lowercased(), h.utf8.count <= 253,
              h.range(of: #"^(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}$"#, options: .regularExpression) != nil,
              ![".local", ".internal", ".localhost", ".home", ".lan", ".invalid", ".onion"].contains(where: h.hasSuffix)
        else { return nil }
        return u
    }

    public struct Report: Sendable {
        public let text: AttributedString
        public let citations: [Citation]
        public let next: WebLookup?
    }

    /// Compare wording in the returned excerpt. A link alone cannot establish a fact.
    public struct Citation: Sendable {
        public enum Check: String, Sendable {
            case linkOnly = "Link only"
            case same = "Wording matches"
            case insufficient = "No clear match"
            case different = "Figures or units differ"
        }
        public let url: URL
        public let claim: String
        public let excerpt: String?
        public let check: Check

        init(url: URL, claim: String, lines: [Line]) {
            self.url = url
            self.claim = Line.sentences(claim).last ?? ""
            let statement = Line(self.claim)
            var match: String?
            if statement.context.joined().filter(\.isLetter).count >= 3 {
                for line in lines where line.context == statement.context {
                    if line.amounts != statement.amounts {
                        check = .different
                        excerpt = line.text
                        return
                    }
                    match = line.text
                }
            }
            check = match != nil ? .same : lines.isEmpty ? .linkOnly : .insufficient
            excerpt = match ?? lines.first?.text
        }

        struct Line {
            let text: String
            let context: [String]
            let amounts: [String]

            static func sentences(_ text: String) -> [String] {
                text.replacingOccurrences(of: #"\.\s*$|(?<!\b[A-Za-z]\.[A-Za-z])(?<!\b[A-Z][a-z]{0,3})\.(?=\s)|[。\r]"#, with: "\n", options: .regularExpression)
                    .split(separator: "\n").map { $0.split(whereSeparator: \.isWhitespace).joined(separator: " ") }
                    .filter { !$0.isEmpty }
            }

            // Leave product names, dates, qualifiers and unrecognized units in context.
            private static let quantity = try! NSRegularExpression(pattern:
                #"(?<![a-zA-Z\d.])(?:[$€£¥]\s*\d+(?:[.,]\d+)*|[-+]?\d+(?:[.,]\d+)*\s*(?:%|°[CF]|[kKMGTP]?i?[Bb]|[kMG]?Hz|[mk]?g|[cmk]?m|ms|min|h|s|nits|分钟|小时|秒|千克|克|米|公里|千米|瓦|尼特|[美欧万亿]?元)(?![A-Za-z]))"#)
            init(_ text: String) {
                self.text = text
                let s = text.folding(options: .widthInsensitive, locale: nil).replacingOccurrences(of: "−", with: "-")
                var pieces = [String](), values = [String](), start = s.startIndex
                for match in Self.quantity.matches(in: s, range: NSRange(s.startIndex..., in: s)) {
                    guard let r = Range(match.range, in: s) else { continue }
                    pieces.append(String(s[start..<r.lowerBound]))
                    values.append(String(s[r].filter { !$0.isWhitespace }))
                    start = r.upperBound
                }
                context = pieces + [String(s[start...])]
                amounts = values
            }
        }
    }

    func review(_ data: Data) throws -> Report {
        typealias Object = [String: Any]
        let json = try JSONSerialization.jsonObject(with: data) as? Object
        var result = AttributedString()
        var citations = [Citation]()
        func link(_ title: String, _ url: URL) {
            var label = AttributedString(title)
            label.link = url
            result += label
        }
        if service == .wikipedia {
            for page in (json?["pages"] as? [Object] ?? []).prefix(3) {
                guard let title = page["title"] as? String, !title.isEmpty,
                      let key = page["key"] as? String, !key.isEmpty, key != ".", key != ".." else { continue }
                if !result.characters.isEmpty { result += AttributedString("\n\n") }
                link(String(title.prefix(120)), wiki.appending(path: "wiki").appending(component: key))
                if let snippet = page["excerpt"] as? String {
                    let plain = snippet.replacingOccurrences(of: "<[^>]*>", with: "", options: .regularExpression)
                        .replacingOccurrences(of: "&quot;", with: "\"").replacingOccurrences(of: "&#039;", with: "'")
                        .replacingOccurrences(of: "&amp;", with: "&")
                    result += AttributedString("\n" + plain.prefix(300))
                }
            }
        } else if let output = json?["output"] as? [Object], json?["status"] as? String == "completed",
                  let index = output.lastIndex(where: { $0["type"] as? String == "message" && $0["role"] as? String == "assistant" }),
                  let parts = output[index]["content"] as? [Object], parts.count == 1, let part = parts.first,
                  part["type"] as? String == "output_text", let text = part["text"] as? String, !text.isEmpty,
                  text.utf8.count <= 32768, let refs = part["annotations"] as? [Object], (1...32).contains(refs.count) {
            let calls = output[..<index].filter { $0["type"] as? String == "web_search_call" && $0["status"] as? String == "completed" }
            guard !calls.isEmpty else { throw URLError(.cannotParseResponse) }
            let cited = Set(refs.compactMap { $0["url"] as? String })
            var snippets = [String: [Citation.Line]](), seen = [String: Set<String>]()
            for call in calls {
                for row in call["results"] as? [Object] ?? [] where row["type"] as? String == "text_result" {
                    if let url = row["url"] as? String, cited.contains(url), let s = row["snippet"] as? String,
                       s.utf8.count <= 4096, seen[url, default: []].insert(s).inserted {
                        snippets[url, default: []] += Citation.Line.sentences(s).map(Citation.Line.init)
                    }
                }
            }
            var offset = 0, cursor = text.startIndex, claim = ""
            func position(_ value: Any?) -> Int? {
                guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
                return n as? Int
            }
            for ref in refs.sorted(by: { ($0["start_index"] as? Int ?? 0) < ($1["start_index"] as? Int ?? 0) }) {
                guard ref["type"] as? String == "url_citation", let raw = ref["url"] as? String,
                      let url = Self.source(raw), let start = position(ref["start_index"]), let end = position(ref["end_index"]),
                      start >= offset, end > start, end <= text.utf8.count,
                      let a = text.unicodeScalars.index(cursor, offsetBy: start - offset, limitedBy: text.endIndex),
                      let b = text.unicodeScalars.index(a, offsetBy: end - start, limitedBy: text.endIndex),
                      String.Index(a, within: text) != nil, String.Index(b, within: text) != nil
                else { throw URLError(.cannotParseResponse) }
                let marker = text[a..<b].trimmingCharacters(in: .whitespacesAndNewlines)
                let label = marker.range(of: #"^\(?\s*\[(?:[\d, ]+\]|[^\]\n]*\]\(https?://\S+\))\s*\)?$"#, options: .regularExpression) != nil
                let fragment = String(text[cursor..<(label ? a : b)])
                result += AttributedString(fragment)
                if fragment.contains(where: { $0.isLetter || $0.isNumber }) {
                    // Parentheses around a group of citations can be outside their annotated ranges.
                    claim = fragment.replacingOccurrences(of: #"^\s*[)）]|[(（]\s*$"#, with: "", options: .regularExpression)
                }
                guard !claim.isEmpty else { throw URLError(.cannotParseResponse) }
                citations.append(Citation(url: url, claim: claim, lines: snippets[raw] ?? []))
                link(" [\(citations.count) · \(url.host!)]", url)
                offset = end
                cursor = b
            }
            result += AttributedString(String(text[cursor...]))
        }
        guard !result.characters.isEmpty else { throw URLError(.cannotParseResponse) }
        var next: WebLookup?
        if !followUp, citations.contains(where: { $0.check == .linkOnly || $0.check == .insufficient }) {
            next = self
            next?.followUp = true
        }
        return Report(text: result, citations: citations, next: next)
    }
}
