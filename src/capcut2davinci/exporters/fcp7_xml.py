"""FCP7 XML (xmeml v5) exporter tailored for DaVinci Resolve."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote
from xml.dom import minidom
from xml.etree.ElementTree import Element, SubElement, tostring

from ..media_probe import classify_fps, timecode_to_frames
from ..models import (
    AudioFadeIR,
    ClipKeyframes,
    ClipTransform,
    MarkerIR,
    MediaAsset,
    SegmentIR,
    TimelineIR,
    TrackIR,
    TransitionIR,
)
from ..transform import (
    jianying_alpha_to_fcp7_opacity,
    jianying_pos_to_fcp7_center,
    jianying_scale_to_fcp7_percent,
)


def us_to_frames(us: int, fps: float) -> int:
    if fps <= 0:
        return 0
    return int(round(us * fps / 1_000_000))


def path_to_fcp7_url(path: str) -> str:
    """Convert a POSIX or Windows path to a DaVinci Resolve / FCP7 file:///... URL."""
    if not path:
        return ""
    norm = path.replace("\\", "/")
    if norm.startswith("/"):
        return f"file://{quote(norm, safe='/')}"
    return f"file:///{quote(norm, safe='/:')}"


def _add_text(parent: Element, tag: str, text: str) -> Element:
    elem = SubElement(parent, tag)
    elem.text = text
    return elem


def _add_rate(parent: Element, timebase: int, ntsc: bool) -> Element:
    rate = SubElement(parent, "rate")
    _add_text(rate, "timebase", str(timebase))
    _add_text(rate, "ntsc", "TRUE" if ntsc else "FALSE")
    return rate


def _map_transition(trans: TransitionIR) -> Tuple[str, str, bool, Optional[Tuple[int, int, int]]]:
    """Map Jianying transition name to FCP7 (name, effectid, is_exact, optional_rgb_color)."""
    n = trans.name.strip()
    nl = n.lower()

    if any(k in nl for k in ("闪黑", "黑场", "dip to black", "fade to black")):
        return "Dip to Color Dissolve", "Dip to Color Dissolve", True, (0, 0, 0)
    if any(k in nl for k in ("闪白", "白场", "dip to white", "fade to white")):
        return "Dip to Color Dissolve", "Dip to Color Dissolve", True, (255, 255, 255)
    if any(k in nl for k in ("叠化", "溶解", "混合", "cross dissolve", "dissolve", "mix")):
        return "Cross Dissolve", "Cross Dissolve", True, None
    if any(k in nl for k in ("擦除", "划像", "wipe")):
        return "Edge Wipe", "Edge Wipe", True, None
    if any(k in nl for k in ("推", "滑动", "push", "slide")):
        return "Push Slide", "Push Slide", True, None

    # Unmapped Jianying-specific transition -> fallback to Cross Dissolve + marker
    return "Cross Dissolve", "Cross Dissolve", False, None


@dataclass
class _QuantizedClip:
    seg: SegmentIR
    asset: MediaAsset
    start_frame: int
    end_frame: int
    in_frame: int
    out_frame: int
    file_id: str
    clip_id: str


def _quantize_segment(
    seg: SegmentIR,
    asset: MediaAsset,
    fps: float,
    file_id: str,
    clip_id: str,
) -> _QuantizedClip:
    start_f = us_to_frames(seg.target_start_us, fps)
    end_f = us_to_frames(seg.target_start_us + seg.target_duration_us, fps)
    if end_f <= start_f:
        end_f = start_f + 1
    dur_f = end_f - start_f

    in_f = max(0, us_to_frames(seg.source_start_us, fps))
    if seg.speed.is_normal():
        out_f = in_f + dur_f
        if asset.duration_frames > 0 and out_f > asset.duration_frames and asset.media_type != "photo":
            if asset.duration_frames >= dur_f:
                out_f = asset.duration_frames
                in_f = max(0, out_f - dur_f)
            else:
                out_f = asset.duration_frames
    else:
        src_dur_f = max(1, us_to_frames(seg.source_duration_us, fps))
        out_f = in_f + src_dur_f
        if asset.duration_frames > 0 and out_f > asset.duration_frames and asset.media_type != "photo":
            out_f = asset.duration_frames

    return _QuantizedClip(
        seg=seg,
        asset=asset,
        start_frame=start_f,
        end_frame=end_f,
        in_frame=in_f,
        out_frame=out_f,
        file_id=file_id,
        clip_id=clip_id,
    )


