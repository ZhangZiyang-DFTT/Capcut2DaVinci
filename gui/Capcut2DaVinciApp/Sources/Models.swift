import Foundation

struct DraftSummary: Identifiable, Codable, Hashable {
    var id: String { path }
    let name: String
    let path: String
    let encrypted: Bool
    let app: String
    let coverPath: String
    let modifiedTs: Double

    enum CodingKeys: String, CodingKey {
        case name, path, encrypted, app
        case coverPath = "cover_path"
        case modifiedTs = "modified_ts"
    }
}

struct InspectResponse: Codable {
    let draftName: String
    let draftDir: String
    let coverPath: String
    let timelines: [TimelineModel]

    enum CodingKeys: String, CodingKey {
        case draftName = "draft_name"
        case draftDir = "draft_dir"
        case coverPath = "cover_path"
        case timelines
    }
}

struct TimelineModel: Identifiable, Codable, Hashable {
    var id: String { timelineId }
    let name: String
    let timelineId: String
    let appVersion: String
    let width: Int
    let height: Int
    let fps: Double
    let ntsc: Bool
    let durationSec: Double
    let durationFrames: Int
    let timeUnitDetected: String
    let warnings: [String]
    let markers: [MarkerModel]
    let media: [String: MediaModel]
    let tracks: [TrackModel]
    let subtitleTracks: [SubtitleTrackModel]?
    let subtitleCount: Int?
    let isMain: Bool?

    enum CodingKeys: String, CodingKey {
        case name
        case timelineId = "timeline_id"
        case appVersion = "app_version"
        case width, height, fps, ntsc
        case durationSec = "duration_sec"
        case durationFrames = "duration_frames"
        case timeUnitDetected = "time_unit_detected"
        case warnings, markers, media, tracks
        case subtitleTracks = "subtitle_tracks"
        case subtitleCount = "subtitle_count"
        case isMain = "is_main"
    }
}

struct MarkerModel: Identifiable, Codable, Hashable {
    var id: String { "\(frame)-\(name)" }
    let name: String
    let comment: String
    let frame: Int
    let durationFrames: Int

    enum CodingKeys: String, CodingKey {
        case name, comment, frame
        case durationFrames = "duration_frames"
    }
}

struct MediaModel: Codable, Hashable {
    let name: String
    let path: String
    let type: String
    let width: Int
    let height: Int
    let fps: Double
    let ntsc: Bool
    let durationFrames: Int
    let hasVideo: Bool
    let hasAudio: Bool
    let audioChannels: Int?
    let audioSampleRate: Int?
    let exists: Bool
    let probed: Bool
    let timecode: String?

    enum CodingKeys: String, CodingKey {
        case name, path, type, width, height, fps, ntsc
        case durationFrames = "duration_frames"
        case hasVideo = "has_video"
        case hasAudio = "has_audio"
        case audioChannels = "audio_channels"
        case audioSampleRate = "audio_sample_rate"
        case exists, probed, timecode
    }
}

struct TrackModel: Identifiable, Codable, Hashable {
    var id: String { "\(type)-\(index)" }
    let index: Int
    let type: String
    let renderIndex: Int
    let mute: Bool
    let segments: [SegmentModel]

    enum CodingKeys: String, CodingKey {
        case index, type
        case renderIndex = "render_index"
        case mute, segments
    }
}

struct SegmentModel: Identifiable, Codable, Hashable {
    var id: String { segmentId }
    let segmentId: String
    let mediaName: String
    let mediaPath: String
    let timelineStartFrame: Int
    let timelineEndFrame: Int
    let sourceInFrame: Int
    let sourceOutFrame: Int
    let speed: Double
    let reverse: Bool
    let isCurveSpeed: Bool?
    let volume: Double
    let mute: Bool
    let hasEmbeddedAudio: Bool
    let transform: TransformModel
    let outgoingTransition: TransitionModel?
    let audioFade: AudioFadeModel?
    let notes: [String]?

