import AppKit
import SwiftUI

struct RelinkView: View {
    @ObservedObject var vm: AppViewModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                inputCard

                if vm.isPreviewingRelink {
                    HStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text("正在匹配原剪映镜头与回批 XML...")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(24)
                    .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
                } else if let preview = vm.relinkPreview {
                    previewCard(preview)
                }

                exportSettingsCard

                if let result = vm.relinkResult {
                    resultCard(result)
                }
            }
            .padding(22)
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var inputCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("达芬奇调色回批 → 剪映工程", systemImage: "arrow.triangle.2.circlepath")
                    .font(.headline)
                Spacer()
                Button {
                    vm.openLocalJianyingDraftsFolder()
                } label: {
                    Label("打开本地剪映草稿目录", systemImage: "folder")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }

            HStack {
                hintLabel(
                    "原剪映工程",
                    hint: "作为回批母版的原剪映工程目录。回批会克隆它生成新草稿，原工程不会被修改，原有转场、字幕、特效与背景音乐会完整保留。",
                    width: 108
                )
                Text(vm.selectedDraftPath ?? "未选择（请在左侧点选或手动打开草稿目录）")
                    .font(.caption)
                    .foregroundStyle(vm.selectedDraftPath == nil ? .tertiary : .secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
                Button("选择草稿...") { vm.chooseDraftFolder() }
                    .buttonStyle(.bordered)
            }

            HStack {
                hintLabel(
                    "回批 XML",
                    hint: "在达芬奇调色并输出独立片段（Individual Clips）后，套对回时间线导出的 FCP7 XML。软件按时间线起止帧匹配镜头，支持带 0s/1s/2s Handle 余量的独立片段与不同文件名。",
                    width: 108
                )
                Text(vm.relinkXmlPath.isEmpty ? "请选择或拖入达芬奇套对调色片后导出的 .xml" : vm.relinkXmlPath)
                    .font(.caption)
                    .foregroundStyle(vm.relinkXmlPath.isEmpty ? .tertiary : .secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
                Button("选择 XML...") { vm.chooseRelinkXmlFile() }
                    .buttonStyle(.borderedProminent)
            }

            HStack {
                hintLabel(
                    "调色片目录",
                    hint: "可选的兜底重链接目录。如果达芬奇导出 XML 后没有移动过调色独立片段，直接留空即可；若移动了文件夹、换了硬盘或拷到另一台电脑导致 XML 原路径失效，请在此选中当前存放调色片的文件夹，软件会递归按文件名/去后缀名自动重连。",
                    width: 108
                )
                Text(vm.relinkMediaDir.isEmpty ? "可选：若调色片移动过位置，可指定目录自动重连" : vm.relinkMediaDir)
                    .font(.caption)
                    .foregroundStyle(vm.relinkMediaDir.isEmpty ? .tertiary : .secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
                if !vm.relinkMediaDir.isEmpty {
                    Button("清除") { vm.clearRelinkMediaDir() }
                        .buttonStyle(.bordered)
                }
                Button("选择目录...") { vm.chooseRelinkMediaDir() }
                    .buttonStyle(.bordered)
            }
        }
        .padding(16)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private func previewCard(_ preview: RelinkPreviewResponse) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Label("镜头替换匹配预览", systemImage: "list.bullet.rectangle")
                    .font(.headline)
                Spacer()
                pillBadge("共 \(preview.totalSegments) 镜头", color: .secondary)
                    .help("原剪映工程中所有视频轨的片段总数")
                pillBadge("已匹配 \(preview.matchedCount)", color: .green)
                    .help("按轨道层级与时间线帧区间重合度 (IoU) 成功对上的镜头数")
                if preview.unmatchedCount > 0 {
                    pillBadge("保留原片 \(preview.unmatchedCount)", color: .orange)
                        .help("回批 XML 中未找到对应时间线位置的片段（如未送调色的图片或片头），将在新草稿中保持原样")
                }
                pillBadge("在线 \(preview.onlineCount)/\(preview.matchedCount)", color: preview.onlineCount == preview.matchedCount ? .blue : .orange)
                    .help("已匹配到的调色独立片段中，在当前磁盘可直接读取的文件数")
                if preview.audioPreserveCount > 0 && vm.relinkMode == .replace {
                    pillBadge("保原声 \(preview.audioPreserveCount)", color: .teal)
                        .help("这些原镜头带同期声但调色独立片段没有音轨，导出时会自动拆出同步音轨保留原片声音")
                }
                if vm.relinkMode == .stack, let st = preview.stackedTracksCount, st > 0 {
                    pillBadge("叠放 +\(st) 轨", color: .indigo)
                        .help("将在对应原视频轨正上方新建 \(st) 条静音调色轨，并自动关闭原轨眼睛保留所有原声与音频效果")
                }
            }

            VStack(spacing: 6) {
                ForEach(preview.items) { item in
                    HStack(spacing: 10) {
                        Text(item.trackLabel)
                            .font(.caption2.bold())
                            .monospacedDigit()
                            .foregroundStyle(Color.accentColor)
                            .frame(width: 26)
                            .padding(.vertical, 3)
                            .background(Color.accentColor.opacity(0.12), in: RoundedRectangle(cornerRadius: 5))

                        Text("\(item.timelineStartFrame)–\(item.timelineEndFrame)f")
                            .font(.caption2)
                            .monospacedDigit()
                            .foregroundStyle(.secondary)
                            .frame(width: 78, alignment: .leading)

                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.origName)
                                .font(.caption.weight(.medium))
                                .lineLimit(1)
                            Text("原入出: \(item.origInFrame)–\(item.origOutFrame)f")
                                .font(.system(size: 10))
                                .monospacedDigit()
                                .foregroundStyle(.tertiary)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)

                        Image(systemName: item.matched ? "arrow.right" : "minus")
                            .font(.caption2)
                            .foregroundStyle(item.matched ? Color.green : Color.secondary)

                        if item.matched {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 4) {
                                    Text(item.gradedName)
                                        .font(.caption.weight(.medium))
                                        .lineLimit(1)
                                    if item.willPreserveAudio && vm.relinkMode == .replace {
                                        Text("保原声")
                                            .font(.system(size: 9, weight: .semibold))
                                            .foregroundStyle(.teal)
                                            .padding(.horizontal, 4)
                                            .padding(.vertical, 1)
                                            .background(Color.teal.opacity(0.12), in: Capsule())
                                    }
                                }
                                Text("新入出: \(item.newInFrame)–\(item.newOutFrame)f")
                                    .font(.system(size: 10))
                                    .monospacedDigit()
                                    .foregroundStyle(.tertiary)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)

                            Image(systemName: item.gradedExists ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                                .foregroundStyle(item.gradedExists ? .green : .orange)
                                .help(item.gradedExists ? "调色文件在线" : "调色文件离线，请检查路径或指定重链接目录")
                        } else {
                            Text("未匹配（保留原素材）")
                                .font(.caption)
                                .foregroundStyle(.orange)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(Color.primary.opacity(0.025), in: RoundedRectangle(cornerRadius: 8))
                }
            }

            if !preview.warnings.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(preview.warnings, id: \.self) { w in
                        Text("• \(w)")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.orange.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
            }
        }
        .padding(16)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private var exportSettingsCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("另存新草稿设置", systemImage: "square.and.arrow.down")
                .font(.headline)

            VStack(alignment: .leading, spacing: 8) {
                hintLabel(
                    "回批方式",
                    hint: "推荐「上层叠轨」：保持多轨遮挡顺序，在每条有匹配镜头的原视频轨正上方新建静音调色轨，并关闭原轨眼睛保留全部原声、降噪、变声与音频关键帧；「原地替换」则在原轨直接替换片段。",
                    width: 108
                )
                HStack(spacing: 10) {
                    ForEach(RelinkMode.allCases) { mode in
                        Button {
                            vm.relinkMode = mode
                        } label: {
                            VStack(alignment: .leading, spacing: 3) {
                                HStack {
                                    Text(mode.rawValue)
                                        .font(.subheadline.weight(.semibold))
                                        .lineLimit(1)
                                    Spacer()
                                    if vm.relinkMode == mode {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(Color.accentColor)
                                    }
                                }
                                Text(mode.subtitle)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(
                                vm.relinkMode == mode
                                ? Color.accentColor.opacity(0.10)
                                : Color.primary.opacity(0.03),
                                in: RoundedRectangle(cornerRadius: 9)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 9)
                                    .strokeBorder(
                                        vm.relinkMode == mode
                                        ? Color.accentColor
                                        : Color.primary.opacity(0.10),
                                        lineWidth: vm.relinkMode == mode ? 1.5 : 1
                                    )
                            )
                        }
                        .buttonStyle(.plain)
                        .help(mode.detailTooltip)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                Toggle(
                    "保留原剪映缩放与位置变换（推荐：达芬奇独立片段未烘焙缩放）",
                    isOn: Binding(get: { vm.relinkPreserveTransform }, set: { vm.relinkPreserveTransform = $0 })
                )
                .help("开启时会保留原剪映片段里的缩放、位移、旋转与相关关键帧。若在达芬奇 Deliver 页渲染独立片段时已经按时间线尺寸烘焙了缩放与位置，请取消勾选以免在剪映里二次放大。")
                if vm.relinkMode == .replace {
                    Toggle(
                        "调色片无音轨时自动保留原片声音",
                        isOn: Binding(
                            get: { vm.relinkPreserveAudio },
                            set: { val in
                                vm.relinkPreserveAudio = val
                                if !vm.relinkXmlPath.isEmpty {
                                    Task { await vm.refreshRelinkPreview() }
                                }
                            }
                        )
                    )
                    .help("若原剪映视频片段含有未静音的同期声，而达芬奇输出的调色独立片段未勾选音频（纯画面），软件会自动新增一条同步音轨引用原片原声并把调色片本身音量归零。")
                }
                Toggle(
                    "拷贝调色片进新草稿 Resources/local（默认开启，别人拿到工程可直接打开）",
                    isOn: Binding(get: { vm.relinkCopyMedia }, set: { vm.relinkCopyMedia = $0 })
                )
                .help("开启后会将所有匹配到的调色独立片段复制到新草稿的 Resources/local/ 并改写为剪映相对占位符路径，方便直接发给他人或跨机打开；取消勾选则直接引用原磁盘绝对路径（节省空间）。")
            }
            .toggleStyle(.checkbox)
            .font(.subheadline)

            Divider()

            HStack {
                hintLabel(
                    "新草稿名称",
                    hint: "另存新草稿的文件夹名与工程名；若目标目录已存在同名文件夹，会自动追加数字后缀避免覆盖。",
                    width: 96
                )
                TextField(
                    "例如：12月17日_调色回批",
                    text: Binding(get: { vm.relinkNewDraftName }, set: { vm.relinkNewDraftName = $0 })
                )
                .textFieldStyle(.roundedBorder)
            }

            HStack {
                hintLabel(
                    "输出目录",
                    hint: "新剪映草稿文件夹将生成在此目录下。若主动将其改为本机剪映 com.lveditor.draft 目录且剪映未运行，还会自动注册到剪映首页列表。",
                    width: 96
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
                Button("打开本地草稿目录") { vm.openLocalJianyingDraftsFolder() }
                    .buttonStyle(.bordered)
            }

            if let err = vm.relinkErrorMessage {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
                    Text(err).font(.caption).textSelection(.enabled)
                    Spacer()
                }
                .padding(10)
                .background(Color.red.opacity(0.09), in: RoundedRectangle(cornerRadius: 8))
            }

            HStack {
                Spacer()
                Button {
                    Task { await vm.runRelink() }
                } label: {
                    HStack(spacing: 6) {
                        if vm.isRunningRelink {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: "checkmark.arrow.trianglehead.counterclockwise")
                        }
                        Text(vm.isRunningRelink ? "正在生成回批草稿..." : "生成回批剪映草稿")
                            .fontWeight(.semibold)
                    }
                    .padding(.horizontal, 10)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(vm.selectedDraftPath == nil || vm.relinkXmlPath.isEmpty || vm.isRunningRelink)
            }
        }
        .padding(16)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private func resultCard(_ result: RelinkResultResponse) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("回批草稿已生成（原工程未被修改）", systemImage: "checkmark.seal.fill")
                .font(.headline)
                .foregroundStyle(.green)

            Text(result.newDraftDir)
                .font(.caption)
                .foregroundStyle(.secondary)
                .textSelection(.enabled)

            HStack(spacing: 8) {
                pillBadge("已替换 \(result.matchedCount)/\(result.totalSegments) 镜头", color: .green)
                if let st = result.stackedTracksCount, st > 0 {
                    pillBadge("新建上层调色轨 \(st) 条", color: .indigo)
                }
                if result.audioPreservedCount > 0 {
                    pillBadge("已保留原声 \(result.audioPreservedCount) 段", color: .teal)
                }
                if result.registeredInJianying {
                    pillBadge("已加入剪映首页列表", color: .blue)
                }
            }

            if !result.warnings.isEmpty {
                ForEach(result.warnings, id: \.self) { w in
                    Text("• \(w)")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
            }

            HStack(spacing: 10) {
                Button("在访达中显示新草稿") {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: result.newDraftDir)])
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)

                Button("打开本地剪映草稿目录") {
                    vm.openLocalJianyingDraftsFolder()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.green.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.green.opacity(0.3), lineWidth: 1)
        )
    }

    private func hintLabel(_ text: String, hint: String, width: CGFloat) -> some View {
        HStack(spacing: 4) {
            Text(text)
                .font(.subheadline.weight(.medium))
                .lineLimit(1)
            Image(systemName: "questionmark.circle")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .frame(width: width, alignment: .leading)
        .help(hint)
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
}