def _emit_file_element(
    parent: Element,
    asset: MediaAsset,
    file_id: str,
    emitted_files: set,
    seq_timebase: int,
    seq_ntsc: bool,
) -> None:
    if file_id in emitted_files:
        SubElement(parent, "file", id=file_id)
        return

    emitted_files.add(file_id)
    file_elem = SubElement(parent, "file", id=file_id)
    disk_name = os.path.basename(asset.path) if asset.path else ""
    _add_text(file_elem, "name", disk_name or asset.name or file_id)
    if asset.path:
        _add_text(file_elem, "pathurl", path_to_fcp7_url(asset.path))

    f_tb, f_ntsc = classify_fps(asset.fps) if asset.fps > 0 else (seq_timebase, seq_ntsc)
    _add_rate(file_elem, f_tb, f_ntsc)
    _add_text(file_elem, "duration", str(max(1, asset.duration_frames)))

    tc_elem = SubElement(file_elem, "timecode")
    _add_rate(tc_elem, f_tb, f_ntsc)
    parsed_tc = timecode_to_frames(asset.timecode, f_tb)
    if parsed_tc is not None and asset.timecode:
        tc_frame, is_df = parsed_tc
        _add_text(tc_elem, "string", asset.timecode)
        _add_text(tc_elem, "frame", str(tc_frame))
        _add_text(tc_elem, "displayformat", "DF" if is_df else "NDF")
    else:
        _add_text(tc_elem, "string", "00:00:00:00")
        _add_text(tc_elem, "frame", "0")
        _add_text(tc_elem, "displayformat", "NDF")
    if asset.reel_name:
        reel_elem = SubElement(tc_elem, "reel")
        _add_text(reel_elem, "name", asset.reel_name)

    media = SubElement(file_elem, "media")
    if asset.has_video:
        v = SubElement(media, "video")
        sc = SubElement(v, "samplecharacteristics")
        _add_rate(sc, f_tb, f_ntsc)
        _add_text(sc, "width", str(asset.width or 1920))
        _add_text(sc, "height", str(asset.height or 1080))
        _add_text(sc, "anamorphic", "FALSE")
        _add_text(sc, "pixelaspectratio", "square")
        _add_text(sc, "fielddominance", "none")

    if asset.has_audio:
        a = SubElement(media, "audio")
        sc = SubElement(a, "samplecharacteristics")
        _add_text(sc, "depth", str(asset.audio_depth))
        _add_text(sc, "samplerate", str(asset.audio_sample_rate))
        _add_text(a, "channelcount", str(asset.audio_channels))


def _add_param(
    effect: Element,
    param_id: str,
    name: str,
    value: Optional[str] = None,
    *,
    vmin: Optional[str] = None,
    vmax: Optional[str] = None,
    keyframes: Optional[List[Tuple[int, str]]] = None,
) -> Element:
    p = SubElement(effect, "parameter", authoringApp="PremierePro")
    _add_text(p, "parameterid", param_id)
    _add_text(p, "name", name)
    if vmin is not None:
        _add_text(p, "valuemin", vmin)
    if vmax is not None:
        _add_text(p, "valuemax", vmax)
    if keyframes:
        for frame_when, kf_val in keyframes:
            kf = SubElement(p, "keyframe")
            _add_text(kf, "when", str(frame_when))
            _add_text(kf, "value", kf_val)
    elif value is not None:
        _add_text(p, "value", value)
    return p


