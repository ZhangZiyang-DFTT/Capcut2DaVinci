"""Subtitle and Title exporters (.srt and FCPXML Basic Title .fcpxml)."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import List, Tuple
from xml.dom import minidom
from xml.etree.ElementTree import Element, SubElement, tostring

from ..media_probe import classify_fps
from ..models import SubtitleSegmentIR, TimelineIR
from .fcp7_xml import us_to_frames

BASIC_TITLE_UID = ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"


def _us_to_srt_timestamp(us: int) -> str:
    ms = max(0, int(round(us / 1000.0)))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _collect_active_subtitles(timeline: TimelineIR) -> List[Tuple[int, SubtitleSegmentIR]]:
    items: List[Tuple[int, SubtitleSegmentIR]] = []
    for t_idx, track in enumerate(timeline.subtitle_tracks):
        if track.mute:
            continue
        for seg in track.segments:
            if seg.text.strip() and seg.target_duration_us > 0:
                items.append((t_idx, seg))
    items.sort(key=lambda pair: (pair[1].target_start_us, pair[0]))
    return items


def export_srt(
    timeline: TimelineIR,
    output_path: Path,
    *,
    offset_us: int = 0,
) -> Path:
    """Export timeline text/subtitle tracks to a UTF-8 BOM .srt file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    items = _collect_active_subtitles(timeline)
    blocks: List[str] = []
    for idx, (_, seg) in enumerate(items, start=1):
        start_us = max(0, seg.target_start_us + offset_us)
        end_us = max(start_us + 1000, seg.target_start_us + seg.target_duration_us + offset_us)
        blocks.append(
            f"{idx}\n{_us_to_srt_timestamp(start_us)} --> {_us_to_srt_timestamp(end_us)}\n{seg.text}\n"
        )

    content = "\n".join(blocks)
    with output_path.open("w", encoding="utf-8-sig") as f:
        f.write(content)
    return output_path


def _fcpxml_frame_duration(fps: float, ntsc: bool) -> str:
    tb, is_ntsc = classify_fps(fps)
    if is_ntsc or ntsc:
        return f"1001/{tb * 1000}s"
    return f"1/{max(1, tb)}s"


def _fcpxml_frames_time(us: int, fps: float, ntsc: bool) -> str:
    if us <= 0:
        return "0s"
    tb, is_ntsc = classify_fps(fps)
    frames = max(0, us_to_frames(us, fps))
    if frames == 0:
        return "0s"
    if is_ntsc or ntsc:
        frac = Fraction(frames * 1001, tb * 1000)
    else:
        frac = Fraction(frames, max(1, tb))
    if frac.denominator == 1:
        return f"{frac.numerator}s"
    return f"{frac.numerator}/{frac.denominator}s"


def _hex_to_fcpxml_rgba(hex_color: str, alpha: float = 1.0) -> str:
    cleaned = (hex_color or "#ffffff").strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            r = int(cleaned[0:2], 16) / 255.0
            g = int(cleaned[2:4], 16) / 255.0
            b = int(cleaned[4:6], 16) / 255.0
            a = max(0.0, min(1.0, float(alpha)))
            return f"{r:.4f} {g:.4f} {b:.4f} {a:.4f}"
        except ValueError:
            pass
    return f"1 1 1 {max(0.0, min(1.0, float(alpha))):.4f}"


