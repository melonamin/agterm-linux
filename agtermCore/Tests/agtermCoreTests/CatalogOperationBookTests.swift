import Foundation
import Testing
@testable import agtermCore

@MainActor
struct CatalogOperationBookTests {
    private final class Host: CatalogOperationHost {
        let store = AppStore(persistence: PersistenceStore(directory: FileManager.default.temporaryDirectory
            .appendingPathComponent("agts-book-\(UUID().uuidString)")), paneFinalizer: nil, headless: true)
        lazy var hub = CatalogHub(epoch: "e1", staleTimeout: 30) { [unowned self] in
            CatalogFixture.snapshot(store.workspaces.map { CatalogWorkspace(id: $0.id, name: $0.name, sessions: []) })
        }
        var refusal: String?
        var runs = 0
        var answer: (AppStore) -> ControlResponse = { store in
            store.addWorkspace(name: "w\(store.workspaces.count)")
            return ControlResponse(ok: true)
        }

        var operationStore: AppStore? { store }
        var operationHub: CatalogHub { hub }
        func operationRefusal(_ request: ControlRequest) -> String? { refusal }
        func runOperation(_ request: ControlRequest) async -> ControlResponse {
            runs += 1
            return answer(store)
        }
    }

    private let host = Host()
    private let book = CatalogOperationBook()

    private func request(_ cmd: Command = .workspaceNew, opID: String = "op-1", epoch: String = "e1") -> ControlRequest {
        var args = ControlArgs()
        args.opID = opID
        args.epoch = epoch
        return ControlRequest(cmd: cmd, args: args)
    }

    @Test func callbackOperationRecordsAndReplaysWithoutAnExecutorHop() {
        var first: ControlResponse?
        let run: @MainActor (ControlRequest, @escaping @MainActor (ControlResponse) -> Void) -> Void = { _, done in
            host.runs += 1
            done(host.answer(host.store))
        }
        book.serve(request(), opID: "op-1", host: host, run: run, completion: { first = $0 })
        #expect(first?.result?.receipt?.outcome == .applied)
        var repeated: ControlResponse?
        book.serve(request(), opID: "op-1", host: host, run: run, completion: { repeated = $0 })
        #expect(repeated?.result?.receipt == first?.result?.receipt)
        #expect(host.runs == 1)
    }

}
