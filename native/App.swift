import Cocoa
import WebKit
import UniformTypeIdentifiers
import CryptoKit
import Darwin

final class LibraryWebView: WKWebView {
    var libraryOrigin: URL?
    private func fileURLs(_ sender: NSDraggingInfo) -> [URL] {
        guard url?.host == "127.0.0.1", url?.port == libraryOrigin?.port else { return [] }
        return (sender.draggingPasteboard.readObjects(forClasses:[NSURL.self],options:[.urlReadingFileURLsOnly:true]) as? [URL]) ?? []
    }
    private func indicate(_ active: Bool) {
        evaluateJavaScript("window.dispatchEvent(new CustomEvent('native-drag-state',{detail:{active:\(active)}}))",completionHandler:nil)
    }
    override func draggingEntered(_ sender:NSDraggingInfo)->NSDragOperation {
        if !fileURLs(sender).isEmpty { indicate(true);return .copy }
        return super.draggingEntered(sender)
    }
    override func draggingUpdated(_ sender:NSDraggingInfo)->NSDragOperation {
        return fileURLs(sender).isEmpty ? super.draggingUpdated(sender) : .copy
    }
    override func draggingExited(_ sender:NSDraggingInfo?){ indicate(false);super.draggingExited(sender) }
    override func prepareForDragOperation(_ sender:NSDraggingInfo)->Bool {
        let count=fileURLs(sender).count
        return count==0 ? super.prepareForDragOperation(sender) : count<=1000
    }
    override func performDragOperation(_ sender:NSDraggingInfo)->Bool {
        let urls=fileURLs(sender);indicate(false)
        if urls.isEmpty { return super.performDragOperation(sender) }
        guard urls.count<=1000 else{return false}
        guard let data=try? JSONSerialization.data(withJSONObject:["paths":urls.map{$0.path}]),let json=String(data:data,encoding:.utf8) else{return false}
        evaluateJavaScript("window.dispatchEvent(new CustomEvent('native-drop',{detail:\(json)}))",completionHandler:nil);return true
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    var window: NSWindow!
    var webView: LibraryWebView!
    var process: Process?
    var origin: URL?
    var readyURL: URL!
    var timer: Timer?
    var attempts = 0
    var logHandle: FileHandle?
    private let privateWorkspace = PrivateWorkspace()
    private var terminatingPrivateWorkspace = false
    private var preparingPrivateProject = false
    private var libraryDirectory: URL?
    private var cangyeApp: URL? {
        guard #available(macOS 15.0, *) else { return nil }
        let url = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/藏页.app")
        let executable = url.appendingPathComponent("Contents/MacOS/Cangye")
        return FileManager.default.isExecutableFile(atPath: executable.path) ? url : nil
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        let mainItem = NSMenuItem(); menu.addItem(mainItem)
        let appMenu = NSMenu(); mainItem.submenu = appMenu
        appMenu.addItem(withTitle: "关于拾页", action: #selector(about), keyEquivalent: "")
        appMenu.addItem(withTitle: "设置…", action: #selector(openSettings), keyEquivalent: ",")
        if PrivateWorkspace.available || cangyeApp != nil {
            appMenu.addItem(withTitle: "打开藏页保密箱…", action: #selector(openPrivateVault), keyEquivalent: "")
        }
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出拾页", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let fileItem = NSMenuItem()
        menu.addItem(fileItem)
        let fileMenu = NSMenu(title: "文件")
        fileItem.submenu = fileMenu
        fileMenu.addItem(withTitle: "打开文件阅读…", action: #selector(chooseReadingFile), keyEquivalent: "o")
        let editItem = NSMenuItem(); menu.addItem(editItem)
        let edit = NSMenu(title: "编辑"); editItem.submenu = edit
        edit.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        NSApp.mainMenu = menu
        window = NSWindow(contentRect: NSRect(x:0,y:0,width:1280,height:860), styleMask:[.titled,.closable,.miniaturizable,.resizable], backing:.buffered, defer:false)
        window.title = "拾页 · 本地资料库"; window.minSize = NSSize(width:850,height:620); window.center()
        window.backgroundColor = NSColor(calibratedRed:0.980,green:0.969,blue:0.941,alpha:1)
        let config = WKWebViewConfiguration()
        // Earlier builds allowed persistent thumbnail/page caches. Clear just WebKit's
        // reconstructible local caches; keep preferences, cookies and user storage.
        WKWebsiteDataStore.default().removeData(ofTypes: [WKWebsiteDataTypeDiskCache,WKWebsiteDataTypeMemoryCache], modifiedSince: .distantPast) { }
        config.userContentController.add(self,name:"native")
        config.websiteDataStore = .nonPersistent()
        if PrivateWorkspace.available || cangyeApp != nil {
            config.userContentController.addUserScript(WKUserScript(source: "window.shiyuePrivateProjects=true;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        if PrivateWorkspace.available {
            config.userContentController.addUserScript(WKUserScript(source: "window.shiyueEmbeddedVault=true;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        // The server uses a new port on each launch. Persist preferences in the
        // native app rather than origin-scoped localStorage on that random port.
        var preferences: [String: Bool] = [:]
        for key in ["sources", "collections"] {
            if UserDefaults.standard.object(forKey: "sidebar.fold." + key) != nil {
                preferences[key] = UserDefaults.standard.bool(forKey: "sidebar.fold." + key)
            }
        }
        if let data = try? JSONSerialization.data(withJSONObject: preferences), let json = String(data: data, encoding: .utf8) {
            config.userContentController.addUserScript(WKUserScript(source: "window.shiyuePreferences=\(json);", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        webView = LibraryWebView(frame:window.contentView!.bounds,configuration:config)
        webView.registerForDraggedTypes([.fileURL])
        webView.autoresizingMask = [.width,.height]; webView.navigationDelegate=self; webView.uiDelegate=self
        window.contentView?.addSubview(webView)
        window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps:true)
        webView.loadHTMLString("<html><body style='background:#faf7f0;font:16px -apple-system;text-align:center;padding-top:26%;color:#8c3b2b'>拾页<br><small style='color:#6e675d'>正在打开本地资料库…</small></body></html>",baseURL:nil)
        launchBackend()
    }
    /// Where the library lives.
    ///
    /// A copy of the app that sits next to a `data` folder stays portable, which is
    /// how the development build works. An installed copy in /Applications cannot
    /// write beside itself, and its data belongs in Application Support anyway.
    func resolveDataDirectory() -> URL {
        let environment=ProcessInfo.processInfo.environment
        if let custom=environment["SHIYE_DATA"],!custom.isEmpty { return URL(fileURLWithPath:(custom as NSString).expandingTildeInPath) }
        if let selected=UserDefaults.standard.string(forKey:"dataDirectory"),
           FileManager.default.fileExists(atPath:URL(fileURLWithPath:selected).appendingPathComponent("library.sqlite3").path) {
            return URL(fileURLWithPath:selected)
        }
        let portable=Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("data")
        if FileManager.default.fileExists(atPath:portable.path) { return portable }
        return FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("拾页资料库")
    }
    var pendingCitation: String?
    private var pendingVaultReturn: [String: Any]?
    private var pendingBook: URL?
    private var readingUpload: URLSessionUploadTask?
    private var readerFormats: [String] {
        let types = Bundle.main.object(forInfoDictionaryKey: "CFBundleDocumentTypes") as? [[String: Any]]
        return types?.first?["CFBundleTypeExtensions"] as? [String] ?? []
    }
    var pageReady = false
    func application(_ application: NSApplication, open urls: [URL]) {
        guard let url = urls.first else { return }
        if url.isFileURL {
            queueReading(url)
        } else if url.scheme == "shiyue", url.host == "files", url.absoluteString.count < 2048 {
            pendingCitation = url.absoluteString
            resumeLibraryRequests()
        }
    }

    private var libraryPageReady: Bool {
        guard pageReady, let location = webView?.url, let origin = origin else { return false }
        return location.host == origin.host && location.port == origin.port && ["/", "/index.html", ""].contains(location.path)
    }
    private func navigateToLibrary() {
        if pageReady, !libraryPageReady, let origin = origin {
            pageReady = false
            webView.load(URLRequest(url: origin))
        }
    }
    @objc private func chooseReadingFile() {
        guard !privateWorkspace.visible || (privateWorkspace.canLeave && window.attachedSheet == nil) else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = readerFormats.compactMap { UTType(filenameExtension: $0) }
        panel.prompt = "阅读"
        panel.beginSheetModal(for: window) { [weak self] response in
            if response == .OK, let url = panel.url { self?.queueReading(url) }
        }
    }
    private func queueReading(_ url: URL) {
        pendingBook = url
        resumeLibraryRequests()
    }

    private func resumeLibraryRequests() {
        guard pendingBook != nil || pendingCitation != nil || pendingVaultReturn != nil else { return }
        if privateWorkspace.visible {
            if privateWorkspace.canLeave && window.attachedSheet == nil { returnToLibrary {} }
        } else if libraryPageReady {
            if let result = pendingVaultReturn {
                pendingVaultReturn = nil
                webView.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('native-vault-return', {detail: result}))",
                    arguments: ["result": result], in: nil, in: .page) { _ in }
            }
            deliverCitation()
            deliverBook()
        } else { navigateToLibrary() }
    }
    private func deliverBook() {
        guard let url = pendingBook, let origin = origin, let directory = libraryDirectory else { return }
        pendingBook = nil
        guard readerFormats.contains(url.pathExtension.lowercased()) else {
            projectAlert("此文件格式暂不支持书页阅读。")
            return
        }
        readingUpload?.cancel()
        let ticket = UUID().uuidString
        let script = "window.PaperReader.begin(name, ticket)"
        webView.callAsyncJavaScript(script, arguments: ["name": url.lastPathComponent, "ticket": ticket], in: nil, in: .page) { [weak self] result in
            guard let self = self, case .success = result, self.libraryPageReady else { return }
            do {
                let props = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
                guard props.isRegularFile == true, let size = props.fileSize, size <= 64 * 1024 * 1024 else {
                    self.finishBook(ticket, ["error":"直接阅读支持 64 MiB 以内的普通文件"])
                    return
                }
                let descriptor = try Data(contentsOf: directory.appendingPathComponent("runtime.json"))
                guard let session = try JSONSerialization.jsonObject(with: descriptor) as? [String:Any],
                      session["origin"] as? String == origin.absoluteString, let token = session["token"] as? String,
                      let endpoint = URL(string: "/api/reader/file?format=" + url.pathExtension.lowercased(), relativeTo: origin) else {
                    self.finishBook(ticket, ["error":"本地阅读服务未就绪，请重新打开文件"])
                    return
                }
                var request = URLRequest(url: endpoint)
                request.httpMethod = "POST"
                request.timeoutInterval = 60
                request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
                request.setValue(String(size), forHTTPHeaderField: "Content-Length")
                request.setValue(token, forHTTPHeaderField: "X-Vault-Token")
                let task = URLSession.shared.uploadTask(with: request, fromFile: url) { [weak self] data, _, error in
                    let payload = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String:Any] }
                    DispatchQueue.main.async {
                        self?.finishBook(ticket, payload ?? ["error": error?.localizedDescription ?? "无法读取文件"])
                    }
                }
                self.readingUpload = task
                task.resume()
            } catch {
                self.finishBook(ticket, ["error":error.localizedDescription])
            }
        }
    }
    private func finishBook(_ ticket: String, _ data: [String:Any]) {
        guard libraryPageReady else { return }
        webView.callAsyncJavaScript("window.PaperReader.finish(ticket, data)", arguments: ["ticket": ticket, "data": data], in: nil, in: .page, completionHandler: nil)
    }
    func deliverCitation() {
        guard let value=pendingCitation, let data=try? JSONSerialization.data(withJSONObject:["url":value]),let json=String(data:data,encoding:.utf8) else { return }
        pendingCitation=nil
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent(\"native-citation\",{detail:\(json)}))",completionHandler:nil)
    }
    func webView(_ webView:WKWebView,didFinish navigation:WKNavigation!) {
        if webView.url?.host == "127.0.0.1", webView.url?.port == origin?.port {
            pageReady = true
            if !privateWorkspace.visible { resumeLibraryRequests() }
        }
    }
    func launchBackend() {
        let resources=Bundle.main.resourceURL!
        let runtime=resources.appendingPathComponent("runtime")
        let data=resolveDataDirectory()
        libraryDirectory = data.resolvingSymlinksInPath().standardizedFileURL
        do { try FileManager.default.createDirectory(at:data,withIntermediateDirectories:true) } catch { fail("无法建立数据目录：\(error.localizedDescription)"); return }
        readyURL=data.appendingPathComponent(".ready-\(UUID().uuidString).json")
        let candidates=[resources.appendingPathComponent("python/bin/python3").path,"/opt/homebrew/bin/python3","/usr/local/bin/python3","/usr/bin/python3"]
        var selectedPython: String?
        var diagnostics: [String] = []
        for candidate in candidates where FileManager.default.isExecutableFile(atPath:candidate) {
            let check=Process(); check.executableURL=URL(fileURLWithPath:candidate)
            check.arguments=["-c","import sys,sqlite3,pypdf; assert sys.version_info>=(3,10); c=sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE probe USING fts5(text)'); c.close()"]
            var env=ProcessInfo.processInfo.environment; env["PYTHONPATH"]=runtime.appendingPathComponent("vendor").path
            env["PYTHONDONTWRITEBYTECODE"]="1"; check.environment=env
            let errorPipe=Pipe(); check.standardError=errorPipe; check.standardOutput=Pipe()
            do { try check.run(); check.waitUntilExit()
                if check.terminationStatus==0 { selectedPython=candidate; break }
                diagnostics.append(candidate+": "+(String(data:errorPipe.fileHandleForReading.readDataToEndOfFile(),encoding:.utf8) ?? "解释器自检失败").suffix(600))
            } catch { diagnostics.append(candidate+": "+error.localizedDescription) }
        }
        guard let python=selectedPython else { fail("运行环境检查未通过。需要 Python 3.10+、SQLite FTS5 和 PDF 组件。\n"+diagnostics.joined(separator:"\n")); return }
        let proc=Process();proc.executableURL=URL(fileURLWithPath:python)
        proc.arguments=[runtime.appendingPathComponent("server.py").path,"--data",data.path,"--port","0","--ready",readyURL.path]
        proc.currentDirectoryURL=runtime
        var environment=ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"]="1"
        environment["PYTHONPATH"]=runtime.appendingPathComponent("vendor").path
        proc.environment=environment
        let log=data.appendingPathComponent("app.log")
        FileManager.default.createFile(atPath:log.path,contents:nil)
        logHandle=try? FileHandle(forWritingTo:log);proc.standardOutput=logHandle;proc.standardError=logHandle
        process=proc
        do { try proc.run() } catch { fail("本地服务启动失败：\(error.localizedDescription)");return }
        timer=Timer.scheduledTimer(withTimeInterval:0.15,repeats:true){[weak self] timer in
            guard let self=self else{return};self.attempts+=1
            if let data=try? Data(contentsOf:self.readyURL),let json=try? JSONSerialization.jsonObject(with:data) as? [String:Any],let value=json["url"] as? String,let url=URL(string:value) {
                timer.invalidate();self.origin=url;self.webView.libraryOrigin=url;self.webView.load(URLRequest(url:url));try? FileManager.default.removeItem(at:self.readyURL)
            } else if !proc.isRunning {
                timer.invalidate();self.fail("本地服务已退出。请查看资料库目录中的 app.log；若已打开其他实例，请先关闭它。")
            } else if self.attempts>800 {
                timer.invalidate();self.fail("准备资料库超过两分钟。请查看资料库目录中的 app.log 后重试。")
            } else if self.attempts==200 {
                // A newly copied, ad-hoc signed runtime can be slow on its first
                // launch. Keep a live process eligible to become ready instead
                // of discarding the ready file just after the old 30 s cutoff.
                self.webView.loadHTMLString("<html><body style='background:#faf7f0;font:16px -apple-system;text-align:center;padding-top:26%;color:#8c3b2b'>拾页<br><small style='color:#6e675d'>正在准备资料库，首次打开可能需要更久…</small></body></html>",baseURL:nil)
            }
        }
    }
    func userContentController(_ controller:WKUserContentController,didReceive message:WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let host=message.frameInfo.request.url?.host, host=="127.0.0.1",message.frameInfo.request.url?.port==origin?.port,let body=message.body as? [String:Any] else{return}
        if body["action"] as? String == "paper-theme", let theme = body["theme"] as? String,
           ["light", "sepia", "dark"].contains(theme) {
            window.appearance = NSAppearance(named: theme == "dark" ? .darkAqua : .aqua)
            return
        }
        if body["action"] as? String == "read-file" { chooseReadingFile(); return }
        if let action = body["action"] as? String, ["vault-workspace", "vault-files", "vault-category", "private-project"].contains(action) {
            guard libraryPageReady, let url = message.frameInfo.request.url,
                  ["/", "/index.html", ""].contains(url.path), !privateWorkspace.visible else { return }
            if action == "vault-workspace" { openPrivateVault(); return }
            if action == "vault-category", let cid=body["collection"] as? String, Self.isLibraryID(cid) {
                resolvePrivateManifest(selector: "--original-category=" + cid) { [weak self] manifest in
                    self?.presentWorkspace(["kind":"originals","origin":manifest],ids: manifest["ids"] as? [String] ?? [])
                }
                return
            }
            if action == "vault-files" {
                guard PrivateWorkspace.available, let ids = body["ids"] as? [String],
                      (1...10_000).contains(ids.count), Set(ids).count == ids.count,
                      ids.allSatisfy(Self.isLibraryID) else { projectAlert("请选择有效的拾页文件。"); return }
                resolvePrivateManifest(selector: "--originals", ids: ids) { [weak self] manifest in
                    guard let self else { return }
                    self.presentWorkspace(["kind": "originals", "origin": manifest], ids: ids)
                }
                return
            }
        }
        if body["action"] as? String == "private-project", let id = body["collection"] as? String,
           Self.isLibraryID(id) {
            openPrivateProject(id, label: body["label"] as? String)
            return
        }
        if body["action"] as? String == "switch-library", let path=body["path"] as? String {
            let directory=URL(fileURLWithPath:path)
            guard FileManager.default.fileExists(atPath:directory.appendingPathComponent("library.sqlite3").path) else { return }
            let previous=UserDefaults.standard.string(forKey:"dataDirectory")
            UserDefaults.standard.set(path,forKey:"dataDirectory")
            let configuration=NSWorkspace.OpenConfiguration(); configuration.createsNewApplicationInstance=true
            NSWorkspace.shared.openApplication(at:Bundle.main.bundleURL,configuration:configuration){ _,error in
                DispatchQueue.main.async {
                    if error == nil { NSApp.terminate(nil) }
                    else { UserDefaults.standard.set(previous,forKey:"dataDirectory") }
                }
            }
            return
        }
        if body["action"] as? String == "preference", let key = body["key"] as? String,
           ["sources", "collections"].contains(key), let folded = body["folded"] as? Bool {
            UserDefaults.standard.set(folded, forKey: "sidebar.fold." + key)
            return
        }
        guard body["action"] as? String=="pick",let kind=body["kind"] as? String,["files","folder","pack","backup","repository","discovery","relocate-file","relocate-folder"].contains(kind) else{return}
        let panel=NSOpenPanel();panel.canChooseDirectories=["folder","relocate-folder","repository","discovery"].contains(kind);panel.canChooseFiles = !["folder","relocate-folder","repository","discovery"].contains(kind);panel.allowsMultipleSelection=kind=="files";panel.prompt="选择";if kind=="backup" { panel.allowedContentTypes=[UTType(filenameExtension:"shiyuebackup") ?? .data] };panel.message=kind=="backup" ? "选择拾页完整库备份（.shiyuebackup）" : kind=="pack" ? "选择拾页完整资料包（.vaultpack）" : "选择要加入资料库的文件或文件夹"
        panel.beginSheetModal(for:window){[weak self] response in
            guard response == .OK else{return}
            let payload:[String:Any]=["kind":kind,"paths":panel.urls.map{$0.path}]
            if let data=try? JSONSerialization.data(withJSONObject:payload),let json=String(data:data,encoding:.utf8){self?.webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('native-selection',{detail:\(json)}))",completionHandler:nil)}
        }
    }
    private static func isLibraryID(_ value: String) -> Bool {
        value.utf8.count == 32 && value.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }

    private func presentWorkspace(_ request: [String: Any], ids: [String] = []) {
        guard let parent = webView?.superview, !privateWorkspace.visible, window.attachedSheet == nil else { return }
        do {
            var localRequest = request
            localRequest["libraryRoot"] = libraryDirectory?.path
            let data = try JSONSerialization.data(withJSONObject: localRequest)
            try privateWorkspace.present(in: parent, request: data) { [weak self] pick, imported in
                self?.returnToLibrary {
                    guard let self else { return }
                    if pick || self.libraryPageReady {
                        self.pendingVaultReturn = ["pick": pick, "completed": imported ? ids : []]
                    }
                }
            }
            webView.isHidden = true
            window.title = "拾页 · 藏页保密箱"
            window.makeFirstResponder(nil)
        } catch { projectAlert("无法载入内嵌藏页。请检查拾页应用包是否完整。") }
    }

    private func returnToLibrary(_ done: @escaping () -> Void) {
        privateWorkspace.close { [weak self] in
            guard let self else { return }
            self.webView.isHidden = false
            self.window.title = "拾页 · 本地资料库"
            self.window.makeFirstResponder(self.webView)
            done()
            self.resumeLibraryRequests()
        }
    }

    @objc private func openPrivateVault() {
        if PrivateWorkspace.available {
            presentWorkspace(["kind": "browse"])
            return
        }
        guard let app = cangyeApp else { return }
        NSWorkspace.shared.openApplication(at: app, configuration: .init()) { [weak self] _, error in
            if let error { DispatchQueue.main.async { self?.projectAlert(error.localizedDescription) } }
        }
    }

    private func projectAlert(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "藏页保密箱"
        alert.informativeText = message
        alert.addButton(withTitle: "知道了")
        alert.beginSheetModal(for: window)
    }

    private func openPrivateProject(_ id: String, label: String?) {
        guard !preparingPrivateProject, window.attachedSheet == nil,
              let library = libraryDirectory, PrivateWorkspace.available || cangyeApp != nil else { return }
        let app = cangyeApp
        let key = SHA256.hash(data: Data((library.path + "\0" + id).utf8)).map { String(format: "%02x", $0) }.joined()
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let parent = support.appendingPathComponent("拾页保密项目", isDirectory: true)
        let destination = parent.appendingPathComponent(key + ".dvault", isDirectory: true)
        if FileManager.default.fileExists(atPath: destination.path) {
            let rawLabel = label ?? "拾页保密项目"
            let name = rawLabel.isEmpty || rawLabel.utf8.count > 1024 ? "拾页保密项目" : rawLabel
            beginProjectLaunch(app: app, payload: ["destination": destination.path, "name": name])
            return
        }

        resolvePrivateManifest(selector: id) { [weak self] manifest in
            guard let self, let items = manifest["items"] as? [[String: Any]], let name = manifest["name"] as? String else { return }
            let shared = manifest["shared"] as? Int ?? 0
            let notes = manifest["notes"] as? Int ?? 0
            let versions = manifest["versions"] as? Int ?? 0
            let transfer: [String: Any] = ["destination": destination.path, "name": name, "items": items]
            let alert = NSAlert()
            alert.messageText = "为「\(name)」创建加密项目副本？"
            alert.informativeText = """
            包含子分类的 \(items.count) 份当前文件版本。\(shared) 份资料还归属于其他分类。
            拾页仍保留现有资料与索引。\(notes) 条笔记和 \(versions) 条历史版本记录留在拾页。
            加密副本可在藏页独立打开。两个库之间不自动同步。
            """
            alert.addButton(withTitle: "在藏页设置密码")
            alert.addButton(withTitle: "取消")
            alert.beginSheetModal(for: self.window) { response in
                guard response == .alertFirstButtonReturn else { return }
                do {
                    try FileManager.default.createDirectory(at: parent, withIntermediateDirectories: false,
                        attributes: [.posixPermissions: 0o700])
                } catch {
                    if (try? parent.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey]))?.isDirectory != true {
                        self.projectAlert("无法建立本机保密项目目录。")
                        return
                    }
                }
                guard let value = try? parent.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey]),
                      value.isDirectory == true, value.isSymbolicLink != true else {
                    self.projectAlert("保密项目目录位置无效。")
                    return
                }
                self.beginProjectLaunch(app: app, payload: transfer)
            }
        }
    }

    private func resolvePrivateManifest(selector: String, ids: [String] = [], ready: @escaping ([String: Any]) -> Void) {
        guard !preparingPrivateProject, window.attachedSheet == nil, let library = libraryDirectory,
              let resources = Bundle.main.resourceURL else { return }
        preparingPrivateProject = true
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let result: Result<[String: Any], Error> = Result {
                let process = Process()
                process.executableURL = resources.appendingPathComponent("python/bin/python3")
                process.arguments = ["-B", resources.appendingPathComponent("runtime/private_project.py").path, library.path, selector]
                let output = Pipe(), errors = Pipe(), input = Pipe()
                process.standardOutput = output
                process.standardError = errors
                process.standardInput = input
                try process.run()
                do {
                    if !ids.isEmpty {
                        try input.fileHandleForWriting.write(contentsOf: JSONEncoder().encode(ids))
                    }
                } catch { try? input.fileHandleForWriting.close(); throw error }
                try input.fileHandleForWriting.close()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                guard process.terminationStatus == 0, data.count <= 12 * 1024 * 1024,
                      let manifest = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                    let detail = String(data: errors.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?
                        .trimmingCharacters(in: .whitespacesAndNewlines)
                    throw NSError(domain: "Shiyue.PrivateFiles", code: 1, userInfo: [NSLocalizedDescriptionKey:
                        detail?.isEmpty == false ? detail! : "无法读取所选资料，请刷新列表后重试。"])
                }
                return manifest
            }
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.preparingPrivateProject = false
                guard !self.privateWorkspace.visible, self.window.attachedSheet == nil else { return }
                switch result {
                case .success(let manifest): ready(manifest)
                case .failure(let error): self.projectAlert(error.localizedDescription)
                }
            }
        }
    }

    private func beginProjectLaunch(app: URL?, payload: [String: Any]) {
        if PrivateWorkspace.available {
            presentWorkspace(["kind": "project", "project": payload])
            return
        }
        guard let app else { return }
        do {
            let data = try JSONSerialization.data(withJSONObject: payload)
            let companion = Process()
            companion.executableURL = app.appendingPathComponent("Contents/MacOS/Cangye")
            companion.arguments = ["--shiyue-project-stdin"]
            let input = Pipe()
            companion.standardInput = input
            companion.standardOutput = FileHandle.nullDevice
            companion.standardError = FileHandle.nullDevice
            try companion.run()
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                defer { try? input.fileHandleForWriting.close() }
                do { try input.fileHandleForWriting.write(contentsOf: data) }
                catch {
                    DispatchQueue.main.async { self?.projectAlert("藏页退出，项目交接未完成。请重试。") }
                }
            }
        } catch { projectAlert("无法启动随附的藏页，请核对应用包完整性。") }
    }

    func webView(_ webView:WKWebView,decidePolicyFor navigationAction:WKNavigationAction,decisionHandler:@escaping(WKNavigationActionPolicy)->Void){
        if navigationAction.shouldPerformDownload { decisionHandler(.download);return }
        guard let url=navigationAction.request.url else{decisionHandler(.cancel);return}
        if url.scheme=="about" || url.scheme=="blob" || (url.host=="127.0.0.1" && url.port==origin?.port){decisionHandler(.allow)}else{decisionHandler(.cancel)}
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard frame.isMainFrame, frame.request.url?.host == "127.0.0.1", frame.request.url?.port == origin?.port else { completionHandler(false); return }
        let alert = NSAlert(); alert.messageText = "核对这次操作"; alert.informativeText = message
        alert.addButton(withTitle: "确认"); alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: window) { result in completionHandler(result == .alertFirstButtonReturn) }
    }
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel(); panel.nameFieldStringValue = suggestedFilename; panel.canCreateDirectories = true
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.url : nil) }
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard privateWorkspace.visible else { return .terminateNow }
        if !terminatingPrivateWorkspace {
            terminatingPrivateWorkspace = true
            privateWorkspace.close { sender.reply(toApplicationShouldTerminate: true) }
        }
        return .terminateLater
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication)->Bool{return true}
    func applicationWillTerminate(_ notification:Notification){timer?.invalidate();if process?.isRunning==true {process?.terminate();process?.waitUntilExit()};if let url=readyURL{try? FileManager.default.removeItem(at:url)};try? logHandle?.close()}
    @objc func openSettings(){
        if privateWorkspace.visible { guard privateWorkspace.canLeave, window.attachedSheet == nil else { return }; returnToLibrary { self.openSettings() }; return }
        guard pageReady else { return }
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('native-open-settings'))",completionHandler:nil)
    }
    @objc func about(){
        // Read the version from the bundle so this dialog can never drift from the
        // release again, and show the real data location: an installed copy keeps
        // its library in Application Support, not next to the app.
        let version=Bundle.main.object(forInfoDictionaryKey:"CFBundleShortVersionString") as? String ?? "1.0.0"
        let home=NSHomeDirectory()
        let data=resolveDataDirectory().path.replacingOccurrences(of:home,with:"~")
        let alert=NSAlert();alert.messageText="拾页 · 本地资料库"
        alert.informativeText="版本 \(version)\n本地存储、全文搜索、分类索引、可验证的资料迁移。\n\n资料库位置：\(data)\n资料索引默认保存在本机。外部 AI 客户端的传输由其设置决定。\nMIT 开源；第三方许可随发行包保留。"
        alert.runModal()
    }
    func fail(_ message:String){let alert=NSAlert();alert.messageText="拾页启动遇到问题";alert.informativeText=message;alert.alertStyle = .warning;alert.runModal();NSApp.terminate(nil)}
}
@main enum ShiyueApp {
    @MainActor static func main() {
        _ = signal(SIGPIPE, SIG_IGN)
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { app.run() }
    }
}
