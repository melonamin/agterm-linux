import CGtk
import CWebKit
import Foundation
import agtermCore

@MainActor
extension LinuxHtmlOverlayPage {
    // Resolve a top-frame request instead of evaluating JS with a user gesture.
    func installFileWait() {
        addBridgeScript("""
            (() => {
              const send = window.webkit.messageHandlers.agterm;
              let generation = 0;
              const arm = () => {
                const current = ++generation;
                send.postMessage({nonce: '\(bridgeNonce)', files: true}).then(detail => {
                  if (generation !== current) return;
                  window.dispatchEvent(new CustomEvent('agterm:files', {detail}));
                  arm();
                }, () => {});
              };
              window.addEventListener('pagehide', () => generation++);
              window.addEventListener('pageshow', event => { if (event.persisted) arm(); });
              window.addEventListener('DOMContentLoaded', arm, {once: true, capture: true});
            })();
            """, world: nil)
    }

    func retireFileWait() {
        let previous = fileWait
        fileWait = nil
        fileBusy = false
        previous?.finish(data: Data(), error: "document changed")
    }

    // GTK computes the final drag action from registered targets. A legacy motion handler's
    // gdk_drop_status alone is overridden before the source gets an answer.
    func installPageDrop(_ data: gpointer?) -> OpaquePointer? {
        let target = gtk_drop_target_async_new(nil, GDK_ACTION_COPY)
        gtk_event_controller_set_propagation_phase(target, GTK_PHASE_CAPTURE)
        connect(target, "accept", unsafeBitCast(acceptPageDrop, to: GCallback.self), data)
        connect(target, "drop", unsafeBitCast(receivePageDrop, to: GCallback.self), data)
        gtk_widget_add_controller(W(webView), target)
        return target
    }

    func pageDropType(_ formats: OpaquePointer?) -> GType? {
        guard let formats else { return nil }
        if gdk_content_formats_contain_gtype(formats, gdk_file_list_get_type()) != 0
            || gdk_content_formats_contain_mime_type(formats, "text/uri-list") != 0 { return gdk_file_list_get_type() }
        if gdk_content_formats_contain_gtype(formats, gdk_texture_get_type()) != 0,
           gdk_content_formats_contain_gtype(formats, GType(64)) == 0 { return gdk_texture_get_type() }
        return nil
    }

    func handlePageDrop(_ drop: OpaquePointer, x: Double, y: Double) -> gboolean {
        guard let wait = fileWait, !fileBusy, onScreen, let type = pageDropType(gdk_drop_get_formats(drop)) else { return 0 }
        let zoom = webkit_web_view_get_zoom_level(cast(webView))
        let pending = PageDrop(page: self, wait: wait, point: (x / zoom, y / zoom))
        gdk_drop_read_value_async(drop, type, 0, nil, { source, result, data in
            MainActor.assumeIsolated {
                let pending = Unmanaged<PageDrop>.fromOpaque(data!).takeRetainedValue()
                let drop = OpaquePointer(source)
                guard let value = gdk_drop_read_value_finish(drop, result, nil),
                      let page = pending.page, page.fileWait === pending.wait, page.onScreen, !page.fileBusy else {
                    return gdk_drop_finish(drop, GdkDragAction(rawValue: 0))
                }
                let offer: PasteOffer
                if value.pointee.g_type == gdk_file_list_get_type() {
                    offer = PasteOffer(urls: LinuxPasteClipboard.files(value))
                } else {
                    offer = PasteOffer(image: g_value_get_object(value).flatMap { LinuxPasteClipboard.png(OpaquePointer($0)) })
                }
                let accepted = page.takeFiles(offer, wait: pending.wait, point: pending.point)
                gdk_drop_finish(drop, accepted ? GDK_ACTION_COPY : GdkDragAction(rawValue: 0))
            }
        }, Unmanaged.passRetained(pending).toOpaque())
        return 1
    }

    @discardableResult
    func takeFiles(_ offer: PasteOffer, wait: LinuxHtmlBridgeReply, point: (Double, Double)?) -> Bool {
        guard fileWait === wait, !fileBusy, onScreen, !closed, let slot = store?.htmlOverlaySlot(id) else { return false }
        switch offer.action {
        case .urls where !offer.fileURLs.isEmpty, .image: break
        default: return false
        }
        let remote = overlay.replicaOf != nil || controller?.replicaPages[id] != nil
        let host = remote ? slot.session.remoteHost : nil
        guard !remote || host != nil else {
            controller?.showToast("Cannot transfer files without a connection to the page origin")
            return false
        }
        fileBusy = true
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let result = LinuxPasteTransfer.paths(offer, host: host)
            runOnMain { MainActor.assumeIsolated {
                guard let self, self.fileWait === wait else { return }
                self.fileBusy = false
                guard self.onScreen, !self.closed, let current = self.store?.htmlOverlaySlot(self.id),
                      !remote || current.session.remoteHost == host else { return }
                switch result {
                case .failure(let error): self.controller?.showToast(error.reason)
                case .success(let paths):
                    var detail: [String: Any] = ["paths": paths, "kind": point == nil ? "paste" : "drop"]
                    if let point { detail["x"] = point.0; detail["y"] = point.1 }
                    guard let data = try? JSONSerialization.data(withJSONObject: detail) else { return }
                    self.fileWait = nil
                    wait.finish(data: data)
                }
            } }
        }
        return true
    }
}

@MainActor
private final class PageDrop {
    weak var page: LinuxHtmlOverlayPage?
    let wait: LinuxHtmlBridgeReply
    let point: (Double, Double)
    init(page: LinuxHtmlOverlayPage, wait: LinuxHtmlBridgeReply, point: (Double, Double)) {
        self.page = page
        self.wait = wait
        self.point = point
    }
}

private let acceptPageDrop: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> gboolean = { _, drop, data in
    guard let page = htmlPage(data), page.fileWait != nil, page.onScreen, !page.fileBusy else { return 0 }
    return page.pageDropType(gdk_drop_get_formats(drop)) != nil ? 1 : 0
}

private let receivePageDrop: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, Double, Double, gpointer?) -> gboolean = { _, drop, x, y, data in
    guard let drop, let page = htmlPage(data) else { return 0 }
    return page.handlePageDrop(drop, x: x, y: y)
}
