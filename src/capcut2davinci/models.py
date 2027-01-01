"""Intermediate Representation (IR) data models for timeline conversion."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class MediaAsset:
    """Unique physical media asset referenced by one or more Jianying material IDs."""

    media_key: str
    path: str
    name: str
    media_type: str  # "video", "audio", "photo"
    duration_us: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    ntsc: bool = False
    duration_frames: int = 0
    has_video: bool = True
    has_audio: bool = False
    audio_sample_rate: int = 48000
    audio_channels: int = 2
    audio_depth: int = 16
    timecode: Optional[str] = None
    reel_name: Optional[str] = None
    probed: bool = False
    exists: bool = False


@dataclass
class ClipTransform:
    """Spatial transform & compositing parameters in Jianying coordinates."""

    scale_x: float = 1.0
    scale_y: float = 1.0
    pos_x: float = 0.0  # Jianying normalized half-canvas width (+right)
    pos_y: float = 0.0  # Jianying normalized half-canvas height (+up)
    rotation: float = 0.0  # Clockwise degrees
    alpha: float = 1.0  # 0.0 .. 1.0
    flip_h: bool = False
    flip_v: bool = False
    crop_left: float = 0.0  # 0.0 .. 1.0 fraction cropped from left edge
    crop_right: float = 0.0  # 0.0 .. 1.0 fraction cropped from right edge
    crop_top: float = 0.0  # 0.0 .. 1.0 fraction cropped from top edge
    crop_bottom: float = 0.0  # 0.0 .. 1.0 fraction cropped from bottom edge
    composite_mode: str = ""  # Optional FCP7 compositemode (e.g. "screen" for black chroma key)

    def has_crop(self) -> bool:
        return (
            self.crop_left > 1e-4
            or self.crop_right > 1e-4
            or self.crop_top > 1e-4
            or self.crop_bottom > 1e-4
        )

    def is_identity(self) -> bool:
        return (
            abs(self.scale_x - 1.0) < 1e-6
            and abs(self.scale_y - 1.0) < 1e-6
            and abs(self.pos_x) < 1e-6
            and abs(self.pos_y) < 1e-6
            and abs(self.rotation) < 1e-6
            and abs(self.alpha - 1.0) < 1e-6
            and not self.flip_h
            and not self.flip_v
            and not self.has_crop()
        )


@dataclass
class KeyframePoint:
    """A single keyframe at time_offset_us relative to segment start."""

    time_offset_us: int
    value: float


@dataclass
class ClipKeyframes:
    """Normalized per-property keyframes extracted from common_keyframes."""

    pos_x: List[KeyframePoint] = field(default_factory=list)
    pos_y: List[KeyframePoint] = field(default_factory=list)
    scale_x: List[KeyframePoint] = field(default_factory=list)
    scale_y: List[KeyframePoint] = field(default_factory=list)
    rotation: List[KeyframePoint] = field(default_factory=list)
    alpha: List[KeyframePoint] = field(default_factory=list)
    volume: List[KeyframePoint] = field(default_factory=list)

    def has_any(self) -> bool:
        return any(
            [
                self.pos_x,
                self.pos_y,
                self.scale_x,
                self.scale_y,
                self.rotation,
                self.alpha,
                self.volume,
            ]
        )


@dataclass
class SpeedInfo:
    """Playback speed metadata for a segment."""

    speed: float = 1.0
    reverse: bool = False
    is_curve: bool = False
    curve_points: List[Tuple[float, float]] = field(default_factory=list)

    def is_normal(self) -> bool:
        return abs(self.speed - 1.0) < 1e-3 and not self.reverse and not self.is_curve


@dataclass
class TransitionIR:
    """Transition attached to a segment (typically between previous clip and this clip)."""

    name: str
    duration_us: int
    is_overlap: bool = True
    effect_id: str = ""
    resource_id: str = ""


@dataclass
class AudioFadeIR:
    """Audio fade-in / fade-out durations in microseconds."""

    fade_in_us: int = 0
    fade_out_us: int = 0


@dataclass
class MarkerIR:
    """Timeline/clip marker for unmapped effects or conversion notes."""

    name: str
    comment: str
    time_us: int
    duration_us: int = 0
    color: str = "blue"


@dataclass
class SegmentIR:
    """Normalized timeline clip segment."""

    segment_id: str
    material_id: str
    media_key: str
    track_type: str  # "video" or "audio"
    target_start_us: int
    target_duration_us: int
    source_start_us: int
    source_duration_us: int
    speed: SpeedInfo = field(default_factory=SpeedInfo)
    volume: float = 1.0
    mute: bool = False
    transform: ClipTransform = field(default_factory=ClipTransform)
    keyframes: ClipKeyframes = field(default_factory=ClipKeyframes)
    audio_fade: Optional[AudioFadeIR] = None
    outgoing_transition: Optional[TransitionIR] = None
    has_embedded_audio: bool = False
    audio_separated: bool = False
    notes: List[str] = field(default_factory=list)
    raw_extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TrackIR:
    """Normalized timeline track."""

    track_id: str
    track_type: str  # "video" or "audio"
    name: str = ""
    render_index: int = 0
    mute: bool = False
    segments: List[SegmentIR] = field(default_factory=list)


@dataclass
class SubtitleStyle:
    """Typography & styling metadata for a Jianying text/subtitle item."""

    font_name: str = ""
    font_path: str = ""
    font_size: float = 0.0
    text_color: str = "#ffffff"
    border_color: str = "#000000"
    border_width: float = 0.0
    bold: bool = False
    italic: bool = False
    underline: bool = False
    alignment: int = 1  # 0=left, 1=center, 2=right
    is_subtitle: bool = True


@dataclass
class SubtitleSegmentIR:
    """Normalized text / subtitle segment on the timeline."""

    segment_id: str
    material_id: str
    text: str
    target_start_us: int
    target_duration_us: int
    transform: ClipTransform = field(default_factory=ClipTransform)
    keyframes: ClipKeyframes = field(default_factory=ClipKeyframes)
    style: SubtitleStyle = field(default_factory=SubtitleStyle)


@dataclass
class SubtitleTrackIR:
    """Normalized timeline text / subtitle track."""

    track_id: str
    track_type: str = "text"
    name: str = ""
    render_index: int = 0
    mute: bool = False
    segments: List[SubtitleSegmentIR] = field(default_factory=list)


@dataclass
class TimelineIR:
    """Complete normalized timeline ready for export."""

    name: str
    timeline_id: str
    width: int
    height: int
    fps: float
    ntsc: bool
    duration_us: int
    time_unit: str = "us"
    media: Dict[str, MediaAsset] = field(default_factory=dict)
    tracks: List[TrackIR] = field(default_factory=list)
    subtitle_tracks: List[SubtitleTrackIR] = field(default_factory=list)
    markers: List[MarkerIR] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    source_draft_dir: str = ""
    app_version: str = ""