    enum CodingKeys: String, CodingKey {
        case segmentId = "segment_id"
        case mediaName = "media_name"
        case mediaPath = "media_path"
        case timelineStartFrame = "timeline_start_frame"
        case timelineEndFrame = "timeline_end_frame"
        case sourceInFrame = "source_in_frame"
        case sourceOutFrame = "source_out_frame"
        case speed, reverse
        case isCurveSpeed = "is_curve_speed"
        case volume, mute
        case hasEmbeddedAudio = "has_embedded_audio"
        case transform
        case outgoingTransition = "outgoing_transition"
        case audioFade = "audio_fade"
        case notes
    }
}

struct TransformModel: Codable, Hashable {
    let scaleX: Double
    let scaleY: Double
    let posX: Double
    let posY: Double
    let rotation: Double
    let alpha: Double

    enum CodingKeys: String, CodingKey {
        case scaleX = "scale_x"
        case scaleY = "scale_y"
        case posX = "pos_x"
        case posY = "pos_y"
        case rotation, alpha
    }

    var isModified: Bool {
        abs(scaleX - 1.0) > 1e-3 || abs(scaleY - 1.0) > 1e-3 ||
        abs(posX) > 1e-3 || abs(posY) > 1e-3 ||
        abs(rotation) > 1e-3 || abs(alpha - 1.0) > 1e-3
    }
}

struct TransitionModel: Codable, Hashable {
    let name: String
    let durationFrames: Int
    let isOverlap: Bool

    enum CodingKeys: String, CodingKey {
        case name
        case durationFrames = "duration_frames"
        case isOverlap = "is_overlap"
    }
}

struct SubtitleTrackModel: Identifiable, Codable, Hashable {
    var id: String { "\(type)-\(index)" }
    let index: Int
    let type: String
    let renderIndex: Int
    let mute: Bool
    let segments: [SubtitleSegmentModel]

    enum CodingKeys: String, CodingKey {
        case index, type
        case renderIndex = "render_index"
        case mute, segments
    }
}

struct SubtitleSegmentModel: Identifiable, Codable, Hashable {
    var id: String { segmentId }
    let segmentId: String
    let text: String
    let timelineStartFrame: Int
    let timelineEndFrame: Int
    let fontName: String
    let fontSize: Double
    let textColor: String
    let borderColor: String
    let borderWidth: Double
    let isSubtitle: Bool
    let transform: TransformModel

    var styleFontSummary: String {
        let f = fontName.isEmpty ? "默认字体" : fontName
        let sz = fontSize > 0 ? String(format: "%.0f", fontSize) : "默认"
        return "\(f) · \(sz)"
    }

    enum CodingKeys: String, CodingKey {
        case segmentId = "segment_id"
        case text
        case timelineStartFrame = "timeline_start_frame"
        case timelineEndFrame = "timeline_end_frame"
        case fontName = "font_name"
        case fontSize = "font_size"
        case textColor = "text_color"
        case borderColor = "border_color"
        case borderWidth = "border_width"
        case isSubtitle = "is_subtitle"
        case transform
    }
}

struct AudioFadeModel: Codable, Hashable {
    let fadeInFrames: Int
    let fadeOutFrames: Int

    enum CodingKeys: String, CodingKey {
        case fadeInFrames = "fade_in_frames"
        case fadeOutFrames = "fade_out_frames"
    }
}

struct ConvertResponse: Codable {
    let exported: [ExportedItem]
}

struct ExportedItem: Identifiable, Codable, Hashable {
    var id: String { timelineId + xmlPath + (aafPath ?? "") + (srtPath ?? "") + (titleFcpxmlPath ?? "") }
    let timelineId: String
    let timelineName: String
    let xmlPath: String
    let aafPath: String?
    let srtPath: String?
    let titleFcpxmlPath: String?
    let summaryPath: String
    let warnings: [String]

    enum CodingKeys: String, CodingKey {
        case timelineId = "timeline_id"
        case timelineName = "timeline_name"
        case xmlPath = "xml_path"
        case aafPath = "aaf_path"
        case srtPath = "srt_path"
        case titleFcpxmlPath = "title_fcpxml_path"
        case summaryPath = "summary_path"
        case warnings
    }
}

