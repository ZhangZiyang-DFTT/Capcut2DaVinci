import AppKit
import Combine
import Foundation
import UniformTypeIdentifiers

@MainActor
final class AppViewModel: ObservableObject {
    @Published var appMode: AppMode = .export
    @Published var drafts: [DraftSummary] = []
    @Published var selectedDraftPath: String?
    @Published var inspectResult: InspectResponse?
    @Published var selectedTimelineId: String = ""
    @Published var selectedSegment: SegmentModel?
    @Published var selectedSubtitle: SubtitleSegmentModel?

    @Published var exportFormat: ExportFormat = .fcp7xml
    @Published var subtitleFormat: SubtitleExportFormat = .none
    @Published var probeMedia: Bool = true
    @Published var exportAllTimelines: Bool = false
    @Published var relinkDir: String = ""
    @Published var relinkExisting: Bool = false
    @Published var outputDir: String

    // Round-trip graded XML -> Jianying draft state
    @Published var relinkXmlPath: String = ""
    @Published var relinkMediaDir: String = ""
    @Published var relinkNewDraftName: String = ""
    @Published var relinkMode: RelinkMode = .stack
    @Published var relinkPreserveTransform: Bool = true
    @Published var relinkPreserveAudio: Bool = true
    @Published var relinkCopyMedia: Bool = true
    @Published var relinkPreview: RelinkPreviewResponse?
    @Published var relinkResult: RelinkResultResponse?
    @Published var isPreviewingRelink: Bool = false
    @Published var isRunningRelink: Bool = false
    @Published var relinkErrorMessage: String?

    @Published var isLoadingDrafts: Bool = false
    @Published var isInspecting: Bool = false
    @Published var isExporting: Bool = false
    @Published var errorMessage: String?
    @Published var exportResult: ConvertResponse?
    @Published var isDropTargeted: Bool = false
    @Published var missingMediaTypeFilter: String = "all"
    @Published var missingMediaExpanded: Bool = true
    @Published var copiedMissingMediaKey: String? = nil

    private let initialDraftArg: String?

