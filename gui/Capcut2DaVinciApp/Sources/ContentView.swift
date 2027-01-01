import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ContentView: View {
    @ObservedObject var vm: AppViewModel

    private var selectionBinding: Binding<String?> {
        Binding(
            get: { vm.selectedDraftPath },
            set: { vm.selectDraft($0) }
        )
    }

    private var dropBinding: Binding<Bool> {
        Binding(
            get: { vm.isDropTargeted },
            set: { vm.isDropTargeted = $0 }
        )
    }

    var body: some View {
        NavigationSplitView {
            sidebarView
                .navigationSplitViewColumnWidth(min: 250, ideal: 280, max: 340)
        } detail: {
            Group {
                if vm.appMode == .relink {
                    RelinkView(vm: vm)
                } else {
                    detailView
                }
            }
            .frame(minWidth: 560, minHeight: 540)
            .toolbar {
                ToolbarItem(placement: .principal) {
                    Picker(
                        "工作模式",
                        selection: Binding(get: { vm.appMode }, set: { vm.appMode = $0 })
                    ) {
                        ForEach(AppMode.allCases) { mode in
                            Text(mode.rawValue).tag(mode)
                        }
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 300)
                }
                ToolbarItem(placement: .automatic) {
                    Button {
                        vm.openLocalJianyingDraftsFolder()
                    } label: {
                        Label("打开草稿目录", systemImage: "folder")
                    }
                    .help("在访达中打开本地剪映草稿目录")
                }
            }
        }
        .onAppear {
            if vm.drafts.isEmpty {
                Task { await vm.loadLocalDrafts() }
            }
        }
        .onDrop(of: [UTType.fileURL], isTargeted: dropBinding) { providers in
            handleDrop(providers: providers)
        }
        .overlay {
            if vm.isDropTargeted {
                RoundedRectangle(cornerRadius: 14)
                    .strokeBorder(Color.accentColor, style: StrokeStyle(lineWidth: 2.5, dash: [8]))
                    .background(Color.accentColor.opacity(0.08), in: RoundedRectangle(cornerRadius: 14))
                    .padding(10)
                    .overlay {
                        VStack(spacing: 8) {
                            Image(systemName: "folder.badge.plus")
                                .font(.system(size: 36))
                        Text("松开以载入草稿文件夹或回批 XML")
                            .font(.headline)
                        }
                        .padding(20)
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
                    }
            }
        }
    }

    private var sidebarView: some View {
        VStack(spacing: 0) {
            HStack {
                Text("本机草稿")
                    .font(.headline)
                Spacer()
                Button {
                    Task { await vm.loadLocalDrafts() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .help("刷新剪映/CapCut 草稿列表")

                Button {
                    vm.chooseDraftFolder()
                } label: {
                    Image(systemName: "folder.badge.plus")
                }
                .buttonStyle(.borderless)
                .help("手动选择草稿文件夹或 JSON 文件")
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            Divider()

            if vm.isLoadingDrafts && vm.drafts.isEmpty {
                Spacer()
                ProgressView("扫描草稿中...")
                    .controlSize(.small)
                Spacer()
            } else if vm.drafts.isEmpty {
                VStack(spacing: 10) {
                    Spacer()
                    Image(systemName: "film.stack")
                        .font(.system(size: 30))
                        .foregroundStyle(.secondary)
                    Text("未检测到本地草稿")
                        .font(.subheadline.weight(.medium))
                    Text("可将剪映草稿文件夹拖入窗口，\n或点击右上角打开文件夹。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    Button("选择草稿文件夹...") { vm.chooseDraftFolder() }
                        .buttonStyle(.bordered)
                    Spacer()
                }
                .padding()
            } else {
                List(vm.drafts, selection: selectionBinding) { draft in
                    draftSidebarRow(draft)
                        .tag(draft.path)
                }
                .listStyle(.sidebar)
            }

            Divider()

            HStack(spacing: 6) {
                Image(systemName: "arrow.down.doc")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text("支持拖放草稿文件夹到窗口")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
        }
    }

    private func draftSidebarRow(_ draft: DraftSummary) -> some View {
        HStack(spacing: 10) {
            if !draft.coverPath.isEmpty, let nsImage = NSImage(contentsOfFile: draft.coverPath) {
                Image(nsImage: nsImage)
                    .resizable()
                    .scaledToFill()
                    .frame(width: 44, height: 32)
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            } else {
                RoundedRectangle(cornerRadius: 6)
                    .fill(Color.accentColor.opacity(0.14))
                    .frame(width: 44, height: 32)
                    .overlay {
                        Image(systemName: "film")
                            .foregroundStyle(Color.accentColor)
                    }
            }

            VStack(alignment: .leading, spacing: 3) {
                Text(draft.name)
                    .font(.subheadline.weight(.medium))
                    .lineLimit(1)

                HStack(spacing: 5) {
                    Text(draft.app == "CapCut" ? "CapCut" : "剪映工程")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(.secondary)
                }
            }
        }
        .padding(.vertical, 3)
    }

    @ViewBuilder
    private var detailView: some View {
        if vm.isInspecting {
            VStack(spacing: 12) {
                ProgressView()
                    .controlSize(.large)
                Text("正在解析草稿与探测媒体流...")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let inspect = vm.inspectResult, let tl = vm.activeTimeline {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    headerCard(inspect: inspect, timeline: tl)

                    TimelinePreviewView(timeline: tl, vm: vm)

                    if let seg = vm.selectedSegment {
                        segmentInspectorCard(
                            seg,
                            asset: tl.media[seg.mediaPath] ?? tl.media.values.first(where: { $0.name == seg.mediaName })
                        )
                    } else if let sub = vm.selectedSubtitle {
                        subtitleInspectorCard(sub)
                    }

                    let missingMedia = tl.media.values
                        .filter { !$0.exists }
                        .sorted { lhs, rhs in
                            if lhs.type != rhs.type { return lhs.type < rhs.type }
                            return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
                        }
                    if !missingMedia.isEmpty {
                        MissingMediaTableCard(missingMedia: missingMedia, vm: vm)
                    }

                    let otherNotices = humanReadableNotices(from: tl.warnings)
                    if !otherNotices.isEmpty {
                        noticesCard(otherNotices)
                    }

                    exportCard(inspect: inspect, timeline: tl)

                    if let result = vm.exportResult {
                        exportSuccessBanner(result)
                    }
                }
                .padding(22)
            }
            .background(Color(nsColor: .windowBackgroundColor))
        } else {
            VStack(spacing: 14) {
                Image(systemName: "wand.and.stars")
                    .font(.system(size: 42))
                    .foregroundStyle(Color.accentColor)
                Text("Capcut2DaVinci")
                    .font(.title2.bold())
                Text("在左侧选择一个剪映或 CapCut 草稿，或直接将工程文件夹拖入窗口，即可预览时间线并导出为达芬奇 / Premiere 通用的 FCP7 XML。")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 420)

                if let err = vm.errorMessage {
                    errorBanner(err)
                        .frame(maxWidth: 460)
                }

                Button("选择草稿文件夹...") { vm.chooseDraftFolder() }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
            }
            .padding()
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func headerCard(inspect: InspectResponse, timeline: TimelineModel) -> some View {
        HStack(spacing: 16) {
            if !inspect.coverPath.isEmpty, let img = NSImage(contentsOfFile: inspect.coverPath) {
                Image(nsImage: img)
                    .resizable()
                    .scaledToFill()
                    .frame(width: 96, height: 60)
                    .clipShape(RoundedRectangle(cornerRadius: 9))
                    .shadow(color: .black.opacity(0.12), radius: 4, y: 2)
            } else {
                RoundedRectangle(cornerRadius: 9)
                    .fill(Color.accentColor.opacity(0.15))
                    .frame(width: 96, height: 60)
                    .overlay {
                        Image(systemName: "film.stack")
                            .font(.title2)
                            .foregroundStyle(Color.accentColor)
                    }
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .center, spacing: 10) {
                    Text(inspect.draftName)
                        .font(.title2.bold())
                    if !timeline.appVersion.isEmpty {
                        pillBadge("v\(timeline.appVersion)", color: .secondary)
                    }
                }

                HStack(spacing: 8) {
                    pillBadge("\(timeline.width) × \(timeline.height)", color: .blue)
                    pillBadge(String(format: "%.3g fps%@", timeline.fps, timeline.ntsc ? " NTSC" : ""), color: .indigo)
                    pillBadge("\(timeline.media.count) 个素材", color: .teal)
                    pillBadge("\(timeline.tracks.count) 条音视轨", color: .purple)
                    if let subCount = timeline.subtitleCount, subCount > 0 {
                        pillBadge("\(subCount) 条字幕", color: .pink)
                    }
                }

                if inspect.timelines.count > 1 {
                    Picker(
                        "当前时间线",
                        selection: Binding(
                            get: { vm.selectedTimelineId },
                            set: { vm.selectedTimelineId = $0 }
                        )
                    ) {
                        ForEach(inspect.timelines) { item in
                            Text(item.isMain == true ? "\(item.name)（主时间线）" : item.name)
                                .tag(item.timelineId)
                        }
                    }
                    .pickerStyle(.menu)
                    .frame(maxWidth: 280)
                }
            }

            Spacer()
        }
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private func pillBadge(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.caption.weight(.medium))
            .monospacedDigit()
            .foregroundStyle(color)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(color.opacity(0.12), in: Capsule())
    }

    private func segmentInspectorCard(_ seg: SegmentModel, asset: MediaModel?) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("片段详情：\(seg.mediaName)", systemImage: "info.circle")
                    .font(.headline)
                Spacer()
                if let asset {
                    Label(
                        asset.exists ? "素材在线" : "素材离线",
                        systemImage: asset.exists ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"
                    )
                    .font(.caption.weight(.medium))
                    .foregroundStyle(asset.exists ? .green : .orange)
                }
                Button {
                    vm.selectedSegment = nil
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
            }

            Grid(alignment: .leading, horizontalSpacing: 20, verticalSpacing: 6) {
                GridRow {
                    Text("时间线范围").foregroundStyle(.secondary)
                    Text("\(seg.timelineStartFrame) – \(seg.timelineEndFrame) 帧").monospacedDigit()
                    Text("素材出入点").foregroundStyle(.secondary)
                    Text("\(seg.sourceInFrame) – \(seg.sourceOutFrame) 帧").monospacedDigit()
                }
                GridRow {
                    Text("缩放 / 旋转").foregroundStyle(.secondary)
                    Text(String(format: "%.1f%% · %.1f°", seg.transform.scaleX * 100, seg.transform.rotation)).monospacedDigit()
                    Text("位移 / 不透明").foregroundStyle(.secondary)
                    Text(String(format: "(%.2f, %.2f) · %.0f%%", seg.transform.posX, seg.transform.posY, seg.transform.alpha * 100)).monospacedDigit()
                }
                GridRow {
                    Text("倍速 / 音量").foregroundStyle(.secondary)
                    Text(String(format: "%.2fx%@ · %.0f%%", seg.speed, seg.reverse ? " 倒放" : "", seg.volume * 100)).monospacedDigit()
                    Text("转场 / 音频").foregroundStyle(.secondary)
                    Text("\(seg.outgoingTransition?.name ?? "无") · \(seg.hasEmbeddedAudio ? "含内嵌音频" : "纯画面")")
                }
            }
            .font(.caption)

            if !seg.mediaPath.isEmpty {
                Text(seg.mediaPath)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                    .textSelection(.enabled)
            }
        }
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.accentColor.opacity(0.25), lineWidth: 1)
        )
    }

    private func subtitleInspectorCard(_ sub: SubtitleSegmentModel) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("字幕详情", systemImage: "captions.bubble")
                    .font(.headline)
                Spacer()
                Button {
                    vm.selectedSubtitle = nil
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
            }

            Text(sub.text)
                .font(.subheadline.weight(.medium))
                .textSelection(.enabled)
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.purple.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))

            Grid(alignment: .leading, horizontalSpacing: 20, verticalSpacing: 6) {
                GridRow {
                    Text("时间线范围").foregroundStyle(.secondary)
                    Text("\(sub.timelineStartFrame) – \(sub.timelineEndFrame) 帧").monospacedDigit()
                    Text("字体 / 字号").foregroundStyle(.secondary)
                    Text("\(sub.styleFontSummary)")
                }
                GridRow {
                    Text("颜色 / 描边").foregroundStyle(.secondary)
                    Text("\(sub.textColor) · \(sub.borderWidth > 0 ? String(format: "%.1f", sub.borderWidth) : "无")")
                    Text("位置 / 缩放").foregroundStyle(.secondary)
                    Text(String(format: "(%.2f, %.2f) · %.0f%%", sub.transform.posX, sub.transform.posY, sub.transform.scaleX * 100)).monospacedDigit()
                }
            }
            .font(.caption)
        }
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.purple.opacity(0.30), lineWidth: 1)
        )
    }

    private func humanReadableNotices(from warnings: [String]) -> [String] {
        warnings.compactMap { raw in
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.hasPrefix("Media file not found on disk") {
                return nil
            }
            if trimmed.hasPrefix("Unsupported track type '"), trimmed.hasSuffix("' skipped.") {
                let inner = trimmed
                    .replacingOccurrences(of: "Unsupported track type '", with: "")
                    .replacingOccurrences(of: "' skipped.", with: "")
                return "已跳过暂不支持的轨道类型：\(inner)"
            }
            return trimmed
        }
    }

    private func noticesCard(_ notices: [String]) -> some View {
        let isInfoOnly = notices.allSatisfy { $0.hasPrefix("已自动展开") }
        let accent: Color = isInfoOnly ? .blue : .orange
        return VStack(alignment: .leading, spacing: 6) {
            Label(
                isInfoOnly ? "解析提示" : "注意事项",
                systemImage: isInfoOnly ? "info.circle.fill" : "exclamationmark.triangle.fill"
            )
            .font(.subheadline.bold())
            .foregroundStyle(accent)
            ForEach(notices, id: \.self) { notice in
                Text("• \(notice)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(accent.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(accent.opacity(0.20), lineWidth: 1)
        )
    }

    private func exportCard(inspect: InspectResponse, timeline: TimelineModel) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("导出设置", systemImage: "square.and.arrow.up")
                .font(.headline)

            VStack(alignment: .leading, spacing: 8) {
                hintLabel(
                    "时间线格式",
                    hint: "选择要导出的时间线交换格式。达芬奇与 Premiere 推荐 FCP7 XML；Avid Media Composer 或 Pro Tools 推荐 AAF；若只需要单独导出字幕，请选择「不导出时间线」。"
                )
                HStack(spacing: 10) {
                    ForEach(ExportFormat.allCases) { fmt in
                        Button {
                            vm.setExportFormat(fmt)
                        } label: {
                            VStack(alignment: .leading, spacing: 3) {
                                HStack {
                                    Text(fmt.rawValue)
                                        .font(.subheadline.weight(.semibold))
                                        .lineLimit(1)
                                    Spacer()
                                    if vm.exportFormat == fmt {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(Color.accentColor)
                                    }
                                }
                                Text(fmt.subtitle)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(
                                vm.exportFormat == fmt
                                ? Color.accentColor.opacity(0.10)
                                : Color.primary.opacity(0.03),
                                in: RoundedRectangle(cornerRadius: 9)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 9)
                                    .strokeBorder(
                                        vm.exportFormat == fmt
                                        ? Color.accentColor
                                        : Color.primary.opacity(0.10),
                                        lineWidth: vm.exportFormat == fmt ? 1.5 : 1
                                    )
                            )
                        }
                        .buttonStyle(.plain)
                        .help(fmt.detailTooltip)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    hintLabel(
                        "字幕导出形式",
                        hint: "SRT 为最通用的纯文本字幕轨（UTF-8 BOM，导入达芬奇自动生成 ST1）；Title 为 FCPXML 1.9 Basic Title，可额外保留字体、字号、颜色、描边与位置信息。"
                    )
                    if let subCount = timeline.subtitleCount, subCount > 0 {
                        Text("（当前检测到 \(subCount) 条字幕）")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        Text("（当前草稿无字幕片段）")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                    }
                }
                HStack(spacing: 10) {
                    ForEach(SubtitleExportFormat.allCases) { sfmt in
                        Button {
                            vm.setSubtitleFormat(sfmt)
                        } label: {
                            VStack(alignment: .leading, spacing: 3) {
                                HStack {
                                    Text(sfmt.rawValue)
                                        .font(.subheadline.weight(.semibold))
                                        .lineLimit(1)
                                    Spacer()
                                    if vm.subtitleFormat == sfmt {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(Color.purple)
                                    }
                                }
                                Text(sfmt.subtitle)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(
                                vm.subtitleFormat == sfmt
                                ? Color.purple.opacity(0.10)
                                : Color.primary.opacity(0.03),
                                in: RoundedRectangle(cornerRadius: 9)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 9)
                                    .strokeBorder(
                                        vm.subtitleFormat == sfmt
                                        ? Color.purple
                                        : Color.primary.opacity(0.10),
                                        lineWidth: vm.subtitleFormat == sfmt ? 1.5 : 1
                                    )
                            )
                        }
                        .buttonStyle(.plain)
                        .help(sfmt.detailTooltip)
                    }
                }
            }

            Divider()

            HStack(spacing: 20) {
                Toggle(
                    "ffprobe 媒体探测",
                    isOn: Binding(get: { vm.probeMedia }, set: { vm.probeMedia = $0 })
                )
                .help("调用本机 ffprobe 读取在线素材的真实起始时码（Source TC）、卷号（Reel）、准确帧率（如 23.976）、总帧数及音轨信息。离线素材或关闭此项时会回退使用草稿内记录的基础参数。")
                if inspect.timelines.count > 1 {
                    Toggle(
                        "导出全部子时间线",
                        isOn: Binding(get: { vm.exportAllTimelines }, set: { vm.exportAllTimelines = $0 })
                    )
                    .help("勾选后将工程 Timelines/project.json 中的所有子时间线逐条导出为独立文件。")
                }
                if !vm.relinkDir.isEmpty {
                    Toggle(
                        "覆盖已有在线路径",
                        isOn: Binding(get: { vm.relinkExisting }, set: { vm.toggleRelinkExisting($0) })
                    )
                    .help("默认只重连找不到的离线素材；勾选后，即使工程里原本能找到代理文件，也会优先替换成所选重链接目录里的同名/去后缀原盘素材（适合直接指向 01_OCF 原片）。")
                }
            }
            .toggleStyle(.checkbox)
            .font(.subheadline)

            HStack {
                hintLabel(
                    "重链接素材目录",
                    hint: "可选：当草稿中的原素材路径失效（例如换了电脑或外接盘改名），在此选择本地素材总目录，软件会递归按文件名或去后缀名自动重连，并重新运行 ffprobe 探测 Source TC 与 Reel。"
                )
                Text(vm.relinkDir.isEmpty ? "自动识别工程内置素材（可指定外部素材/OCF目录）" : vm.relinkDir)
                    .font(.caption)
                    .foregroundStyle(vm.relinkDir.isEmpty ? .tertiary : .secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))

                if !vm.relinkDir.isEmpty {
                    Button("清除") { vm.clearRelinkFolder() }
                        .buttonStyle(.bordered)
                }
                Button("选择目录...") { vm.chooseRelinkFolder() }
                    .buttonStyle(.bordered)
            }

            HStack {
                hintLabel(
                    "输出目录",
                    hint: "导出的时间线文件（.xml / .aaf）、字幕文件（.srt / _titles.fcpxml）及摘要 JSON 将保存到此目录。"
                )
                Text(vm.outputDir)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))

                Button("更改...") { vm.chooseOutputFolder() }
                    .buttonStyle(.bordered)
            }

            if let err = vm.errorMessage {
                errorBanner(err)
            }

            HStack {
                Spacer()
                Button {
                    Task { await vm.runExport(draftPath: inspect.draftDir) }
                } label: {
                    HStack(spacing: 6) {
                        if vm.isExporting {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: "arrow.right.doc.on.clipboard")
                        }
                        Text(vm.isExporting ? "正在导出..." : vm.exportButtonTitle)
                            .fontWeight(.semibold)
                    }
                    .padding(.horizontal, 10)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(vm.isExporting)
            }
        }
        .padding(16)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private func hintLabel(_ text: String, hint: String) -> some View {
        HStack(spacing: 4) {
            Text(text)
                .font(.subheadline.weight(.medium))
            Image(systemName: "questionmark.circle")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .help(hint)
    }

    private func errorBanner(_ message: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: "xmark.octagon.fill")
                .foregroundStyle(.red)
            Text(message)
                .font(.caption)
                .textSelection(.enabled)
            Spacer()
        }
        .padding(10)
        .background(Color.red.opacity(0.09), in: RoundedRectangle(cornerRadius: 8))
    }

    private func exportSuccessBanner(_ result: ConvertResponse) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("导出完成", systemImage: "checkmark.seal.fill")
                .font(.headline)
                .foregroundStyle(.green)

            ForEach(result.exported) { item in
                let allPaths = [
                    item.xmlPath,
                    item.aafPath ?? "",
                    item.srtPath ?? "",
                    item.titleFcpxmlPath ?? "",
                ].filter { !$0.isEmpty }
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(item.timelineName)
                            .font(.subheadline.weight(.medium))
                        if !item.xmlPath.isEmpty {
                            Text("XML: \(item.xmlPath)")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                        if let aaf = item.aafPath, !aaf.isEmpty {
                            Text("AAF: \(aaf)")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                        if let srt = item.srtPath, !srt.isEmpty {
                            Text("SRT: \(srt)")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                        if let titlePath = item.titleFcpxmlPath, !titlePath.isEmpty {
                            Text("Title: \(titlePath)")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                    }
                    Spacer()
                    if !allPaths.isEmpty {
                        Button("在访达中显示") {
                            let urls = allPaths.map { URL(fileURLWithPath: $0) }
                            NSWorkspace.shared.activateFileViewerSelecting(urls)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)

                        if let resolveURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.blackmagic-design.DaVinciResolve"),
                           let openable = [item.xmlPath, item.aafPath ?? "", item.titleFcpxmlPath ?? ""].first(where: { !$0.isEmpty }) {
                            Button("用 DaVinci 打开") {
                                NSWorkspace.shared.open(
                                    [URL(fileURLWithPath: openable)],
                                    withApplicationAt: resolveURL,
                                    configuration: NSWorkspace.OpenConfiguration()
                                )
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.small)
                        }
                    }
                }
                .padding(10)
                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
            }
        }
        .padding(14)
        .background(Color.green.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.green.opacity(0.3), lineWidth: 1)
        )
    }

    private func handleDrop(providers: [NSItemProvider]) -> Bool {
        for provider in providers {
            if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                    guard let data = item as? Data,
                          let url = URL(dataRepresentation: data, relativeTo: nil) else { return }
                    DispatchQueue.main.async {
                        if url.pathExtension.lowercased() == "xml" {
                            vm.appMode = .relink
                            vm.relinkXmlPath = url.path
                            Task { await vm.refreshRelinkPreview() }
                        } else {
                            vm.addOrSelectDraft(url: url)
                        }
                    }
                }
                return true
            }
        }
        return false
    }
}

