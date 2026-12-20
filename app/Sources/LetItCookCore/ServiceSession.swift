import Foundation

/// Keep credentials and submitted text on the selected route. No cookie jar,
/// URL cache, saved passwords or redirects. Owners invalidate one-off sessions.
public final class ServiceSession: NSObject, URLSessionTaskDelegate {
    public static func make(timeout: TimeInterval = 35) -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = timeout
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        return URLSession(configuration: config, delegate: ServiceSession(), delegateQueue: nil)
    }

    public func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                           newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