def export_title_fcpxml(timeline: TimelineIR, output_path: Path) -> Path:
    """Export timeline text/subtitle tracks as an FCPXML 1.9 Basic Title timeline."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    tb, ntsc = classify_fps(timeline.fps)
    total_dur_str = _fcpxml_frames_time(max(1_000_000 // max(1, tb), timeline.duration_us), timeline.fps, ntsc)
    frame_dur_str = _fcpxml_frame_duration(timeline.fps, ntsc)

    root = Element("fcpxml", version="1.9")
    resources = SubElement(root, "resources")
    SubElement(
        resources,
        "format",
        id="r1",
        name=f"FFVideoFormat{timeline.width}x{timeline.height}p{tb}",
        frameDuration=frame_dur_str,
        width=str(timeline.width),
        height=str(timeline.height),
        colorSpace="1-1-1 (Rec. 709)",
    )
    SubElement(
        resources,
        "effect",
        id="r2",
        name="Basic Title",
        uid=BASIC_TITLE_UID,
    )

    library = SubElement(root, "library")
    event = SubElement(library, "event", name="Capcut2DaVinci Subtitles")
    project = SubElement(event, "project", name=f"{timeline.name}_Titles")
    seq = SubElement(
        project,
        "sequence",
        format="r1",
        tcStart="0s",
        tcFormat="DF" if (ntsc and tb in (30, 60)) else "NDF",
        duration=total_dur_str,
    )
    spine = SubElement(seq, "spine")
    gap = SubElement(
        spine,
        "gap",
        name="Gap",
        offset="0s",
        start="0s",
        duration=total_dur_str,
    )

    align_map = {0: "left", 1: "center", 2: "right"}
    aspect = (timeline.width / timeline.height) if timeline.height > 0 else (16.0 / 9.0)
    scale_px = max(6.0, timeline.height / 150.0)

    title_counter = 0
    for lane_idx, track in enumerate(timeline.subtitle_tracks, start=1):
        if track.mute:
            continue
        for seg in track.segments:
            if not seg.text.strip() or seg.target_duration_us <= 0:
                continue
            title_counter += 1
            style_id = f"ts-{title_counter}"
            first_line = seg.text.splitlines()[0].strip() if seg.text.strip() else f"Title {title_counter}"

            dur_frames = max(1, us_to_frames(seg.target_duration_us, timeline.fps))
            dur_us_quant = int(round(dur_frames * 1_000_000 / timeline.fps)) if timeline.fps > 0 else seg.target_duration_us

            title_elem = SubElement(
                gap,
                "title",
                ref="r2",
                lane=str(lane_idx),
                name=first_line[:40],
                offset=_fcpxml_frames_time(seg.target_start_us, timeline.fps, ntsc),
                duration=_fcpxml_frames_time(dur_us_quant, timeline.fps, ntsc),
                start="0s",
            )

            text_elem = SubElement(title_elem, "text")
            ts_ref = SubElement(text_elem, "text-style", ref=style_id)
            ts_ref.text = seg.text

            style_def = SubElement(title_elem, "text-style-def", id=style_id)
            font_name = seg.style.font_name or "PingFang SC"
            font_size_px = max(18, int(round(seg.style.font_size * scale_px))) if seg.style.font_size > 0 else max(36, int(round(timeline.height * 0.055)))

            ts_attrs = {
                "font": font_name,
                "fontSize": str(font_size_px),
                "fontColor": _hex_to_fcpxml_rgba(seg.style.text_color, seg.transform.alpha),
                "alignment": align_map.get(seg.style.alignment, "center"),
            }
            if seg.style.bold:
                ts_attrs["bold"] = "1"
            if seg.style.italic:
                ts_attrs["italic"] = "1"
            if seg.style.border_width > 0:
                ts_attrs["strokeColor"] = _hex_to_fcpxml_rgba(seg.style.border_color, 1.0)
                ts_attrs["strokeWidth"] = f"{seg.style.border_width * 4:.2f}"
            SubElement(style_def, "text-style", **ts_attrs)

            # Convert Jianying normalized half-canvas coordinates to FCPXML % of frame height
            t = seg.transform
            pos_x_pct = t.pos_x * 50.0 * aspect
            pos_y_pct = t.pos_y * 50.0
            sx = -t.scale_x if t.flip_h else t.scale_x
            sy = -t.scale_y if t.flip_v else t.scale_y
            if (
                abs(pos_x_pct) > 1e-4
                or abs(pos_y_pct) > 1e-4
                or abs(sx - 1.0) > 1e-4
                or abs(sy - 1.0) > 1e-4
                or abs(t.rotation) > 1e-4
            ):
                adj_attrs = {
                    "position": f"{pos_x_pct:.4f} {pos_y_pct:.4f}",
                    "scale": f"{sx:.4f} {sy:.4f}",
                }
                if abs(t.rotation) > 1e-4:
                    adj_attrs["rotation"] = f"{-t.rotation:.4f}"
                SubElement(title_elem, "adjust-transform", **adj_attrs)

            if t.alpha < 0.9999:
                SubElement(title_elem, "adjust-blend", amount=f"{max(0.0, t.alpha):.4f}")

    raw_xml = tostring(root, encoding="unicode")
    pretty_str = minidom.parseString(raw_xml).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    body_lines = [line for line in pretty_str.splitlines() if not line.lstrip().startswith("<?xml")]
    clean_body = "\n".join(body_lines).lstrip()

    with output_path.open("w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write("<!DOCTYPE fcpxml>\n")
        f.write(clean_body)
        f.write("\n")

    return output_path
