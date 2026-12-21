import SwiftUI

struct TimelinePreviewView: View {
    let timeline: TimelineModel
    @ObservedObject var vm: AppViewModel

    private var videoTracks: [TrackModel] {
        timeline.tracks.filter { $0.type == "video" }.reversed()
    }

    private var audioTracks: [TrackModel] {
        timeline.tracks.filter { $0.type == "audio" }
    }

    private var subtitleTracks: [SubtitleTrackModel] {
        timeline.subtitleTracks ?? []
    }

    private var totalFrames: Int {
        max(1, timeline.durationFrames)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("时间线轨道预览", systemImage: "timeline.selection")
                    .font(.headline)
                Spacer()
                Text("总长 \(String(format: "%.2f", timeline.durationSec))s · \(timeline.durationFrames) 帧")
                    .font(.caption)
                    .monospacedDigit()
                    .foregroundStyle(.secondary)
            }

            VStack(spacing: 6) {
                rulerView

                if videoTracks.isEmpty && audioTracks.isEmpty && subtitleTracks.isEmpty {
                    Text("当前时间线暂无视频、音频或字幕片段")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, minHeight: 72)
                } else {
                    if !subtitleTracks.isEmpty {
                        ForEach(Array(subtitleTracks.reversed().enumerated()), id: \.element.id) { idx, strack in
                            let label = "T\(subtitleTracks.count - idx)"
                            subtitleTrackRow(label: label, track: strack)
                        }
                        if !videoTracks.isEmpty || !audioTracks.isEmpty {
                            Divider().padding(.vertical, 2)
                        }
                    }

                    ForEach(Array(videoTracks.enumerated()), id: \.element.id) { idx, track in
                        let label = "V\(videoTracks.count - idx)"
                        trackRow(label: label, track: track, isAudio: false)
                    }

                    if !audioTracks.isEmpty {
                        Divider().padding(.vertical, 2)
                        ForEach(Array(audioTracks.enumerated()), id: \.element.id) { idx, track in
                            trackRow(label: "A\(idx + 1)", track: track, isAudio: true)
                        }
                    } else {
                        HStack(spacing: 8) {
                            Text("A1")
                                .font(.caption2.bold())
                                .monospacedDigit()
                                .foregroundStyle(.secondary)
                                .frame(width: 28, alignment: .center)
                                .padding(.vertical, 4)
                                .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 5))
                            Text("无音轨（导出时自动生成规范空音轨占位）")
                                .font(.caption)
                                .foregroundStyle(.tertiary)
                            Spacer()
                        }
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                    }
                }
            }
            .padding(12)
            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
            .overlay(
                RoundedRectangle(cornerRadius: 12)
                    .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
            )
        }
    }

    private var rulerView: some View {
        GeometryReader { geo in
            let laneWidth = max(1, geo.size.width - 42)
            HStack(spacing: 8) {
                Spacer().frame(width: 28)
                ZStack(alignment: .leading) {
                    ForEach(0...4, id: \.self) { step in
                        let frac = CGFloat(step) / 4.0
                        let sec = timeline.durationSec * Double(step) / 4.0
                        VStack(alignment: .leading, spacing: 2) {
                            Text(String(format: "%.1fs", sec))
                                .font(.system(size: 10))
                                .monospacedDigit()
                                .foregroundStyle(.tertiary)
                            Rectangle()
                                .fill(Color.primary.opacity(0.15))
                                .frame(width: 1, height: 5)
                        }
                        .offset(x: min(laneWidth - 26, frac * laneWidth))
                    }
                }
                .frame(height: 20)
            }
        }
        .frame(height: 20)
    }

    private func trackRow(label: String, track: TrackModel, isAudio: Bool) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.caption2.bold())
                .monospacedDigit()
                .foregroundStyle(isAudio ? Color.teal : Color.accentColor)
                .frame(width: 28, alignment: .center)
                .padding(.vertical, 10)
                .background(
                    (isAudio ? Color.teal : Color.accentColor).opacity(0.12),
                    in: RoundedRectangle(cornerRadius: 6)
                )

            GeometryReader { geo in
                let totalW = max(1, geo.size.width)
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 6)
                        .fill(Color.primary.opacity(0.03))

                    ForEach(track.segments) { seg in
                        let startFrac = CGFloat(seg.timelineStartFrame) / CGFloat(totalFrames)
                        let durFrac = max(0.015, CGFloat(seg.timelineEndFrame - seg.timelineStartFrame) / CGFloat(totalFrames))
                        let x = startFrac * totalW
                        let w = max(18, durFrac * totalW - 1.5)
                        let isSelected = vm.selectedSegment?.id == seg.id

                        clipBlock(seg: seg, width: w, isAudio: isAudio, isSelected: isSelected)
                            .offset(x: x)
                            .onTapGesture {
                                withAnimation(.easeInOut(duration: 0.15)) {
                                    vm.selectedSubtitle = nil
                                    vm.selectedSegment = (vm.selectedSegment?.id == seg.id) ? nil : seg
                                }
                            }
                    }
                }
            }
            .frame(height: 36)
        }
    }

    private func clipBlock(seg: SegmentModel, width: CGFloat, isAudio: Bool, isSelected: Bool) -> some View {
        let baseColor: Color = isAudio ? .teal : .accentColor
        return ZStack(alignment: .leading) {
            RoundedRectangle(cornerRadius: 6)
                .fill(baseColor.opacity(isSelected ? 0.34 : 0.20))
                .overlay(
                    RoundedRectangle(cornerRadius: 6)
                        .strokeBorder(isSelected ? baseColor : baseColor.opacity(0.45), lineWidth: isSelected ? 1.8 : 1)
                )

            HStack(spacing: 4) {
                Text(seg.mediaName)
                    .font(.caption2.weight(.medium))
                    .lineLimit(1)
                    .truncationMode(.middle)

                if width > 72 && seg.transform.isModified {
                    Image(systemName: "arrow.up.left.and.arrow.down.right")
                        .font(.system(size: 9))
                        .foregroundStyle(.orange)
                }
                if width > 86 && seg.outgoingTransition != nil {
                    Image(systemName: "diamond.fill")
                        .font(.system(size: 8))
                        .foregroundStyle(.purple)
                }
                if width > 96 && abs(seg.speed - 1.0) > 1e-2 {
                    Text(String(format: "%.1fx", seg.speed))
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(.pink)
                }
            }
            .padding(.horizontal, 6)
        }
        .frame(width: width, height: 34)
        .help("\(seg.mediaName) · 时间线 \(seg.timelineStartFrame)–\(seg.timelineEndFrame)f")
    }

    private func subtitleTrackRow(label: String, track: SubtitleTrackModel) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.caption2.bold())
                .monospacedDigit()
                .foregroundStyle(Color.purple)
                .frame(width: 28, alignment: .center)
                .padding(.vertical, 8)
                .background(Color.purple.opacity(0.12), in: RoundedRectangle(cornerRadius: 6))

            GeometryReader { geo in
                let totalW = max(1, geo.size.width)
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 6)
                        .fill(Color.primary.opacity(0.03))

                    ForEach(track.segments) { sub in
                        let startFrac = CGFloat(sub.timelineStartFrame) / CGFloat(totalFrames)
                        let durFrac = max(0.015, CGFloat(sub.timelineEndFrame - sub.timelineStartFrame) / CGFloat(totalFrames))
                        let x = startFrac * totalW
                        let w = max(18, durFrac * totalW - 1.5)
                        let isSelected = vm.selectedSubtitle?.id == sub.id

                        ZStack(alignment: .leading) {
                            RoundedRectangle(cornerRadius: 6)
                                .fill(Color.purple.opacity(isSelected ? 0.34 : 0.18))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 6)
                                        .strokeBorder(isSelected ? Color.purple : Color.purple.opacity(0.45), lineWidth: isSelected ? 1.8 : 1)
                                )
                            Text(sub.text)
                                .font(.caption2.weight(.medium))
                                .lineLimit(1)
                                .truncationMode(.tail)
                                .padding(.horizontal, 6)
                        }
                        .frame(width: w, height: 30)
                        .offset(x: x)
                        .help("\(sub.text) · \(sub.timelineStartFrame)–\(sub.timelineEndFrame)f")
                        .onTapGesture {
                            withAnimation(.easeInOut(duration: 0.15)) {
                                vm.selectedSegment = nil
                                vm.selectedSubtitle = (vm.selectedSubtitle?.id == sub.id) ? nil : sub
                            }
                        }
                    }
                }
            }
            .frame(height: 32)
        }
    }
}