    init() {
        let movies = FileManager.default.urls(for: .moviesDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Movies")
        self.outputDir = movies.appendingPathComponent("Capcut2DaVinci Exports").path

        let args = ProcessInfo.processInfo.arguments
        var draftArg: String? = nil
        var relinkArg: String = ""
        for idx in 0..<args.count {
            if args[idx] == "--draft", idx + 1 < args.count {
                draftArg = args[idx + 1]
            } else if args[idx] == "--relink-dir", idx + 1 < args.count {
                relinkArg = args[idx + 1]
            }
        }
        self.initialDraftArg = draftArg
        if !relinkArg.isEmpty, FileManager.default.fileExists(atPath: relinkArg) {
            self.relinkDir = relinkArg
        }
    }

    var activeTimeline: TimelineModel? {
        guard let timelines = inspectResult?.timelines, !timelines.isEmpty else { return nil }
        return timelines.first(where: { $0.timelineId == selectedTimelineId }) ?? timelines.first
    }

    func setExportFormat(_ fmt: ExportFormat) {
        exportFormat = fmt
        if fmt == .none && subtitleFormat == .none {
            subtitleFormat = .both
        }
    }

    func setSubtitleFormat(_ fmt: SubtitleExportFormat) {
        subtitleFormat = fmt
        if fmt == .none && exportFormat == .none {
            exportFormat = .fcp7xml
        }
    }

    var exportButtonTitle: String {
        if exportFormat == .none {
            return subtitleFormat == .none ? "导出" : "仅导出字幕 (\(subtitleFormat.shortTitle))"
        }
        if subtitleFormat != .none {
            return "\(exportFormat.buttonTitle) + \(subtitleFormat.shortTitle)"
        }
        return exportFormat.buttonTitle
    }

    func loadLocalDrafts() async {
        isLoadingDrafts = true
        defer { isLoadingDrafts = false }
        do {
            let list = try await ConverterService.shared.listDrafts()
            drafts = list
            if selectedDraftPath == nil {
                if let argPath = initialDraftArg, FileManager.default.fileExists(atPath: argPath) {
                    let url = URL(fileURLWithPath: argPath)
                    if !drafts.contains(where: { $0.path == url.path }) {
                        let entry = DraftSummary(
                            name: url.lastPathComponent,
                            path: url.path,
                            encrypted: false,
                            app: url.path.contains("CapCut") ? "CapCut" : "JianyingPro",
                            coverPath: url.appendingPathComponent("draft_cover.jpg").path,
                            modifiedTs: Date().timeIntervalSince1970
                        )
                        drafts.insert(entry, at: 0)
                    }
                    selectedDraftPath = url.path
                    relinkNewDraftName = "\(url.lastPathComponent)_调色回批"
                    await inspectDraft(at: url.path)
                } else if let first = list.first {
                    selectedDraftPath = first.path
                    await inspectDraft(at: first.path)
                }
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func selectDraft(_ path: String?) {
        selectedDraftPath = path
        relinkResult = nil
        if let path {
            let base = URL(fileURLWithPath: path).lastPathComponent
            if relinkNewDraftName.isEmpty || relinkNewDraftName.hasSuffix("_调色回批") {
                relinkNewDraftName = "\(base)_调色回批"
            }
            Task {
                await inspectDraft(at: path)
                if !relinkXmlPath.isEmpty {
                    await refreshRelinkPreview()
                }
            }
        }
    }

    func inspectDraft(at path: String) async {
        isInspecting = true
        errorMessage = nil
        exportResult = nil
        selectedSegment = nil
        selectedSubtitle = nil
        missingMediaTypeFilter = "all"
        defer { isInspecting = false }

        do {
            let res = try await ConverterService.shared.inspectDraft(
                path: path,
                probeMedia: probeMedia,
                relinkDir: relinkDir,
                relinkExisting: relinkExisting
            )
            inspectResult = res
            selectedTimelineId = res.timelines.first(where: { $0.isMain == true })?.timelineId
                ?? res.timelines.first?.timelineId
                ?? ""
        } catch {
            inspectResult = nil
            errorMessage = error.localizedDescription
        }
    }

    func runExport(draftPath: String) async {
        isExporting = true
        errorMessage = nil
        exportResult = nil
        defer { isExporting = false }

        do {
            let res = try await ConverterService.shared.convertDraft(
                path: draftPath,
                outputDir: outputDir,
                format: exportFormat.cliValue,
                subtitleFormat: subtitleFormat.cliValue,
                probeMedia: probeMedia,
                allTimelines: exportAllTimelines,
                timelineId: selectedTimelineId,
                relinkDir: relinkDir,
                relinkExisting: relinkExisting
            )
            exportResult = res
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func chooseDraftFolder() {
        let panel = NSOpenPanel()
        panel.title = "选择剪映 / CapCut 草稿文件夹或 JSON 文件"
        panel.canChooseDirectories = true
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.folder, .json]
        let defaultDir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Movies/JianyingPro/User Data/Projects/com.lveditor.draft")
        if FileManager.default.fileExists(atPath: defaultDir.path) {
            panel.directoryURL = defaultDir
        }
        if panel.runModal() == .OK, let url = panel.url {
            addOrSelectDraft(url: url)
        }
    }

    func chooseOutputFolder() {
        let panel = NSOpenPanel()
        panel.title = "选择时间线导出目录"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            outputDir = url.path
        }
    }

    func chooseRelinkFolder() {
        let panel = NSOpenPanel()
        panel.title = "选择要重新链接的本地素材目录"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            relinkDir = url.path
            if let path = selectedDraftPath {
                Task { await inspectDraft(at: path) }
            }
        }
    }

    func clearRelinkFolder() {
        relinkDir = ""
        relinkExisting = false
        if let path = selectedDraftPath {
            Task { await inspectDraft(at: path) }
        }
    }

    func toggleRelinkExisting(_ value: Bool) {
        relinkExisting = value
        if !relinkDir.isEmpty, let path = selectedDraftPath {
            Task { await inspectDraft(at: path) }
        }
    }

    var localJianyingDraftsURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Movies/JianyingPro/User Data/Projects/com.lveditor.draft")
    }

    func openLocalJianyingDraftsFolder() {
        let url = localJianyingDraftsURL
        if FileManager.default.fileExists(atPath: url.path) {
            NSWorkspace.shared.open(url)
        } else {
            let parent = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Movies")
            NSWorkspace.shared.open(parent)
        }
    }

    func chooseRelinkXmlFile() {
        let panel = NSOpenPanel()
        panel.title = "选择达芬奇调色回批 XML 文件"
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.xml]
        if panel.runModal() == .OK, let url = panel.url {
            relinkXmlPath = url.path
            relinkResult = nil
            Task { await refreshRelinkPreview() }
        }
    }

    func chooseRelinkMediaDir() {
        let panel = NSOpenPanel()
        panel.title = "选择调色后独立片段所在目录"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            relinkMediaDir = url.path
            if !relinkXmlPath.isEmpty {
                Task { await refreshRelinkPreview() }
            }
        }
    }

