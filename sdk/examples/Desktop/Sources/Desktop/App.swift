import AppKit
import Dormer
import SwiftUI

@main
@MainActor
final class Desktop: NSObject, NSWindowDelegate {
    private let window: NSWindow
    private let tab: BrowserTab

    init(url: URL) throws {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 900, height: 600),
                          styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        tab = try BrowserTab(url: url)
        super.init()
        window.title = "Dormer"
        window.delegate = self
        try tab.attach(to: window.contentView!)
    }

    func windowWillClose(_ notification: Notification) {
        NSApp.stop(nil)
    }

    static func main() throws {
        let app = NSApplication.shared
        let check = CommandLine.arguments.dropFirst().first == "--check"
        let address = check ? "about:blank" : CommandLine.arguments.dropFirst().first ?? "https://example.org/"
        guard let url = URL(string: address) else { throw URLError(.badURL) }
        let desktop = try Desktop(url: url)
        if check {
            try desktop.verify()
        } else {
            app.setActivationPolicy(.regular)
            desktop.window.center()
            desktop.window.makeKeyAndOrderFront(nil)
            app.activate()
            app.run()
        }
        try desktop.tab.close()
    }

    private func verify() throws {
        let tools = try DormerRuntime.tools()
        precondition(tools.contains { $0["name"] as? String == "film_frames" })
        precondition(tab.view?.superview === window.contentView)
        let result = try tab.call("preview_evaluate", ["expression": "6 * 7"])
        precondition(result["value"] as? Int == 42)
        let initial = try tab.call("scene_query", ["compact": true])
        guard let id = initial["sceneId"] as? String else { preconditionFailure("Missing WebKit scene") }
        try tab.call("preview_evaluate", ["expression": "document.body.innerHTML='<button>Ready</button>'"])
        let delta = try tab.call("scene_query", ["sinceSceneId": id])
        let added = delta["added"] as? [[String: Any]]
        precondition(added?.contains { $0["name"] as? String == "Ready" } == true)
        do {
            try tab.call("preview_run", ["steps": [["act": ["action": "click", "locator": "button"]],
                                                   ["act": ["action": "click", "locator": "#none", "timeoutMs": 200]]]])
            preconditionFailure("A missing target was clicked")
        } catch let error as DormerError {
            let steps = error.result?["steps"] as? [[String: Any]]
            precondition(steps?.map { $0["outcome"] as? String } == ["dispatched", "rejected"])
        }
        let stored = try tab.call("preview_profiles")
        precondition(stored["profiles"] is [Any])
        let other = try BrowserTab(url: URL(string: "about:blank")!, options: ["safari": true, "width": 500, "tabId": "ignored"])
        let agent = try other.call("preview_evaluate", ["expression": "navigator.userAgent"])
        precondition((agent["value"] as? String)?.contains("Version/18.0 Safari") == true && other.view?.bounds.width == 500)
        try other.close()
        let png = try tab.capturePNG()
        precondition(NSImage(data: png) != nil)
        let host = NSHostingView(rootView: BrowserView(tab: tab))
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        guard let view = tab.view else { preconditionFailure("Expected a live view") }
        precondition(view.isDescendant(of: host))
        try tab.close()
        precondition(tab.view == nil && view.superview == nil)
        do {
            _ = try tab.capturePNG()
            preconditionFailure("Closed tab accepted a capture")
        } catch let error as DormerError {
            precondition(error.code == "client" && error.result == nil)
        }
        try DormerRuntime.call("preview_open", ["backend":"scene", "clock":"manual", "url":"about:blank"])
        let scene = try DormerRuntime.sceneView()
        host.addSubview(scene)
        try DormerRuntime.call("clock_step", ["mode":"manual", "frames":1])
        precondition(scene.superview === host && scene.layer?.contents != nil)
        try DormerRuntime.call("preview_close")
        precondition(scene.superview == nil && scene.layer?.contents == nil)
        print("Desktop embedding passed")
    }
}