def _emit_video_filters(
    clip_elem: Element,
    qclip: _QuantizedClip,
    fps: float,
) -> None:
    seg = qclip.seg
    t: ClipTransform = seg.transform
    kfs: ClipKeyframes = seg.keyframes

    has_scale = abs(t.scale_x - 1.0) > 1e-4 or abs(t.scale_y - 1.0) > 1e-4 or bool(kfs.scale_x)
    has_pos = abs(t.pos_x) > 1e-4 or abs(t.pos_y) > 1e-4 or bool(kfs.pos_x) or bool(kfs.pos_y)
    has_rot = abs(t.rotation) > 1e-4 or bool(kfs.rotation)
    has_alpha = abs(t.alpha - 1.0) > 1e-4 or bool(kfs.alpha)

    if has_scale or has_pos or has_rot:
        filt = SubElement(clip_elem, "filter")
        _add_text(filt, "enabled", "TRUE")
        _add_text(filt, "start", "0")
        _add_text(filt, "end", str(max(1, qclip.out_frame)))
        eff = SubElement(filt, "effect")
        _add_text(eff, "name", "Basic Motion")
        _add_text(eff, "effectid", "basic")
        _add_text(eff, "effectcategory", "motion")
        _add_text(eff, "effecttype", "motion")
        _add_text(eff, "mediatype", "video")

        if has_scale:
            scale_pct, _ = jianying_scale_to_fcp7_percent(t.scale_x, t.scale_y)
            kf_list = (
                [(qclip.in_frame + us_to_frames(p.time_offset_us, fps), f"{p.value * 100.0:.4f}") for p in kfs.scale_x]
                if kfs.scale_x
                else None
            )
            _add_param(
                eff,
                "scale",
                "Scale",
                value=None if kf_list else f"{scale_pct:.4f}",
                vmin="0",
                vmax="10000",
                keyframes=kf_list,
            )

        if has_rot:
            kf_list = (
                [(qclip.in_frame + us_to_frames(p.time_offset_us, fps), f"{p.value:.4f}") for p in kfs.rotation]
                if kfs.rotation
                else None
            )
            _add_param(
                eff,
                "rotation",
                "Rotation",
                value=None if kf_list else f"{t.rotation:.4f}",
                vmin="-8640",
                vmax="8640",
                keyframes=kf_list,
            )

        if has_pos:
            if kfs.pos_x or kfs.pos_y:
                # Merge x and y keyframe timestamps
                times = sorted({p.time_offset_us for p in kfs.pos_x} | {p.time_offset_us for p in kfs.pos_y})
                px_map = {p.time_offset_us: p.value for p in kfs.pos_x}
                py_map = {p.time_offset_us: p.value for p in kfs.pos_y}
                p = SubElement(eff, "parameter", authoringApp="PremierePro")
                _add_text(p, "parameterid", "center")
                _add_text(p, "name", "Center")
                cur_x, cur_y = t.pos_x, t.pos_y
                for ts in times:
                    if ts in px_map:
                        cur_x = px_map[ts]
                    if ts in py_map:
                        cur_y = py_map[ts]
                    hx, vy = jianying_pos_to_fcp7_center(cur_x, cur_y)
                    kf = SubElement(p, "keyframe")
                    _add_text(kf, "when", str(qclip.in_frame + us_to_frames(ts, fps)))
                    val = SubElement(kf, "value")
                    _add_text(val, "horiz", f"{hx:.6f}")
                    _add_text(val, "vert", f"{vy:.6f}")
            else:
                hx, vy = jianying_pos_to_fcp7_center(t.pos_x, t.pos_y)
                p = SubElement(eff, "parameter", authoringApp="PremierePro")
                _add_text(p, "parameterid", "center")
                _add_text(p, "name", "Center")
                val = SubElement(p, "value")
                _add_text(val, "horiz", f"{hx:.6f}")
                _add_text(val, "vert", f"{vy:.6f}")

    if has_alpha:
        filt = SubElement(clip_elem, "filter")
        _add_text(filt, "enabled", "TRUE")
        eff = SubElement(filt, "effect")
        _add_text(eff, "name", "Opacity")
        _add_text(eff, "effectid", "opacity")
        _add_text(eff, "effectcategory", "motion")
        _add_text(eff, "effecttype", "motion")
        _add_text(eff, "mediatype", "video")
        kf_list = (
            [(qclip.in_frame + us_to_frames(p.time_offset_us, fps), f"{jianying_alpha_to_fcp7_opacity(p.value):.2f}") for p in kfs.alpha]
            if kfs.alpha
            else None
        )
        _add_param(
            eff,
            "opacity",
            "opacity",
            value=None if kf_list else f"{jianying_alpha_to_fcp7_opacity(t.alpha):.2f}",
            vmin="0",
            vmax="100",
            keyframes=kf_list,
        )

    if not seg.speed.is_normal():
        filt = SubElement(clip_elem, "filter")
        _add_text(filt, "enabled", "TRUE")
        eff = SubElement(filt, "effect")
        _add_text(eff, "name", "Time Remap")
        _add_text(eff, "effectid", "timeremap")
        _add_text(eff, "effectcategory", "motion")
        _add_text(eff, "effecttype", "motion")
        _add_text(eff, "mediatype", "video")
        speed_pct = seg.speed.speed * 100.0
        if seg.speed.reverse:
            speed_pct = -abs(speed_pct)
        _add_param(eff, "variablespeed", "variablespeed", value="0", vmin="0", vmax="1")
        _add_param(eff, "speed", "speed", value=f"{speed_pct:.4f}", vmin="-10000", vmax="10000")
        _add_param(eff, "reverse", "reverse", value="TRUE" if seg.speed.reverse else "FALSE")
        _add_param(eff, "frameblending", "frameblending", value="FALSE")