private struct MissingMediaTableCard: View {
    let missingMedia: [MediaModel]
    @ObservedObject var vm: AppViewModel

    private var videoCount: Int { missingMedia.filter { $0.type == "video" }.count }
    private var audioCount: Int { missingMedia.filter { $0.type == "audio" }.count }
    private var photoCount: Int { missingMedia.filter { $0.type != "video" && $0.type != "audio" }.count }

    private var activeTypeKindsCount: Int {
        [videoCount > 0, audioCount > 0, photoCount > 0].filter { $0 }.count
    }

    private var filteredMedia: [MediaModel] {
        switch vm.missingMediaTypeFilter {
        case "video":
            return missingMedia.filter { $0.type == "video" }
        case "audio":
            return missingMedia.filter { $0.type == "audio" }
        case "photo":
            return missingMedia.filter { $0.type != "video" && $0.type != "audio" }
        default:
            return missingMedia
        }
    }

    private var breakdownSummary: String {
        var parts: [String] = []
        if videoCount > 0 { parts.append("视频 \(videoCount)") }
        if audioCount > 0 { parts.append("音频 \(audioCount)") }
        if photoCount > 0 { parts.append("图片 \(photoCount)") }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Label("缺失媒体", systemImage: "exclamationmark.triangle.fill")
                    .font(.subheadline.bold())
                    .foregroundStyle(.orange)

                Text("\(missingMedia.count) 项")
                    .font(.caption.weight(.semibold))
                    .monospacedDigit()
                    .foregroundStyle(.orange)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(Color.orange.opacity(0.14), in: Capsule())

                if !breakdownSummary.isEmpty {
                    Text(breakdownSummary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer()

                Button {
                    vm.chooseRelinkFolder()
                } label: {
                    Label("重链接目录...", systemImage: "link.badge.plus")
                        .font(.caption)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .help("指定本地素材/代理目录以自动重新链接缺失媒体")

                Button {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        vm.missingMediaExpanded.toggle()
                    }
                } label: {
                    Image(systemName: vm.missingMediaExpanded ? "chevron.up" : "chevron.down")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .frame(width: 22, height: 22)
                }
                .buttonStyle(.borderless)
                .help(vm.missingMediaExpanded ? "收起缺失媒体列表" : "展开缺失媒体列表")
            }

            if vm.missingMediaExpanded {
                if activeTypeKindsCount > 1 {
                    HStack(spacing: 6) {
                        filterPill("全部 (\(missingMedia.count))", tag: "all")
                        if videoCount > 0 { filterPill("视频 (\(videoCount))", tag: "video") }
                        if audioCount > 0 { filterPill("音频 (\(audioCount))", tag: "audio") }
                        if photoCount > 0 { filterPill("图片 (\(photoCount))", tag: "photo") }
                        Spacer()
                    }
                }

                VStack(spacing: 0) {
                    HStack(spacing: 10) {
                        Text("类型")
                            .frame(width: 58, alignment: .leading)
                        Text("素材名")
                            .frame(width: 190, alignment: .leading)
                        Text("原工程路径")
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Text("")
                            .frame(width: 24)
                    }
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(Color.primary.opacity(0.05))

                    Divider()

                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(Array(filteredMedia.enumerated()), id: \.offset) { idx, item in
                                missingMediaRow(item: item, index: idx, isLast: idx == filteredMedia.count - 1)
                            }
                        }
                    }
                    .frame(maxHeight: 240)
                }
                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .strokeBorder(Color.primary.opacity(0.09), lineWidth: 1)
                )

