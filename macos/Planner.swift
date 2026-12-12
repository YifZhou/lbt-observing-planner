import AppKit
import UniformTypeIdentifiers
import WebKit

@MainActor
final class PlannerApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate,
    WKScriptMessageHandlerWithReply
{
    private static let defaultDataDirectory = FileManager.default
        .urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        .appendingPathComponent("LBT Observing Planner", isDirectory: true)
    private let launchDataPath = ProcessInfo.processInfo.environment["LBT_PLANNER_DATA_DIR"]
    private let dataDirectoryKey = "RunDataDirectory"
    private let lastRunKey = "LastObservingRun"
    private var dataDirectory = PlannerApp.defaultDataDirectory
    private var previousFolder: (directory: URL, runName: String)?
    private var usingFallbackDirectory = false
    private var runName = "default"
    private var window: NSWindow!
    private var webView: WKWebView?
    private var backend: Process?
    private var output: FileHandle?
    private var log: FileHandle?
    private var startupOutput = Data()
    private var plannerURL: URL?
    private var loaded = false

    private var runsDirectory: URL { dataDirectory.appendingPathComponent("runs", isDirectory: true) }
    private var logURL: URL { dataDirectory.appendingPathComponent("launcher.log") }
    private var usingDefaultDirectory: Bool {
        dataDirectory.resolvingSymlinksInPath().path == Self.defaultDataDirectory.resolvingSymlinksInPath().path
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
        setupMenus()
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1440, height: 920),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.minSize = NSSize(width: 680, height: 520)
        window.setFrameAutosaveName("PlannerWindow")
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        let savedRun = UserDefaults.standard.string(forKey: lastRunKey) ?? "default"
        if let launchDataPath {
            dataDirectory = URL(fileURLWithPath: launchDataPath, isDirectory: true)
            startRun(validRunName(savedRun) ? savedRun : "default")
            return
        }
        var unavailablePath: String?
        if let savedPath = UserDefaults.standard.string(forKey: dataDirectoryKey) {
            var isDirectory: ObjCBool = false
            if FileManager.default.fileExists(atPath: savedPath, isDirectory: &isDirectory),
               isDirectory.boolValue, FileManager.default.isWritableFile(atPath: savedPath) {
                dataDirectory = URL(fileURLWithPath: savedPath, isDirectory: true)
            } else {
                unavailablePath = savedPath
            }
        }
        usingFallbackDirectory = unavailablePath != nil
        startRun(preferredRun(savedRun, in: dataDirectory))
        if let unavailablePath {
            showError("The saved run folder is unavailable", "The planner opened its default folder. Reconnect or choose the saved folder again when it is available.\n\n\(unavailablePath)")
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard loaded else { return .terminateNow }
        saveCurrentRun { saved in
            guard !saved else { NSApp.reply(toApplicationShouldTerminate: true); return }
            let alert = NSAlert()
            alert.messageText = "The run could not be saved"
            alert.informativeText = "A refresh may be running. Wait for it to complete, then try quitting again."
            alert.addButton(withTitle: "Keep Planner Open")
            alert.addButton(withTitle: "Quit Anyway")
            NSApp.reply(toApplicationShouldTerminate: alert.runModal() == .alertSecondButtonReturn)
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) { stopBackend() }

    private func setupMenus() {
        let main = NSMenu()
        let app = NSMenu()
        app.addItem(withTitle: "Quit LBT Observing Planner", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let file = NSMenu(title: "File")
        let open = file.addItem(withTitle: "Open or Create Run…", action: #selector(chooseRun), keyEquivalent: "o")
        open.target = self
        file.addItem(.separator())
        let changeFolder = file.addItem(withTitle: "Change Run Folder…", action: #selector(chooseDataDirectory), keyEquivalent: "")
        changeFolder.target = self
        let resetFolder = file.addItem(withTitle: "Use Default Run Folder", action: #selector(resetDataDirectory), keyEquivalent: "")
        resetFolder.target = self
        let finder = file.addItem(withTitle: "Show Runs in Finder", action: #selector(showRuns), keyEquivalent: "")
        finder.target = self
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        for submenu in [app, file, edit] {
            let item = NSMenuItem()
            item.submenu = submenu
            main.addItem(item)
        }
        NSApp.mainMenu = main
    }

    private func validRunName(_ name: String) -> Bool {
        name.range(of: "^[a-z0-9][a-z0-9_-]{0,39}$", options: .regularExpression) != nil
    }

    private func availableRuns(in directory: URL) -> [String] {
        let runs = directory.appendingPathComponent("runs", isDirectory: true)
        let entries = (try? FileManager.default.contentsOfDirectory(
            at: runs, includingPropertiesForKeys: [.isDirectoryKey], options: .skipsHiddenFiles
        )) ?? []
        return entries.filter {
            validRunName($0.lastPathComponent) && (try? $0.resourceValues(forKeys: [.isDirectoryKey]))?.isDirectory == true
        }.map(\.lastPathComponent).sorted()
    }

    private func preferredRun(_ name: String, in directory: URL) -> String {
        let names = availableRuns(in: directory)
        return names.contains(name) ? name : names.first ?? "default"
    }

    @objc private func chooseRun() {
        guard previousFolder == nil else { return }
        let picker = NSComboBox(frame: CGRect(x: 0, y: 0, width: 280, height: 26))
        picker.addItems(withObjectValues: availableRuns(in: dataDirectory))
        picker.stringValue = runName
        let alert = NSAlert()
        alert.messageText = "Open or create an observing run"
        alert.informativeText = "Choose an existing run or type a new name."
        alert.accessoryView = picker
        alert.addButton(withTitle: "Open")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { result in
            guard result == .alertFirstButtonReturn else { return }
            let name = picker.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            guard self.validRunName(name) else {
                self.showError("Invalid run name", "Use up to 40 lowercase letters, digits, hyphens, or underscores. Start with a letter or digit.")
                return
            }
            guard name != self.runName || self.backend == nil else { return }
            self.saveCurrentRun { saved in
                if saved { self.startRun(name) }
                else { self.showError("The current run could not be saved", "Finish any refresh or resolve the save error before switching runs.") }
            }
        }
    }

    @objc private func chooseDataDirectory() {
        guard previousFolder == nil else { return }
        let picker = NSOpenPanel()
        picker.message = "Choose a data folder or its runs subfolder."
        picker.prompt = "Use Folder"
        picker.directoryURL = dataDirectory
        picker.canChooseFiles = false
        picker.canChooseDirectories = true
        picker.canCreateDirectories = true
        picker.beginSheetModal(for: window) { result in
            guard result == .OK, let selected = picker.url else { return }
            if selected.lastPathComponent != "runs" && selected.deletingLastPathComponent().lastPathComponent == "runs" {
                self.showError("Choose a run library", "Select the runs folder or the data folder that contains it.")
                return
            }
            let directory = selected.lastPathComponent == "runs" ? selected.deletingLastPathComponent() : selected
            self.changeDataDirectory(to: directory)
        }
    }

    @objc private func resetDataDirectory() {
        if usingDefaultDirectory, previousFolder == nil, launchDataPath == nil {
            UserDefaults.standard.removeObject(forKey: dataDirectoryKey)
            UserDefaults.standard.set(runName, forKey: lastRunKey)
            usingFallbackDirectory = false
            return
        }
        changeDataDirectory(to: Self.defaultDataDirectory)
    }

    private func changeDataDirectory(to selected: URL) {
        let directory = selected.resolvingSymlinksInPath().standardizedFileURL
        guard previousFolder == nil, directory.path != dataDirectory.resolvingSymlinksInPath().standardizedFileURL.path else { return }
        saveCurrentRun { saved in
            guard self.previousFolder == nil else { return }
            guard saved else {
                self.showError("The current run could not be saved", "Finish any refresh or resolve the save error before changing folders.")
                return
            }
            let runs = directory.appendingPathComponent("runs", isDirectory: true)
            do {
                try FileManager.default.createDirectory(at: runs, withIntermediateDirectories: true)
            } catch {
                self.showError("Could not use the selected folder", error.localizedDescription)
                return
            }
            guard FileManager.default.isWritableFile(atPath: directory.path),
                  FileManager.default.isWritableFile(atPath: runs.path) else {
                self.showError("Could not use the selected folder", "Choose a location the planner can write to.")
                return
            }
            self.previousFolder = (self.dataDirectory, self.runName)
            self.dataDirectory = directory
            self.startRun(self.preferredRun(self.runName, in: directory))
        }
    }

    @objc private func showRuns() {
        do {
            try FileManager.default.createDirectory(at: runsDirectory, withIntermediateDirectories: true)
            NSWorkspace.shared.open(runsDirectory)
        } catch {
            showError("Could not open the runs folder", error.localizedDescription)
        }
    }

    private func saveCurrentRun(_ completion: @escaping (Bool) -> Void) {
        guard loaded, let webView else { completion(true); return }
        webView.callAsyncJavaScript(
            "return Boolean(state) && (state.readOnly || (!refreshTask && !els.scrapeBtn.disabled && await saveState(false)));",
            arguments: [:], in: nil, in: .page
        ) { result in
            completion((try? result.get()) as? Bool == true)
        }
    }

    private func startRun(_ name: String) {
        stopBackend()
        runName = name
        window.title = "LBT Observing Planner — \(name)"
        window.contentView = NSTextField(labelWithString: "Opening observing run…")
        guard let resources = Bundle.main.resourceURL else { return }
        let token = UUID().uuidString
        let process = Process()
        process.executableURL = resources.appendingPathComponent("backend/planner-backend")
        process.arguments = ["--data-dir", dataDirectory.path, "--run", name, "--port", "0", "--preview-if-busy"]
        var environment = ProcessInfo.processInfo.environment
        environment["LBT_DESKTOP_TOKEN"] = token
        process.environment = environment
        let pipe = Pipe()
        process.standardOutput = pipe
        do {
            try FileManager.default.createDirectory(at: dataDirectory, withIntermediateDirectories: true)
            try Data().write(to: logURL, options: .atomic)
            let log = try FileHandle(forWritingTo: logURL)
            self.log = log
            process.standardError = log
            try process.run()
        } catch {
            failRun("Could not start the planner", detail: error.localizedDescription)
            return
        }

        backend = process
        output = pipe.fileHandleForReading
        startupOutput = Data()
        output?.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            DispatchQueue.main.async {
                guard let self, self.backend === process else { return }
                if data.isEmpty {
                    handle.readabilityHandler = nil
                    return
                }
                guard self.plannerURL == nil else { return }
                self.startupOutput.append(data)
                if let end = self.startupOutput.firstIndex(of: 10),
                   let line = String(data: self.startupOutput[..<end], encoding: .utf8),
                   let address = line.split(separator: " ").last,
                   line.hasPrefix("LBT observing planner: "),
                   let url = URL(string: String(address)),
                   url.scheme == "http", url.host == "127.0.0.1", url.port != nil
                {
                    self.loadPlanner(url, token: token)
                }
            }
        }
        process.terminationHandler = { [weak self] process in
            DispatchQueue.main.async {
                guard let self, self.backend === process else { return }
                self.failRun("The planner backend exited")
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in
            guard let self, self.backend === process, !self.loaded else { return }
            self.failRun("The planner did not finish loading")
        }
    }

    private func stopBackend() {
        if let webView {
            webView.stopLoading()
            let controller = webView.configuration.userContentController
            for name in ["copyQueue", "exportJson"] {
                controller.removeScriptMessageHandler(forName: name, contentWorld: .page)
            }
        }
        webView = nil
        loaded = false
        plannerURL = nil
        let process = backend
        backend = nil
        output?.readabilityHandler = nil
        try? output?.close()
        output = nil
        if let process, process.isRunning {
            if kill(-process.processIdentifier, SIGTERM) != 0 { process.terminate() }
            process.waitUntilExit()
        }
        try? log?.close()
        log = nil
    }

    private func failRun(_ title: String, detail: String? = nil) {
        let detail = detail ?? "See \(logURL.path) for details."
        stopBackend()
        if let previousFolder {
            self.previousFolder = nil
            dataDirectory = previousFolder.directory
            startRun(previousFolder.runName)
            showError(title, "Reopened the previous run folder.\n\n\(detail)")
        } else {
            window.contentView = NSTextField(labelWithString: "Use File → Open or Create Run to retry.")
            showError(title, detail)
        }
    }

    private func loadPlanner(_ url: URL, token: String) {
        plannerURL = url
        let controller = WKUserContentController()
        let fetchScript = """
            const plannerFetch = window.fetch.bind(window);
            window.fetch = (input, init = {}) => {
              const url = new URL(input instanceof Request ? input.url : input, location.href);
              if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) {
                return plannerFetch(input, init);
              }
              const headers = new Headers(init.headers ?? (input instanceof Request ? input.headers : undefined));
              headers.set("X-LBT-Desktop", "\(token)");
              return plannerFetch(input, { ...init, headers });
            };
            """
        controller.addUserScript(WKUserScript(source: fetchScript, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        for name in ["copyQueue", "exportJson"] {
            controller.addScriptMessageHandler(self, contentWorld: .page, name: name)
        }
        let configuration = WKWebViewConfiguration()
        configuration.userContentController = controller
        configuration.websiteDataStore = .nonPersistent()
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        self.webView = webView
        window.contentView = webView
        webView.load(URLRequest(url: url))
    }

    private func isPlannerURL(_ url: URL?) -> Bool {
        guard let url, let plannerURL else { return false }
        return url.scheme == plannerURL.scheme && url.host == plannerURL.host && url.port == plannerURL.port
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if isPlannerURL(action.request.url), action.targetFrame != nil {
            decisionHandler(.allow)
        } else {
            if action.navigationType == .linkActivated, let url = action.request.url,
               ["http", "https"].contains(url.scheme ?? "") {
                NSWorkspace.shared.open(url)
            }
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === self.webView else { return }
        loaded = true
        let changedFolder = previousFolder != nil
        previousFolder = nil
        guard launchDataPath == nil else { return }
        if changedFolder {
            usingFallbackDirectory = false
            if usingDefaultDirectory {
                UserDefaults.standard.removeObject(forKey: dataDirectoryKey)
            } else {
                UserDefaults.standard.set(dataDirectory.path, forKey: dataDirectoryKey)
            }
        }
        if !usingFallbackDirectory {
            UserDefaults.standard.set(runName, forKey: lastRunKey)
        }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "Continue")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json, .commaSeparatedText]
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, isPlannerURL(message.frameInfo.request.url) else {
            replyHandler(nil, "Unrecognized planner page")
            return
        }
        if message.name == "copyQueue", let names = message.body as? String {
            let clipboard = NSPasteboard.general
            clipboard.clearContents()
            let copied = clipboard.setString(names, forType: .string)
            replyHandler(nil, copied ? nil : "Clipboard write failed")
        } else if message.name == "exportJson", let values = message.body as? [String: String],
                  let filename = values["filename"], let json = values["text"] {
            exportJSON(json, filename: filename, reply: replyHandler)
        } else {
            replyHandler(nil, "Unrecognized planner action")
        }
    }

    private func exportJSON(_ text: String, filename: String, reply: @escaping (Any?, String?) -> Void) {
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.json]
        panel.nameFieldStringValue = (filename as NSString).lastPathComponent
        panel.beginSheetModal(for: window) { result in
            guard result == .OK, let url = panel.url else { reply(nil, nil); return }
            do {
                try text.write(to: url, atomically: true, encoding: .utf8)
                reply(nil, nil)
            } catch {
                self.showError("Could not export the exchange file", error.localizedDescription)
                reply(nil, error.localizedDescription)
            }
        }
    }

    private func showError(_ title: String, _ detail: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = detail
        if window.isVisible { alert.beginSheetModal(for: window) }
        else { alert.runModal() }
    }
}

@main
struct Launcher {
    @MainActor static func main() {
        let app = NSApplication.shared
        let delegate = PlannerApp()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { app.run() }
    }
}