def _emit_audio_levels_filter(
    clip_elem: Element,
    qclip: _QuantizedClip,
    fps: float,
) -> None:
    seg = qclip.seg
    fade: Optional[AudioFadeIR] = seg.audio_fade
    kfs = seg.keyframes.volume

    has_vol = abs(seg.volume - 1.0) > 1e-4 or bool(kfs) or (
        fade is not None and (fade.fade_in_us > 0 or fade.fade_out_us > 0)
    )
    if not has_vol:
        return

    filt = SubElement(clip_elem, "filter")
    _add_text(filt, "enabled", "TRUE")
    eff = SubElement(filt, "effect")
    _add_text(eff, "name", "Audio Levels")
    _add_text(eff, "effectid", "audiolevels")
    _add_text(eff, "effectcategory", "audiolevels")
    _add_text(eff, "effecttype", "audiolevels")
    _add_text(eff, "mediatype", "audio")

    keyframe_pairs: List[Tuple[int, str]] = []
    if kfs:
        for p in kfs:
            keyframe_pairs.append((qclip.in_frame + us_to_frames(p.time_offset_us, fps), f"{max(0.0, p.value):.4f}"))
    elif fade is not None and (fade.fade_in_us > 0 or fade.fade_out_us > 0):
        clip_len = max(1, qclip.out_frame - qclip.in_frame)
        in_f = qclip.in_frame
        out_f = qclip.out_frame
        fade_in_f = min(clip_len, us_to_frames(fade.fade_in_us, fps))
        fade_out_f = min(clip_len, us_to_frames(fade.fade_out_us, fps))
        vol = max(0.0, seg.volume)

        if fade_in_f > 0:
            keyframe_pairs.append((in_f, "0.0000"))
            keyframe_pairs.append((in_f + fade_in_f, f"{vol:.4f}"))
        else:
            keyframe_pairs.append((in_f, f"{vol:.4f}"))

        if fade_out_f > 0:
            out_start = max(in_f + fade_in_f, out_f - fade_out_f)
            if out_start > keyframe_pairs[-1][0]:
                keyframe_pairs.append((out_start, f"{vol:.4f}"))
            keyframe_pairs.append((out_f, "0.0000"))

    _add_param(
        eff,
        "level",
        "Level",
        value=None if keyframe_pairs else f"{max(0.0, seg.volume):.4f}",
        vmin="0",
        vmax="3.98107",
        keyframes=keyframe_pairs or None,
    )


def _emit_transition_item(
    track_elem: Element,
    trans: TransitionIR,
    t_start: int,
    t_end: int,
    alignment: str,
    timebase: int,
    ntsc: bool,
    extra_markers: List[MarkerIR],
    cut_us: int,
) -> None:
    mapped_name, effect_id, is_exact, color_rgb = _map_transition(trans)
    if not is_exact:
        extra_markers.append(
            MarkerIR(
                name=f"Jianying Transition: {trans.name}",
                comment=f"Original transition '{trans.name}' mapped to {mapped_name} in FCP7 XML.",
                time_us=cut_us,
                duration_us=trans.duration_us,
                color="purple",
            )
        )

    ti = SubElement(track_elem, "transitionitem")
    _add_rate(ti, timebase, ntsc)
    _add_text(ti, "start", str(t_start))
    _add_text(ti, "end", str(t_end))
    _add_text(ti, "alignment", alignment)

    eff = SubElement(ti, "effect")
    _add_text(eff, "name", mapped_name)
    _add_text(eff, "effectid", effect_id)
    _add_text(eff, "effecttype", "transition")
    _add_text(eff, "mediatype", "video")
    _add_text(eff, "effectcategory", "Dissolve" if "Dissolve" in effect_id else "Transition")

    if color_rgb is not None:
        p = SubElement(eff, "parameter", authoringApp="PremierePro")
        _add_text(p, "parameterid", "color")
        _add_text(p, "name", "Color")
        val = SubElement(p, "value")
        _add_text(val, "alpha", "255")
        _add_text(val, "red", str(color_rgb[0]))
        _add_text(val, "green", str(color_rgb[1]))
        _add_text(val, "blue", str(color_rgb[2]))


