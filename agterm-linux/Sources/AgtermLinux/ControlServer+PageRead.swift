import CGtk
import CWebKit
import Foundation
import agtermCore

extension ControlServer {
    // Only the socket worker waits. WebKit finishes on the GLib thread and owns the reply until then.
    func readOverlayPage(_ request: ControlRequest) -> ControlResponse {
        let reply = PageReply(request)
        runOnMain { MainActor.assumeIsolated { reply.start() } }
        guard reply.ready.wait(timeout: .now() + 5) == .success else {
            return ControlResponse(ok: false, error: OverlayHtmlError.pageNoAnswer)
        }
        return reply.response
    }
}

private final class PageReply: @unchecked Sendable {
    let ready = DispatchSemaphore(value: 0)
    let request: ControlRequest
    var response = ControlResponse(ok: false, error: OverlayHtmlError.pageUnreadable)
    private var sessionID: UUID?
    private var source: HtmlSource?
    private var text: Bool { request.args?.visibleText == true }

    init(_ request: ControlRequest) { self.request = request }

    @MainActor private func fail(_ message: String) {
        response = ControlResponse(ok: false, error: message)
        ready.signal()
    }

    @MainActor func start() {
        let pane = request.args?.pane.flatMap(OverlayPane.init(controlName:))
        if request.args?.pane != nil && pane == nil { return fail(PaneOverlayError.invalidPane) }
        let controller: AppController
        switch ControlServer.route(for: request) {
        case .failure(let error): return fail(error)
        case .controller(nil): return fail("no controller")
        case .controller(let owner?): controller = owner
        }
        let id: UUID
        switch controller.resolveSessionResponse(request.target) {
        case .failure(let error): response = error; ready.signal(); return
        case .success(let resolved): id = resolved
        }
        sessionID = id
        let store = controller.store
        if store.session(withID: id)?.remoteOverlays.slot(pane)?.page != nil { return fail(OverlayHtmlError.pageElsewhere) }
        let page: HtmlOverlay
        switch store.htmlOverlay(id, pane: pane) {
        case .success(let found): page = found
        case .failure(let failure): return fail(failure.message)
        }
        switch page.source {
        case .file, .url: source = page.source
        default: return fail(OverlayHtmlError.pageKind)
        }
        switch page.loadState {
        case .loaded: break
        case .loading: return fail(OverlayHtmlError.pageNotLoaded)
        case .failed: return fail(OverlayHtmlError.pageFailed(page.loadError))
        }
        guard let view = LinuxHtmlOverlayRegistry.shared.existing(page.id) else { return fail(OverlayHtmlError.notRealized) }
        // Prototype getters also work when named form elements shadow document properties.
        let script = """
        (() => {
        const text = \(text), max = \(ControlPageDocument.maxBytes);
        const get = (proto, name, target) => Object.getOwnPropertyDescriptor(proto, name).get.call(target);
        const root = get(Document.prototype, 'documentElement', document);
        const page = get(Document.prototype, 'body', document);
        const body = text ? (page ? get(HTMLElement.prototype, 'innerText', page) : '')
            : (root ? get(Element.prototype, 'outerHTML', root) : '');
        const bytes = new TextEncoder().encode(body).length;
        return {url: get(Document.prototype, 'URL', document), title: get(Document.prototype, 'title', document), bytes,
            body: bytes > max ? null : body};
        })()
        """
        webkit_web_view_evaluate_javascript(cast(view.webView), script, -1, "agterm-read", nil, nil, { object, result, data in
            guard let data else { return }
            let reply = Unmanaged<PageReply>.fromOpaque(data).takeRetainedValue()
            defer { reply.ready.signal() }
            guard let object, let value = webkit_web_view_evaluate_javascript_finish(cast(OpaquePointer(object)), result, nil) else { return }
            defer { g_object_unref(RAW(value)) }
            guard let json = jsc_value_to_json(value, 0) else { return }
            defer { g_free(json) }
            reply.decode(Data(String(cString: json).utf8))
        }, Unmanaged.passRetained(self).toOpaque())
    }

    private func decode(_ data: Data) {
        guard let source, let fields = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let bytes = fields["bytes"] as? Int, let url = fields["url"] as? String else { return }
        guard let body = fields["body"] as? String else {
            response = ControlResponse(ok: false, error: OverlayHtmlError.pageTooLarge(bytes, text: text))
            return
        }
        let title = fields["title"] as? String
        var result = ControlResult(id: sessionID?.uuidString)
        result.document = ControlPageDocument(page: source.linuxPageAddress(url), title: title == "" ? nil : title,
                                              html: text ? nil : body, text: text ? body : nil)
        response = ControlResponse(ok: true, result: result)
    }
}

extension HtmlSource {
    // Decode the URL captured with the DOM, even if WebKit has navigated again since the read.
    func linuxPageAddress(_ address: String) -> String {
        guard case .file(let path, let root) = self else { return address }
        guard let root, let uri = URLComponents(string: address), uri.scheme == "agterm-file" else { return path }
        return URL(fileURLWithPath: root).appendingPathComponent(String(uri.path.dropFirst())).path
    }
}