enum ExportFormat: String, CaseIterable, Identifiable {
    case fcp7xml = "FCP7 XML (.xml)"
    case aaf = "AAF (.aaf)"
    case both = "XML + AAF"
    case none = "不导出时间线"

    var id: String { rawValue }
    var cliValue: String {
        switch self {
        case .fcp7xml: return "xml"
        case .aaf: return "aaf"
        case .both: return "both"
        case .none: return "none"
        }
    }
    var subtitle: String {
        switch self {
        case .fcp7xml: return "DaVinci Resolve · Premiere Pro"
        case .aaf: return "Avid MC · DaVinci · Pro Tools"
        case .both: return "同时导出 .xml 与 .aaf"
        case .none: return "仅单独导出字幕文件"
        }
    }
    var buttonTitle: String {
        switch self {
        case .fcp7xml: return "导出 FCP7 XML"
        case .aaf: return "导出 AAF"
        case .both: return "导出 XML + AAF"
        case .none: return "仅导出字幕"
        }
    }
    var detailTooltip: String {
        switch self {
        case .fcp7xml: return "导出 FCP7 XML (xmeml v5)，广泛兼容 DaVinci Resolve 与 Premiere Pro，包含出入点、缩放位移关键帧、变速、转场、音画链接与 Source TC / Reel。"
        case .aaf: return "导出标准 AAF (.aaf)，面向 Avid Media Composer、DaVinci Resolve 与 Pro Tools，引用外部媒体路径并携带时间码、卷号、转场与音频增益。"
        case .both: return "同时生成 .xml 与 .aaf 两种时间线文件。"
        case .none: return "跳过视频/音频时间线，仅单独导出下方所选的字幕文件。"
        }
    }
}

enum SubtitleExportFormat: String, CaseIterable, Identifiable {
    case none = "不导出字幕"
    case srt = "SRT (.srt)"
    case title = "Title (.fcpxml)"
    case both = "SRT + Title"

    var id: String { rawValue }
    var cliValue: String {
        switch self {
        case .none: return "none"
        case .srt: return "srt"
        case .title: return "title"
        case .both: return "both"
        }
    }
    var subtitle: String {
        switch self {
        case .none: return "仅导出视频/音频时间线"
        case .srt: return "通用字幕轨（达芬奇 / PR）"
        case .title: return "带位置与样式的 Title 轨"
        case .both: return "同时导出 .srt 与 _titles.fcpxml"
        }
    }
    var shortTitle: String {
        switch self {
        case .none: return ""
        case .srt: return "SRT"
        case .title: return "Title"
        case .both: return "SRT + Title"
        }
    }
    var detailTooltip: String {
        switch self {
        case .none: return "不生成字幕文件。"
        case .srt: return "生成 UTF-8 BOM 编码的通用 .srt 字幕文件，导入达芬奇或 PR 可直接生成原生字幕轨。"
        case .title: return "生成 FCPXML 1.9 Basic Title (_titles.fcpxml)，在达芬奇/FCP 中可保留字体、字号、颜色、描边及屏幕位置。"
        case .both: return "同时生成 .srt 与 _titles.fcpxml 两种字幕文件。"
        }
    }
}

enum AppMode: String, CaseIterable, Identifiable {
    case export = "剪映 → 达芬奇"
    case relink = "达芬奇回批 → 剪映"

    var id: String { rawValue }
}

enum RelinkMode: String, CaseIterable, Identifiable {
    case stack = "上层叠轨（推荐）"
    case replace = "原地替换"

