import AppKit

@MainActor final class PrivateWorkspace {
    private static var bundleURL: URL? {
        Bundle.main.builtInPlugInsURL?.appendingPathComponent("CangyeWorkspace.bundle")
    }
    static var available: Bool {
        #if CANGYE_WORKSPACE
        if #available(macOS 15.0, *), let url = bundleURL {
            return Bundle(url: url)?.executableURL.map { FileManager.default.isExecutableFile(atPath: $0.path) } == true
        }
        #endif
        return false
    }

    #if CANGYE_WORKSPACE
    private var controller: SYCangyeHosting?
    #endif
    var canLeave: Bool {
        #if CANGYE_WORKSPACE
        return controller?.canLeave ?? true
        #else
        return true
        #endif
    }
    private var closing: [() -> Void]?
    private(set) var visible = false

    func present(in parent: NSView, request: Data, onReturn: @escaping (Bool, Bool) -> Void) throws {
        #if CANGYE_WORKSPACE
        guard Self.available, !visible, closing == nil, let url = Self.bundleURL, let bundle = Bundle(url: url)
        else { throw CocoaError(.executableNotLoadable) }
        if controller == nil {
            try bundle.loadAndReturnError()
            guard let type = bundle.principalClass as? SYCangyeHosting.Type else { throw CocoaError(.executableNotLoadable) }
            controller = type.init()
        }
        guard let controller else { throw CocoaError(.executableNotLoadable) }
        let view = controller.workspaceView
        view.frame = parent.bounds
        view.autoresizingMask = [.width, .height]
        controller.present(request, onReturn: onReturn)
        parent.addSubview(view)
        visible = true
        #else
        throw CocoaError(.executableNotLoadable)
        #endif
    }

    func close(_ done: @escaping () -> Void) {
        #if CANGYE_WORKSPACE
        if closing != nil { closing?.append(done); return }
        if visible, let controller {
            closing = [done]
            controller.lockAndClose { [weak self] in
                Task { @MainActor in
                    guard let self else { return }
                    self.controller?.workspaceView.removeFromSuperview()
                    self.visible = false
                    let actions = self.closing ?? []
                    self.closing = nil
                    actions.forEach { $0() }
                }
            }
            return
        }
        #endif
        done()
    }
}