    func clearRelinkMediaDir() {
        relinkMediaDir = ""
        if !relinkXmlPath.isEmpty {
            Task { await refreshRelinkPreview() }
        }
    }

    func refreshRelinkPreview() async {
        guard let draftPath = selectedDraftPath, !relinkXmlPath.isEmpty else {
            relinkPreview = nil
            return
        }
        isPreviewingRelink = true
        relinkErrorMessage = nil
        relinkResult = nil
        defer { isPreviewingRelink = false }

        do {
            let res = try await ConverterService.shared.previewRelink(
                draftPath: draftPath,
                xmlPath: relinkXmlPath,
                relinkDir: relinkMediaDir,
                probeMedia: probeMedia,
                preserveAudio: relinkPreserveAudio
            )
            relinkPreview = res
            if relinkNewDraftName.isEmpty || relinkNewDraftName.hasSuffix("_调色回批") {
                relinkNewDraftName = "\(res.draftName)_调色回批"
            }
        } catch {
            relinkPreview = nil
            relinkErrorMessage = error.localizedDescription
        }
    }

    func runRelink() async {
        guard let draftPath = selectedDraftPath, !relinkXmlPath.isEmpty else { return }
        isRunningRelink = true
        relinkErrorMessage = nil
        relinkResult = nil
        defer { isRunningRelink = false }

        do {
            let res = try await ConverterService.shared.relinkGradedXml(
                draftPath: draftPath,
                xmlPath: relinkXmlPath,
                outputDir: outputDir,
                newDraftName: relinkNewDraftName,
                relinkDir: relinkMediaDir,
                probeMedia: probeMedia,
                resetTransform: !relinkPreserveTransform,
                preserveAudio: relinkPreserveAudio,
                copyMedia: relinkCopyMedia,
                relinkMode: relinkMode.cliValue
            )
            relinkResult = res
        } catch {
            relinkErrorMessage = error.localizedDescription
        }
    }

    func addOrSelectDraft(url: URL) {
        let path = url.path
        if !drafts.contains(where: { $0.path == path }) {
            let entry = DraftSummary(
                name: url.lastPathComponent,
                path: path,
                encrypted: false,
                app: path.contains("CapCut") ? "CapCut" : "JianyingPro",
                coverPath: url.appendingPathComponent("draft_cover.jpg").path,
                modifiedTs: Date().timeIntervalSince1970
            )
            drafts.insert(entry, at: 0)
        }
        selectDraft(path)
    }
}