def _emit_audio_transition_item(
    track_elem: Element,
    t_start: int,
    t_end: int,
    alignment: str,
    timebase: int,
    ntsc: bool,
) -> None:
    ti = SubElement(track_elem, "transitionitem")
    _add_rate(ti, timebase, ntsc)
    _add_text(ti, "start", str(t_start))
    _add_text(ti, "end", str(t_end))
    _add_text(ti, "alignment", alignment)

    eff = SubElement(ti, "effect")
    _add_text(eff, "name", "Cross Fade (+3dB)")
    _add_text(eff, "effectid", "KGAudioTransCrossFade3dB")
    _add_text(eff, "effecttype", "transition")
    _add_text(eff, "mediatype", "audio")
    _add_text(eff, "effectcategory", "Audio Transitions")


def _build_track_items_with_transitions(
    track: TrackIR,
    timeline: TimelineIR,
    file_ids: Dict[str, str],
    clip_id_prefix: str,
    extra_markers: List[MarkerIR],
) -> Tuple[List[_QuantizedClip], Dict[int, Tuple[int, int, str, TransitionIR]]]:
    """Quantize clips on a track and resolve valid transition boundaries."""
    qclips: List[_QuantizedClip] = []
    for i, seg in enumerate(track.segments):
        asset = timeline.media[seg.media_key]
        fid = file_ids[seg.media_key]
        cid = f"{clip_id_prefix}-{i + 1}"
        qclips.append(_quantize_segment(seg, asset, timeline.fps, fid, cid))

    # Align nearly-touching adjacent cuts by <= 1 frame jitter
    for i in range(len(qclips) - 1):
        cur = qclips[i]
        nxt = qclips[i + 1]
        if abs(cur.end_frame - nxt.start_frame) == 1:
            # Snap next start to cur end if original microsecond gap was <= 5ms
            gap_us = abs((nxt.seg.target_start_us) - (cur.seg.target_start_us + cur.seg.target_duration_us))
            if gap_us <= 5000:
                diff = cur.end_frame - nxt.start_frame
                nxt.start_frame += diff
                if nxt.seg.speed.is_normal():
                    nxt.end_frame = nxt.start_frame + (nxt.out_frame - nxt.in_frame)

    transitions_after: Dict[int, Tuple[int, int, str, TransitionIR]] = {}
    for i in range(len(qclips) - 1):
        cur = qclips[i]
        nxt = qclips[i + 1]
        trans = cur.seg.outgoing_transition
        if trans is None:
            continue
        if abs(cur.end_frame - nxt.start_frame) > 1:
            extra_markers.append(
                MarkerIR(
                    name=f"Skipped Transition: {trans.name}",
                    comment="Clips are not adjacent on track; transition omitted.",
                    time_us=cur.seg.target_start_us + cur.seg.target_duration_us,
                    color="red",
                )
            )
            continue

        cut_frame = cur.end_frame
        desired_frames = max(2, us_to_frames(trans.duration_us, timeline.fps))
        tail_handle = (
            cur.asset.duration_frames - cur.out_frame
            if cur.asset.duration_frames > 0 and cur.asset.media_type != "photo"
            else desired_frames
        )
        tail_handle = max(0, tail_handle)
        head_handle = max(0, nxt.in_frame if nxt.asset.media_type != "photo" else desired_frames)

        half_l = desired_frames // 2
        half_r = desired_frames - half_l

        if tail_handle >= half_l and head_handle >= half_r:
            t_start, t_end, align = cut_frame - half_l, cut_frame + half_r, "center"
        elif tail_handle >= desired_frames and head_handle == 0:
            t_start, t_end, align = cut_frame, cut_frame + desired_frames, "start"
        elif head_handle >= desired_frames and tail_handle == 0:
            t_start, t_end, align = cut_frame - desired_frames, cut_frame, "end"
        else:
            clamped_l = min(half_l, tail_handle)
            clamped_r = min(half_r, head_handle)
            if clamped_l + clamped_r >= 2:
                t_start = cut_frame - clamped_l
                t_end = cut_frame + clamped_r
                align = "center" if (clamped_l > 0 and clamped_r > 0) else ("start" if clamped_r > 0 else "end")
            else:
                extra_markers.append(
                    MarkerIR(
                        name=f"Skipped Transition: {trans.name}",
                        comment="Insufficient source media handles for transition in DaVinci Resolve.",
                        time_us=cur.seg.target_start_us + cur.seg.target_duration_us,
                        color="red",
                    )
                )
                continue

        transitions_after[i] = (t_start, t_end, align, trans)

    return qclips, transitions_after


