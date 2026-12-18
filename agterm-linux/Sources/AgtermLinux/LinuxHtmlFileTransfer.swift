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

    func handlePageDrop(_ drop: OpaquePointer, event: OpaquePointer, start: Bool) {
        let none = GdkDragAction(rawValue: 0)
        guard let wait = fileWait, !fileBusy, onScreen, let formats = gdk_drop_get_formats(drop) else {
            if start { gdk_drop_finish(drop, none) }
            return
        }
        guard start else { return gdk_drop_status(drop, GDK_ACTION_COPY, GDK_ACTION_COPY) }
        var x = 0.0, y = 0.0
        gdk_event_get_position(event, &x, &y)
        if let native = gtk_widget_get_native(W(webView)) {
            gtk_widget_translate_coordinates(W(native), W(webView), x, y, &x, &y)
        }
        let zoom = webkit_web_view_get_zoom_level(cast(webView))
        let pending = PageDrop(page: self, wait: wait, point: (x / zoom, y / zoom))
        let files = gdk_content_formats_contain_gtype(formats, gdk_file_list_get_type()) != 0
        gdk_drop_read_value_async(drop, files ? gdk_file_list_get_type() : gdk_texture_get_type(), 0, nil, { source, result, data in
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
                page.takeFiles(offer, wait: pending.wait, point: pending.point)
                gdk_drop_finish(drop, GDK_ACTION_COPY)
            }
        }, Unmanaged.passRetained(pending).toOpaque())
    }

    func takeFiles(_ offer: PasteOffer, wait: LinuxHtmlBridgeReply, point: (Double, Double)?) {
        guard fileWait === wait, !fileBusy, onScreen, !closed, let slot = store?.htmlOverlaySlot(id) else { return }
        switch offer.action {
        case .urls where !offer.fileURLs.isEmpty, .image: break
        default: return
        }
        let remote = overlay.replicaOf != nil || controller?.replicaPages[id] != nil
        let host = remote ? slot.session.remoteHost : nil
        guard !remote || host != nil else { return }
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