    var id: String { rawValue }
    var cliValue: String {
        switch self {
        case .stack: return "stack"
        case .replace: return "replace"
        }
    }
    var subtitle: String {
        switch self {
        case .stack: return "原轨关画面保原声 · 上层叠调色轨"
        case .replace: return "直接在原视频轨替换片段"
        }
    }
    var detailTooltip: String {
        switch self {
        case .stack:
            return "在每条有匹配镜头的原视频轨正上方克隆叠放一条静音的调色轨（严格保持多轨遮挡顺序，不盖住未调色叠层/字幕/特效），并关闭原轨「眼睛」隐藏原画面——原片同期声、人声降噪、变声、音频关键帧 100% 保留，随时点眼睛 A/B 对比。"
        case .replace:
            return "直接在原视频轨上把匹配片段替换成调色独立片段（无额外视频轨）。若调色片无音轨且开启保原声，会拆出一条同步音轨引用原片声音。"
        }
    }
}

struct RelinkPreviewResponse: Codable {
    let draftName: String
    let draftDir: String
    let xmlPath: String
    let xmlName: String
    let totalSegments: Int
    let matchedCount: Int
    let unmatchedCount: Int
    let onlineCount: Int
    let audioPreserveCount: Int
    let stackedTracksCount: Int?
    let jianyingDraftsRoot: String
    let items: [RelinkMatchItemModel]
    let warnings: [String]

    enum CodingKeys: String, CodingKey {
        case draftName = "draft_name"
        case draftDir = "draft_dir"
        case xmlPath = "xml_path"
        case xmlName = "xml_name"
        case totalSegments = "total_segments"
        case matchedCount = "matched_count"
        case unmatchedCount = "unmatched_count"
        case onlineCount = "online_count"
        case audioPreserveCount = "audio_preserve_count"
        case stackedTracksCount = "stacked_tracks_count"
        case jianyingDraftsRoot = "jianying_drafts_root"
        case items, warnings
    }
}

struct RelinkMatchItemModel: Identifiable, Codable, Hashable {
    var id: String { "\(trackLabel)-\(timelineStartFrame)-\(timelineEndFrame)-\(origName)" }
    let trackLabel: String
    let timelineStartFrame: Int
    let timelineEndFrame: Int
    let origName: String
    let origInFrame: Int
    let origOutFrame: Int
    let matched: Bool
    let gradedName: String
    let gradedPath: String
    let gradedExists: Bool
    let gradedHasAudio: Bool
    let newInFrame: Int
    let newOutFrame: Int
    let iou: Double
    let willPreserveAudio: Bool

    enum CodingKeys: String, CodingKey {
        case trackLabel = "track_label"
        case timelineStartFrame = "timeline_start_frame"
        case timelineEndFrame = "timeline_end_frame"
        case origName = "orig_name"
        case origInFrame = "orig_in_frame"
        case origOutFrame = "orig_out_frame"
        case matched
        case gradedName = "graded_name"
        case gradedPath = "graded_path"
        case gradedExists = "graded_exists"
        case gradedHasAudio = "graded_has_audio"
        case newInFrame = "new_in_frame"
        case newOutFrame = "new_out_frame"
        case iou
        case willPreserveAudio = "will_preserve_audio"
    }
}

struct RelinkResultResponse: Codable {
    let newDraftDir: String
    let newDraftName: String
    let newDraftId: String
    let relinkMode: String?
    let stackedTracksCount: Int?
    let jianyingDraftsRoot: String
    let registeredInJianying: Bool
    let totalSegments: Int
    let matchedCount: Int
    let unmatchedCount: Int
    let onlineCount: Int
    let audioPreservedCount: Int
    let warnings: [String]

    enum CodingKeys: String, CodingKey {
        case newDraftDir = "new_draft_dir"
        case newDraftName = "new_draft_name"
        case newDraftId = "new_draft_id"
        case relinkMode = "relink_mode"
        case stackedTracksCount = "stacked_tracks_count"
        case jianyingDraftsRoot = "jianying_drafts_root"
        case registeredInJianying = "registered_in_jianying"
        case totalSegments = "total_segments"
        case matchedCount = "matched_count"
        case unmatchedCount = "unmatched_count"
        case onlineCount = "online_count"
        case audioPreservedCount = "audio_preserved_count"
        case warnings
    }
}