def export_fcp7_xml(timeline: TimelineIR, output_path: Path) -> Path:
    """Export TimelineIR as a DaVinci Resolve compatible FCP7 XML (xmeml v5) file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    seq_tb, seq_ntsc = classify_fps(timeline.fps)
    total_frames = max(1, us_to_frames(timeline.duration_us, timeline.fps))

    # Stable file IDs and masterclip IDs for unique MediaAssets
    file_ids: Dict[str, str] = {}
    masterclip_ids: Dict[str, str] = {}
    for idx, media_key in enumerate(timeline.media.keys(), start=1):
        file_ids[media_key] = f"file-{idx}"
        masterclip_ids[media_key] = f"masterclip-{idx}"
    emitted_files: set = set()
    extra_markers: List[MarkerIR] = list(timeline.markers)

    xmeml = Element("xmeml", version="5")
    seq = SubElement(xmeml, "sequence", id="sequence-1")
    _add_text(seq, "name", timeline.name)
    _add_text(seq, "duration", str(total_frames))
    _add_rate(seq, seq_tb, seq_ntsc)

    seq_tc = SubElement(seq, "timecode")
    _add_rate(seq_tc, seq_tb, seq_ntsc)
    _add_text(seq_tc, "string", "01:00:00:00")
    _add_text(seq_tc, "frame", str(seq_tb * 3600))
    _add_text(seq_tc, "displayformat", "DF" if seq_ntsc else "NDF")

    media = SubElement(seq, "media")

    # ── Video Section ──
    video_elem = SubElement(media, "video")
    v_fmt = SubElement(video_elem, "format")
    v_sc = SubElement(v_fmt, "samplecharacteristics")
    _add_rate(v_sc, seq_tb, seq_ntsc)
    _add_text(v_sc, "width", str(timeline.width))
    _add_text(v_sc, "height", str(timeline.height))
    _add_text(v_sc, "anamorphic", "FALSE")
    _add_text(v_sc, "pixelaspectratio", "square")
    _add_text(v_sc, "fielddominance", "none")

    video_tracks = [t for t in timeline.tracks if t.track_type == "video"]
    audio_tracks = [t for t in timeline.tracks if t.track_type == "audio"]

    # Track paired embedded audio clips to build <link> elements and embedded audio tracks
    embedded_audio_tracks: List[
        Tuple[
            List[_QuantizedClip],
            Dict[int, Tuple[int, int, str, TransitionIR]],
            Dict[str, str],  # video_clip_id -> base_audio_clip_id
            int,             # source video track index
            Dict[str, int],  # video_clip_id -> 1-based video clipindex
            int,             # channel count (1 or 2)
        ]
    ] = []

    video_clip_elements_by_id: Dict[str, Element] = {}

    for v_idx, vtrack in enumerate(video_tracks, start=1):
        tr_elem = SubElement(video_elem, "track")
        _add_text(tr_elem, "enabled", "FALSE" if vtrack.mute else "TRUE")
        _add_text(tr_elem, "locked", "FALSE")

        qclips, trans_after = _build_track_items_with_transitions(
            vtrack, timeline, file_ids, clip_id_prefix=f"vclip-{v_idx}", extra_markers=extra_markers
        )

        # Check if this video track has any segments with embedded audio
        has_any_embedded = any(qc.seg.has_embedded_audio for qc in qclips)
        v_to_a_id: Dict[str, str] = {}
        v_clip_indices: Dict[str, int] = {}
        embedded_qclips: List[_QuantizedClip] = []
        embedded_trans: Dict[int, Tuple[int, int, str, TransitionIR]] = {}
        max_channels = 1

        if has_any_embedded:
            for j, qc in enumerate(qclips):
                if qc.seg.has_embedded_audio:
                    max_channels = max(max_channels, min(2, max(1, qc.asset.audio_channels)))
                    ac_id = f"aclip-emb-{v_idx}-{j + 1}"
                    v_to_a_id[qc.clip_id] = ac_id
                    v_clip_indices[qc.clip_id] = j + 1
                    embedded_qclips.append(
                        _QuantizedClip(
                            seg=qc.seg,
                            asset=qc.asset,
                            start_frame=qc.start_frame,
                            end_frame=qc.end_frame,
                            in_frame=qc.in_frame,
                            out_frame=qc.out_frame,
                            file_id=qc.file_id,
                            clip_id=ac_id,
                        )
                    )
                    if j in trans_after and (j + 1 < len(qclips)) and qclips[j + 1].seg.has_embedded_audio:
                        embedded_trans[len(embedded_qclips) - 1] = trans_after[j]
            embedded_audio_tracks.append(
                (embedded_qclips, embedded_trans, v_to_a_id, v_idx, v_clip_indices, max_channels)
            )

        for i, qc in enumerate(qclips):
            has_trans_before = (i - 1) in trans_after
            has_trans_after = i in trans_after

            clip_elem = SubElement(tr_elem, "clipitem", id=qc.clip_id)
            video_clip_elements_by_id[qc.clip_id] = clip_elem
            mc_id = masterclip_ids.get(qc.seg.media_key)
            if mc_id:
                _add_text(clip_elem, "masterclipid", mc_id)
            _add_text(clip_elem, "name", qc.asset.name or os.path.basename(qc.asset.path) or qc.clip_id)
            _add_text(clip_elem, "enabled", "TRUE")
            _add_text(clip_elem, "duration", str(max(1, qc.asset.duration_frames or (qc.out_frame - qc.in_frame))))
            _add_rate(clip_elem, seq_tb, seq_ntsc)
            _add_text(clip_elem, "start", "-1" if has_trans_before else str(qc.start_frame))
            _add_text(clip_elem, "end", "-1" if has_trans_after else str(qc.end_frame))
            _add_text(clip_elem, "in", str(qc.in_frame))
            _add_text(clip_elem, "out", str(qc.out_frame))

            _emit_file_element(clip_elem, qc.asset, qc.file_id, emitted_files, seq_tb, seq_ntsc)
            _emit_video_filters(clip_elem, qc, timeline.fps)

            if has_trans_after:
                t_start, t_end, align, tr_obj = trans_after[i]
                _emit_transition_item(
                    tr_elem,
                    tr_obj,
                    t_start,
                    t_end,
                    align,
                    seq_tb,
                    seq_ntsc,
                    extra_markers,
                    cut_us=qc.seg.target_start_us + qc.seg.target_duration_us,
                )

    if not video_tracks:
        SubElement(video_elem, "track")

    # ── Audio Section ──
    audio_elem = SubElement(media, "audio")
    a_fmt = SubElement(audio_elem, "format")
    a_sc = SubElement(a_fmt, "samplecharacteristics")
    _add_text(a_sc, "depth", "16")
    _add_text(a_sc, "samplerate", "48000")

    current_a_track_idx = 0

    def _emit_audio_channel_tracks(
        qclips: List[_QuantizedClip],
        trans_map: Dict[int, Tuple[int, int, str, TransitionIR]],
        num_channels: int,
        track_enabled: bool,
        v_idx: Optional[int] = None,
        a_to_v_id: Optional[Dict[str, str]] = None,
        v_clip_indices: Optional[Dict[str, int]] = None,
    ) -> None:
        nonlocal current_a_track_idx
        start_track_idx = current_a_track_idx + 1
        channel_clip_elems: Dict[Tuple[int, int], Element] = {}  # (j, ch) -> clipitem

        for ch in range(1, num_channels + 1):
            current_a_track_idx += 1
            a_tr_elem = SubElement(audio_elem, "track")
            _add_text(a_tr_elem, "enabled", "TRUE" if track_enabled else "FALSE")
            _add_text(a_tr_elem, "locked", "FALSE")

            for j, aqc in enumerate(qclips):
                has_trans_before = (j - 1) in trans_map
                has_trans_after = j in trans_map
                ch_clip_id = aqc.clip_id if num_channels == 1 else f"{aqc.clip_id}-ch{ch}"

                aclip_elem = SubElement(a_tr_elem, "clipitem", id=ch_clip_id)
                channel_clip_elems[(j, ch)] = aclip_elem
                mc_id = masterclip_ids.get(aqc.seg.media_key)
                if mc_id:
                    _add_text(aclip_elem, "masterclipid", mc_id)
                _add_text(aclip_elem, "name", aqc.asset.name or os.path.basename(aqc.asset.path) or ch_clip_id)
                _add_text(aclip_elem, "enabled", "FALSE" if aqc.seg.mute else "TRUE")
                _add_text(aclip_elem, "duration", str(max(1, aqc.asset.duration_frames or (aqc.out_frame - aqc.in_frame))))
                _add_rate(aclip_elem, seq_tb, seq_ntsc)
                _add_text(aclip_elem, "start", "-1" if has_trans_before else str(aqc.start_frame))
                _add_text(aclip_elem, "end", "-1" if has_trans_after else str(aqc.end_frame))
                _add_text(aclip_elem, "in", str(aqc.in_frame))
                _add_text(aclip_elem, "out", str(aqc.out_frame))
                _emit_file_element(aclip_elem, aqc.asset, aqc.file_id, emitted_files, seq_tb, seq_ntsc)

                st = SubElement(aclip_elem, "sourcetrack")
                _add_text(st, "mediatype", "audio")
                _add_text(st, "trackindex", str(min(ch, max(1, aqc.asset.audio_channels))))

                _emit_audio_levels_filter(aclip_elem, aqc, timeline.fps)

                if has_trans_after:
                    t_start, t_end, align, _ = trans_map[j]
                    _emit_audio_transition_item(a_tr_elem, t_start, t_end, align, seq_tb, seq_ntsc)

        # Build symmetric <link> elements across video (if embedded) and audio channel(s)
        for j, aqc in enumerate(qclips):
            v_cid = a_to_v_id.get(aqc.clip_id) if a_to_v_id else None
            if v_cid is None and num_channels == 1:
                continue

            group_links: List[Tuple[str, str, int, int]] = []
            if v_cid is not None and v_idx is not None and v_clip_indices is not None:
                group_links.append((v_cid, "video", v_idx, v_clip_indices[v_cid]))
            for ch in range(1, num_channels + 1):
                ch_clip_id = aqc.clip_id if num_channels == 1 else f"{aqc.clip_id}-ch{ch}"
                group_links.append((ch_clip_id, "audio", start_track_idx + ch - 1, j + 1))

            if v_cid is not None and v_cid in video_clip_elements_by_id:
                v_elem = video_clip_elements_by_id[v_cid]
                for ref_id, mtype, tidx, cidx in group_links:
                    lnk = SubElement(v_elem, "link")
                    _add_text(lnk, "linkclipref", ref_id)
                    _add_text(lnk, "mediatype", mtype)
                    _add_text(lnk, "trackindex", str(tidx))
                    _add_text(lnk, "clipindex", str(cidx))

            for ch in range(1, num_channels + 1):
                a_elem = channel_clip_elems[(j, ch)]
                for ref_id, mtype, tidx, cidx in group_links:
                    lnk = SubElement(a_elem, "link")
                    _add_text(lnk, "linkclipref", ref_id)
                    _add_text(lnk, "mediatype", mtype)
                    _add_text(lnk, "trackindex", str(tidx))
                    _add_text(lnk, "clipindex", str(cidx))

    # 1) Embedded audio tracks paired with video clips
    for emb_qclips, emb_trans, v_to_a_id, v_idx, v_clip_indices, num_ch in embedded_audio_tracks:
        a_to_v_id = {v: k for k, v in v_to_a_id.items()}
        _emit_audio_channel_tracks(
            emb_qclips,
            emb_trans,
            num_ch,
            track_enabled=True,
            v_idx=v_idx,
            a_to_v_id=a_to_v_id,
            v_clip_indices=v_clip_indices,
        )

    # 2) Independent Jianying audio tracks (BGM / SFX / Voiceover / Separated audio)
    for a_idx, atrack in enumerate(audio_tracks, start=1):
        qclips, a_trans_after = _build_track_items_with_transitions(
            atrack, timeline, file_ids, clip_id_prefix=f"aclip-{a_idx}", extra_markers=extra_markers
        )
        max_ch = max((min(2, max(1, qc.asset.audio_channels)) for qc in qclips), default=2)
        _emit_audio_channel_tracks(
            qclips,
            a_trans_after,
            max_ch,
            track_enabled=not atrack.mute,
        )

    if current_a_track_idx == 0:
        SubElement(audio_elem, "track")

    # Sequence-level markers for unmapped transitions / curve speed notes
    for m in extra_markers:
        mk = SubElement(seq, "marker")
        _add_text(mk, "name", m.name)
        _add_text(mk, "comment", m.comment)
        m_in = max(0, us_to_frames(m.time_us, timeline.fps))
        m_out = m_in + us_to_frames(m.duration_us, timeline.fps) if m.duration_us > 0 else -1
        _add_text(mk, "in", str(m_in))
        _add_text(mk, "out", str(m_out))

    raw_xml = tostring(xmeml, encoding="unicode")
    pretty_str = minidom.parseString(raw_xml).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    body_lines = [line for line in pretty_str.splitlines() if not line.lstrip().startswith("<?xml")]
    clean_body = "\n".join(body_lines).lstrip()

    with output_path.open("w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write("<!DOCTYPE xmeml>\n")
        f.write(clean_body)
        f.write("\n")

    return output_path