                Text("导出 XML 时上述缺失素材将标记为离线；点击右上角「重链接目录…」指定素材盘即可自动重新链接并探测真实时码。")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.orange.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(Color.orange.opacity(0.22), lineWidth: 1)
        )
    }

    private func missingMediaRow(item: MediaModel, index: Int, isLast: Bool) -> some View {
        let rowKey = "\(item.type)|\(item.name)|\(item.path)"
        let displayName = item.name.isEmpty ? "未命名素材" : item.name
        let hasPath = !item.path.isEmpty
        let displayPath = hasPath ? item.path : "（草稿未记录本地路径）"
        let isCopied = (vm.copiedMissingMediaKey == rowKey)

        return VStack(spacing: 0) {
            HStack(spacing: 10) {
                mediaTypeBadge(item.type)
                    .frame(width: 58, alignment: .leading)

                Text(displayName)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(width: 190, alignment: .leading)
                    .help(displayName)

                Text(displayPath)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(hasPath ? Color.secondary : Color.gray.opacity(0.6))
                    .lineLimit(1)
                    .truncationMode(.head)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                    .help(displayPath)

                if hasPath {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(item.path, forType: .string)
                        vm.copiedMissingMediaKey = rowKey
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) {
                            if vm.copiedMissingMediaKey == rowKey {
                                vm.copiedMissingMediaKey = nil
                            }
                        }
                    } label: {
                        Image(systemName: isCopied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 10))
                            .foregroundStyle(isCopied ? Color.green : Color.secondary)
                    }
                    .buttonStyle(.borderless)
                    .frame(width: 24)
                    .help("复制原路径")
                } else {
                    Spacer().frame(width: 24)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(index % 2 == 1 ? Color.primary.opacity(0.025) : Color.clear)

            if !isLast {
                Divider().opacity(0.5)
            }
        }
    }

    private func filterPill(_ title: String, tag: String) -> some View {
        let active = (vm.missingMediaTypeFilter == tag)
        return Button {
            vm.missingMediaTypeFilter = tag
        } label: {
            Text(title)
                .font(.caption2.weight(active ? .semibold : .regular))
                .foregroundStyle(active ? Color.orange : Color.secondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(
                    active ? Color.orange.opacity(0.16) : Color.primary.opacity(0.04),
                    in: Capsule()
                )
        }
        .buttonStyle(.plain)
    }

    private func mediaTypeBadge(_ type: String) -> some View {
        let (label, icon, color): (String, String, Color) = {
            switch type {
            case "video": return ("视频", "film", .blue)
            case "audio": return ("音频", "waveform", .green)
            default: return ("图片", "photo", .purple)
            }
        }()
        return HStack(spacing: 3) {
            Image(systemName: icon)
                .font(.system(size: 9))
            Text(label)
                .font(.system(size: 10, weight: .medium))
        }
        .foregroundStyle(color)
        .padding(.horizontal, 5)
        .padding(.vertical, 2)
        .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 4))
    }
}
