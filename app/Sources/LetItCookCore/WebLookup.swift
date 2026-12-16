import Foundation

/// One explicit text query. No shared session, cookies, task history or actions.
public struct WebLookup: Equatable, Sendable {
    public enum Service: String, Sendable { case wikipedia = "Wikipedia", web = "OpenAI Web Search" }
    public let service: Service
    public let query: String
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
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "model": "gpt-5.4", "tools": [["type": "web_search"]], "tool_choice": "required", "store": false,
            "input": query, "instructions": "Answer briefly in the user's language, citing sources inline."
        ])
        return req
    }

    public func run(key: String? = nil) async throws -> AttributedString {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 35
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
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
        return try parse(data)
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

    func parse(_ data: Data) throws -> AttributedString {
        typealias Object = [String: Any]
        let json = try JSONSerialization.jsonObject(with: data) as? Object
        var result = AttributedString()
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
                  output.contains(where: { $0["type"] as? String == "web_search_call" && $0["status"] as? String == "completed" }),
                  let message = output.last(where: { $0["type"] as? String == "message" && $0["role"] as? String == "assistant" }),
                  let part = (message["content"] as? [Object])?.first(where: { $0["type"] as? String == "output_text" }),
                  let text = part["text"] as? String, !text.isEmpty, text.utf8.count <= 32768,
                  let refs = part["annotations"] as? [Object], (1...32).contains(refs.count) {
            let scalars = text.unicodeScalars
            var offset = 0
            for ref in refs.sorted(by: { ($0["start_index"] as? Int ?? 0) < ($1["start_index"] as? Int ?? 0) }) {
                guard ref["type"] as? String == "url_citation", let raw = ref["url"] as? String,
                      let url = Self.source(raw), let start = ref["start_index"] as? Int, let end = ref["end_index"] as? Int,
                      start >= offset, end >= start, end <= scalars.count else { throw URLError(.cannotParseResponse) }
                let marker = String(scalars.dropFirst(start).prefix(end - start))
                let isMarker = marker.contains("](") || marker.hasPrefix("[")
                result += AttributedString(String(scalars.dropFirst(offset).prefix((isMarker ? start : end) - offset)))
                link(" [\(url.host!)]", url)
                offset = end
            }
            result += AttributedString(String(scalars.dropFirst(offset)))
        }
        guard !result.characters.isEmpty else { throw URLError(.cannotParseResponse) }
        return result
    }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
