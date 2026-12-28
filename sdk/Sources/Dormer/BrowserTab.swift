import AppKit
import CDormer
import WebKit

/// Owns one tab in the process-wide runtime. Retain the tab while displaying its view.
@MainActor
public final class BrowserTab {
    public let id: String
    public private(set) var view: WKWebView?

    /// `options` takes any other argument of `preview_open` under its own name, such as `["popups": true]`,
    /// and wins over the parameter of that name. The tab names itself.
    public init(url: URL, width: Int = 1024, height: Int = 768, root: URL? = nil,
                profile: UUID? = nil, lockOrigin: Bool = false, options: [String: Any] = [:]) throws {
        let key = UUID().uuidString
        var args: [String: Any] = ["width": width, "height": height, "lockOrigin": lockOrigin]
        if let root {
            guard root.isFileURL else { throw DormerError(tool: "preview_open", message: "Expected a directory URL") }
            args["root"] = root.path
        }
        if let profile { args["profile"] = profile.uuidString }
        args.merge(options) { $1 }
        args["tabId"] = key
        args["url"] = url.absoluteString
        try DormerRuntime.call("preview_open", args)
        let address = Array(key.utf8).withUnsafeBufferPointer { dormer_view($0.baseAddress, $0.count) }
        guard let pointer = UnsafeRawPointer(bitPattern: UInt(address)) else {
            _ = try? DormerRuntime.call("preview_close", ["tabId": key])
            throw DormerError(tool: "preview_open", message: "Missing native view")
        }
        id = key
        view = Unmanaged<WKWebView>.fromOpaque(pointer).takeUnretainedValue()
    }

    public func attach(to container: NSView) throws {
        guard let view else { throw DormerError(tool: "attach", message: "Tab is closed") }
        mount(view, in: container)
    }

    func mount(_ view: WKWebView, in container: NSView) {
        view.removeFromSuperview()
        view.frame = container.bounds
        view.autoresizingMask = [.width, .height]
        container.addSubview(view)
    }

    /// Bind the tab ID for WebKit operations and observations.
    @discardableResult
    public func call(_ tool: String, _ arguments: [String: Any] = [:]) throws -> [String: Any] {
        guard view != nil else { throw DormerError(tool: tool, message: "Tab is closed") }
        let preview = tool.hasPrefix("preview_") && !["preview_open", "preview_close", "preview_check", "preview_compare"].contains(tool)
        guard preview || ["scene_query", "scene_audit", "scene_render"].contains(tool) else {
            throw DormerError(tool: tool, message: "Expected an operation on an existing tab")
        }
        var args = arguments
        // The one tool here that is about no tab.
        if tool != "preview_profiles" { args["tabId"] = id }
        return try DormerRuntime.call(tool, args)
    }

    public func navigate(to url: URL) throws {
        try call("preview_navigate", ["url": url.absoluteString])
    }

    public func capturePNG() throws -> Data {
        let result = try call("preview_capture")
        guard let image = result["screenshot"] as? [String: Any], let encoded = image["data"] as? String,
              let data = Data(base64Encoded: encoded) else {
            throw DormerError(tool: "preview_capture", message: "Invalid inline PNG")
        }
        return data
    }

    /// Close deterministically before releasing the owning window or controller.
    public func close() throws {
        guard view != nil else { return }
        try DormerRuntime.call("preview_close", ["tabId": id])
        view = nil
    }

    deinit {
        let key = id
        if view != nil {
            Task { @MainActor in _ = try? DormerRuntime.call("preview_close", ["tabId": key]) }
        }
    }
}
