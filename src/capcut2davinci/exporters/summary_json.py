"""Human-readable Timeline JSON summary exporter for verification & debugging."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from .fcp7_xml import us_to_frames
from ..models import TimelineIR


def timeline_to_dict(timeline: TimelineIR) -> Dict[str, Any]:
    """Serialize TimelineIR into a JSON-friendly dictionary."""
    fps = timeline.fps
    data: Dict[str, Any] = {
        "name": timeline.name,
        "timeline_id": timeline.timeline_id,
        "app_version": timeline.app_version,
        "width": timeline.width,
        "height": timeline.height,
        "fps": timeline.fps,
        "ntsc": timeline.ntsc,
        "duration_sec": round(timeline.duration_us / 1_000_000, 6),
        "duration_frames": us_to_frames(timeline.duration_us, fps),
        "time_unit_detected": timeline.time_unit,
        "warnings": timeline.warnings,
        "markers": [
            {
                "name": m.name,
                "comment": m.comment,
                "frame": us_to_frames(m.time_us, fps),
                "duration_frames": us_to_frames(m.duration_us, fps),
            }
            for m in timeline.markers
        ],
        "media": {
            key: {
                "name": a.name,
                "path": a.path,
                "type": a.media_type,
                "width": a.width,
                "height": a.height,
                "fps": a.fps,
                "ntsc": a.ntsc,
                "duration_frames": a.duration_frames,
                "has_video": a.has_video,
                "has_audio": a.has_audio,
                "audio_channels": a.audio_channels,
                "audio_sample_rate": a.audio_sample_rate,
                "exists": a.exists,
                "probed": a.probed,
                "timecode": a.timecode,
                "reel_name": a.reel_name,
            }
            for key, a in timeline.media.items()
        },
        "tracks": [],
        "subtitle_tracks": [],
        "subtitle_count": sum(len(st.segments) for st in timeline.subtitle_tracks),
    }

    for i, tr in enumerate(timeline.tracks):
        segs_out = []
        for s in tr.segments:
            asset = timeline.media.get(s.media_key)
            seg_dict: Dict[str, Any] = {
                "segment_id": s.segment_id,
                "media_name": asset.name if asset else "",
                "media_path": asset.path if asset else "",
                "timeline_start_frame": us_to_frames(s.target_start_us, fps),
                "timeline_end_frame": us_to_frames(s.target_start_us + s.target_duration_us, fps),
                "source_in_frame": us_to_frames(s.source_start_us, fps),
                "source_out_frame": us_to_frames(s.source_start_us + s.source_duration_us, fps),
                "speed": s.speed.speed,
                "reverse": s.speed.reverse,
                "is_curve_speed": s.speed.is_curve,
                "volume": s.volume,
                "mute": s.mute,
                "has_embedded_audio": s.has_embedded_audio,
                "transform": {
                    "scale_x": s.transform.scale_x,
                    "scale_y": s.transform.scale_y,
                    "pos_x": s.transform.pos_x,
                    "pos_y": s.transform.pos_y,
                    "rotation": s.transform.rotation,
                    "alpha": s.transform.alpha,
                },
            }
            if s.outgoing_transition:
                seg_dict["outgoing_transition"] = {
                    "name": s.outgoing_transition.name,
                    "duration_frames": us_to_frames(s.outgoing_transition.duration_us, fps),
                    "is_overlap": s.outgoing_transition.is_overlap,
                }
            if s.audio_fade and (s.audio_fade.fade_in_us or s.audio_fade.fade_out_us):
                seg_dict["audio_fade"] = {
                    "fade_in_frames": us_to_frames(s.audio_fade.fade_in_us, fps),
                    "fade_out_frames": us_to_frames(s.audio_fade.fade_out_us, fps),
                }
            if s.notes:
                seg_dict["notes"] = s.notes
            segs_out.append(seg_dict)

        data["tracks"].append(
            {
                "index": i,
                "type": tr.track_type,
                "render_index": tr.render_index,
                "mute": tr.mute,
                "segments": segs_out,
            }
        )

    for i, st in enumerate(timeline.subtitle_tracks):
        sub_segs_out = []
        for s in st.segments:
            sub_segs_out.append(
                {
                    "segment_id": s.segment_id,
                    "text": s.text,
                    "timeline_start_frame": us_to_frames(s.target_start_us, fps),
                    "timeline_end_frame": us_to_frames(s.target_start_us + s.target_duration_us, fps),
                    "font_name": s.style.font_name,
                    "font_size": s.style.font_size,
                    "text_color": s.style.text_color,
                    "border_color": s.style.border_color,
                    "border_width": s.style.border_width,
                    "is_subtitle": s.style.is_subtitle,
                    "transform": {
                        "scale_x": s.transform.scale_x,
                        "scale_y": s.transform.scale_y,
                        "pos_x": s.transform.pos_x,
                        "pos_y": s.transform.pos_y,
                        "rotation": s.transform.rotation,
                        "alpha": s.transform.alpha,
                    },
                }
            )
        data["subtitle_tracks"].append(
            {
                "index": i,
                "type": st.track_type,
                "render_index": st.render_index,
                "mute": st.mute,
                "segments": sub_segs_out,
            }
        )
    return data


def export_summary_json(timeline: TimelineIR, output_path: Path) -> Path:
    """Write a structured JSON summary of TimelineIR for inspection."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    data = timeline_to_dict(timeline)

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")

    return output_path
