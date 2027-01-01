"""FCP7 XML (xmeml v4/v5) video clip importer for DaVinci Resolve graded round-trip relinking."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from ..media_probe import MediaProbeCache, classify_fps, _parse_rate_str
from ..parser import _RelinkIndex


@dataclass
class XmlFileRef:
    """Resolved media file referenced by one or more <clipitem> entries."""

    file_id: str
    name: str
    raw_path: str
    path: str
    fps: float = 0.0
    ntsc: bool = False
    duration_frames: int = 0
    duration_us: int = 0
    width: int = 0
    height: int = 0
    timecode_frame: int = 0
    has_audio: bool = False
    audio_channels: int = 0
    audio_sample_rate: int = 48000
    exists: bool = False
    probed: bool = False


@dataclass
class XmlVideoClip:
    """Normalized video clip item extracted from an FCP7 XML sequence."""

    clip_id: str
    track_index: int  # 0-based (V1 -> 0, V2 -> 1, ...)
    name: str
    file_id: str
    media_path: str
    media_name: str
    media_exists: bool
    media_probed: bool
    media_width: int
    media_height: int
    media_fps: float
    media_duration_frames: int
    media_duration_us: int
    media_has_audio: bool
    timeline_start_frame: int
    timeline_end_frame: int
    source_in_frame: int
    source_out_frame: int
    timeline_start_us: int
    timeline_end_us: int
    source_in_us: int
    source_out_us: int
    has_transition_before: bool = False
    has_transition_after: bool = False
    speed_ratio: float = 1.0
    reverse: bool = False
    media_timecode_frame: int = 0


@dataclass
class XmlTimeline:
    """Parsed FCP7 XML video timeline ready for draft relinking."""

    name: str
    fps: float
    timebase: int
    ntsc: bool
    width: int
    height: int
    duration_frames: int
    clips: List[XmlVideoClip] = field(default_factory=list)
    files: Dict[str, XmlFileRef] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


_WIN_DRIVE_URI_RE = re.compile(r"^/([A-Za-z]:/.*)$")


def fcp7_url_to_path(url: str) -> str:
    """Decode an FCP7 file://localhost/... or file:///... URL into a local filesystem path."""
    if not url:
        return ""
    raw = url.strip()
    if raw.lower().startswith("file://"):
        parsed = urlparse(raw)
        path_part = unquote(parsed.path or "")
        # Handle Windows drive URIs like file:///C:/Media/clip.mov
        m_win = _WIN_DRIVE_URI_RE.match(path_part)
        if m_win:
            return m_win.group(1)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return f"//{parsed.netloc}{path_part}"
        return path_part
    return raw


def _parse_rate_elem(parent: Optional[ET.Element], default_tb: int = 24, default_ntsc: bool = False) -> Tuple[int, bool, float]:
    if parent is None:
        tb, ntsc = default_tb, default_ntsc
    else:
        rate = parent.find("rate")
        if rate is None:
            tb, ntsc = default_tb, default_ntsc
        else:
            tb_text = (rate.findtext("timebase") or "").strip()
            ntsc_text = (rate.findtext("ntsc") or "").strip().upper()
            tb = int(tb_text) if tb_text.isdigit() and int(tb_text) > 0 else default_tb
            ntsc = (ntsc_text == "TRUE")
    fps = (tb * 1000.0 / 1001.0) if (ntsc and tb in (24, 30, 48, 60)) else float(tb)
    return tb, ntsc, fps


def _frames_to_us(frames: int, fps: float) -> int:
    if fps <= 0:
        return 0
    return int(round(frames * 1_000_000.0 / fps))


def _parse_tc_to_frames(tc_str: str, fps: float) -> int:
    if not tc_str or fps <= 0:
        return 0
    parts = tc_str.strip().replace(";", ":").split(":")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return 0
    h, m, s, f = (int(p) for p in parts)
    tb = max(1, int(round(fps)))
    return ((h * 3600 + m * 60 + s) * tb) + f


def _probe_file_ref(
    fref: XmlFileRef,
    probe_cache: MediaProbeCache,
    default_fps: float,
    relink_index: Optional[_RelinkIndex],
) -> None:
    if fref.path and not os.path.isfile(fref.path) and relink_index is not None:
        matched = relink_index.match(fref.path, fref.name)
        if matched:
            fref.path = matched

    fref.exists = bool(fref.path and os.path.isfile(fref.path))
    if fref.exists:
        info = probe_cache.probe_file(fref.path)
        if info is not None:
            fref.probed = True
            streams = info.get("streams") or []
            fmt = info.get("format") or {}
            v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
            a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
            fref.has_audio = a_stream is not None
            if a_stream is not None:
                ch = a_stream.get("channels")
                if ch and int(ch) > 0:
                    fref.audio_channels = int(ch)
                sr = a_stream.get("sample_rate")
                if sr and str(sr).isdigit():
                    fref.audio_sample_rate = int(sr)
            if v_stream is not None:
                w = int(v_stream.get("width") or 0)
                h = int(v_stream.get("height") or 0)
                if w > 0:
                    fref.width = w
                if h > 0:
                    fref.height = h
                p_fps = _parse_rate_str(v_stream.get("r_frame_rate")) or _parse_rate_str(
                    v_stream.get("avg_frame_rate")
                )
                if p_fps > 0:
                    fref.fps = p_fps
                    _, fref.ntsc = classify_fps(p_fps)
                nb_frames = v_stream.get("nb_frames")
                if nb_frames and str(nb_frames).isdigit():
                    fref.duration_frames = int(nb_frames)
                v_tc = (v_stream.get("tags") or {}).get("timecode") or (fmt.get("tags") or {}).get("timecode") or ""
                if v_tc:
                    parsed_tc = _parse_tc_to_frames(str(v_tc), fref.fps or default_fps)
                    if parsed_tc > 0:
                        fref.timecode_frame = parsed_tc
            dur_str = (v_stream or fmt).get("duration") or fmt.get("duration")
            if dur_str is not None:
                try:
                    dur_sec = float(dur_str)
                    if dur_sec > 0:
                        fref.duration_us = int(round(dur_sec * 1_000_000))
                except ValueError:
                    pass

    if fref.fps <= 0:
        fref.fps = default_fps
        _, fref.ntsc = classify_fps(default_fps)
    if fref.duration_us <= 0 and fref.duration_frames > 0 and fref.fps > 0:
        fref.duration_us = _frames_to_us(fref.duration_frames, fref.fps)
    if fref.duration_frames <= 0 and fref.duration_us > 0 and fref.fps > 0:
        fref.duration_frames = max(1, int(round(fref.duration_us * fref.fps / 1_000_000.0)))


def _extract_speed_from_clip(
    clip_elem: ET.Element,
) -> Tuple[float, bool, bool, Optional[List[Tuple[float, float]]]]:
    speed_ratio = 1.0
    reverse = False
    is_var = False
    graph_pts: List[Tuple[float, float]] = []
    for eff in clip_elem.findall("filter/effect"):
        eid = (eff.findtext("effectid") or "").strip().lower()
        if eid != "timeremap":
            continue
        for param in eff.findall("parameter"):
            pid = (param.findtext("parameterid") or "").strip().lower()
            val_text = (param.findtext("value") or "").strip()
            if pid == "speed" and val_text:
                try:
                    speed_ratio = max(0.01, abs(float(val_text)) / 100.0)
                except ValueError:
                    pass
            elif pid == "reverse" and val_text:
                reverse = val_text.upper() in ("TRUE", "1", "YES")
            elif pid == "variablespeed" and val_text:
                is_var = val_text.upper() in ("1", "TRUE", "YES")
            elif pid == "graphdict":
                for kf in param.findall("keyframe"):
                    w_txt = (kf.findtext("when") or "").strip()
                    v_txt = (kf.findtext("value") or "").strip()
                    if w_txt and v_txt:
                        try:
                            graph_pts.append((float(w_txt), float(v_txt)))
                        except ValueError:
                            pass
    if len(graph_pts) >= 2:
        graph_pts.sort(key=lambda kv: kv[0])
        return speed_ratio, reverse, is_var, graph_pts
    return speed_ratio, reverse, is_var, None


def _eval_graphdict(pts: List[Tuple[float, float]], when_f: float) -> float:
    if when_f <= pts[0][0]:
        return pts[0][1]
    if when_f >= pts[-1][0]:
        return pts[-1][1]
    for i in range(len(pts) - 1):
        w0, v0 = pts[i]
        w1, v1 = pts[i + 1]
        if w0 <= when_f <= w1:
            if abs(w1 - w0) < 1e-9:
                return v1
            return v0 + (v1 - v0) * ((when_f - w0) / (w1 - w0))
    return pts[-1][1]


def _find_sequence(root: ET.Element) -> Optional[ET.Element]:
    seq = root.find("sequence")
    if seq is not None:
        return seq
    seq = root.find("project/children/sequence")
    if seq is not None:
        return seq
    return root.find(".//sequence")


def import_fcp7_xml(
    xml_path: Path,
    *,
    probe_media: bool = True,
    relink_dirs: Sequence[str] = (),
) -> XmlTimeline:
    """Parse an FCP7 XML (xmeml v4/v5) file into video clip items ready for round-trip relinking."""
    xml_path = Path(xml_path)
    if not xml_path.is_file():
        raise FileNotFoundError(f"XML file not found: {xml_path}")

    tree = ET.parse(xml_path)
    root = tree.getroot()
    seq = _find_sequence(root)
    if seq is None:
        raise ValueError(f"No <sequence> element found in XML: {xml_path}")

    seq_name = (seq.findtext("name") or xml_path.stem).strip()
    seq_tb, seq_ntsc, seq_fps = _parse_rate_elem(seq, default_tb=24, default_ntsc=False)
    dur_text = (seq.findtext("duration") or "0").strip()
    seq_dur_frames = int(dur_text) if dur_text.lstrip("-").isdigit() else 0

    v_sc = seq.find("media/video/format/samplecharacteristics")
    seq_width = int(v_sc.findtext("width") or 1920) if v_sc is not None and (v_sc.findtext("width") or "").isdigit() else 1920
    seq_height = int(v_sc.findtext("height") or 1080) if v_sc is not None and (v_sc.findtext("height") or "").isdigit() else 1080

    warnings: List[str] = []
    files: Dict[str, XmlFileRef] = {}
    probe_cache = MediaProbeCache(enable_probe=probe_media)
    relink_index = _RelinkIndex(relink_dirs) if relink_dirs else None

    clips: List[XmlVideoClip] = []
    video_tracks = seq.findall("media/video/track")

    for t_idx, tr_elem in enumerate(video_tracks):
        if (tr_elem.findtext("enabled") or "TRUE").strip().upper() == "FALSE":
            continue
        track_clips: List[XmlVideoClip] = []
        pending_trans_cut: Optional[int] = None
        pending_trans_start: Optional[int] = None

        children = list(tr_elem)
        for child in children:
            if child.tag == "transitionitem":
                t_start_txt = (child.findtext("start") or "0").strip()
                t_end_txt = (child.findtext("end") or "0").strip()
                t_start = int(t_start_txt) if t_start_txt.lstrip("-").isdigit() else 0
                t_end = int(t_end_txt) if t_end_txt.lstrip("-").isdigit() else t_start
                align = (child.findtext("alignment") or "center").strip().lower()
                if align in ("start", "start-black"):
                    cut_frame = t_start
                elif align in ("end", "end-black"):
                    cut_frame = t_end
                else:
                    cut_frame = int(round((t_start + t_end) / 2.0))

                if track_clips and track_clips[-1].timeline_end_frame < 0:
                    track_clips[-1].timeline_end_frame = cut_frame
                    track_clips[-1].has_transition_after = True
                pending_trans_cut = cut_frame
                pending_trans_start = t_start
                continue

            if child.tag != "clipitem":
                continue

            if (child.findtext("enabled") or "TRUE").strip().upper() == "FALSE":
                pending_trans_cut = None
                pending_trans_start = None
                continue

            clip_id = child.attrib.get("id") or f"vclip-{t_idx + 1}-{len(track_clips) + 1}"
            clip_name = (child.findtext("name") or "").strip()
            _, _, clip_fps = _parse_rate_elem(child, default_tb=seq_tb, default_ntsc=seq_ntsc)

            start_txt = (child.findtext("start") or "0").strip()
            end_txt = (child.findtext("end") or "0").strip()
            in_txt = (child.findtext("in") or "0").strip()
            out_txt = (child.findtext("out") or "0").strip()
            start_f = int(start_txt) if start_txt.lstrip("-").isdigit() else 0
            end_f = int(end_txt) if end_txt.lstrip("-").isdigit() else 0
            in_f = int(in_txt) if in_txt.lstrip("-").isdigit() else 0
            out_f = int(out_txt) if out_txt.lstrip("-").isdigit() else 0

            has_trans_before = False
            if start_f < 0 and pending_trans_cut is not None:
                start_f = pending_trans_cut
                has_trans_before = True
                if pending_trans_start is not None and pending_trans_cut > pending_trans_start:
                    trans_half_l = pending_trans_cut - pending_trans_start
                    in_f += trans_half_l
                    out_f += trans_half_l
            pending_trans_cut = None
            pending_trans_start = None

            file_elem = child.find("file")
            fref: Optional[XmlFileRef] = None
            file_id = ""
            if file_elem is not None:
                file_id = file_elem.attrib.get("id") or ""
                pathurl = (file_elem.findtext("pathurl") or "").strip()
                fname = (file_elem.findtext("name") or "").strip()
                if file_id and file_id in files:
                    fref = files[file_id]
                elif pathurl or fname:
                    decoded_path = fcp7_url_to_path(pathurl)
                    f_tb, f_ntsc, f_fps = _parse_rate_elem(file_elem, default_tb=seq_tb, default_ntsc=seq_ntsc)
                    f_dur_txt = (file_elem.findtext("duration") or "0").strip()
                    f_dur_f = int(f_dur_txt) if f_dur_txt.lstrip("-").isdigit() else 0
                    f_vsc = file_elem.find("media/video/samplecharacteristics")
                    fw = int(f_vsc.findtext("width") or 0) if f_vsc is not None and (f_vsc.findtext("width") or "").isdigit() else 0
                    fh = int(f_vsc.findtext("height") or 0) if f_vsc is not None and (f_vsc.findtext("height") or "").isdigit() else 0
                    tc_frame_txt = (file_elem.findtext("timecode/frame") or "0").strip()
                    tc_frame = int(tc_frame_txt) if tc_frame_txt.isdigit() else 0
                    has_audio_tag = file_elem.find("media/audio") is not None
                    fref = XmlFileRef(
                        file_id=file_id or f"file-{len(files) + 1}",
                        name=fname or os.path.basename(decoded_path) or clip_name,
                        raw_path=decoded_path,
                        path=decoded_path,
                        fps=f_fps,
                        ntsc=f_ntsc,
                        duration_frames=f_dur_f,
                        duration_us=_frames_to_us(f_dur_f, f_fps) if f_dur_f > 0 else 0,
                        width=fw,
                        height=fh,
                        timecode_frame=tc_frame,
                        has_audio=has_audio_tag,
                    )
                    _probe_file_ref(fref, probe_cache, seq_fps, relink_index)
                    files[fref.file_id] = fref
                    if fref.path and not fref.exists:
                        warnings.append(f"Graded media file not found on disk: {fref.path}")

            if fref is None:
                warnings.append(f"Skipped clipitem '{clip_id}' ({clip_name}): missing <file> reference.")
                continue

            # Defensive fix if a tool wrote absolute TC frames into <in>/<out>
            if fref.duration_frames > 0 and fref.timecode_frame > 0 and out_f > fref.duration_frames and in_f >= fref.timecode_frame:
                in_f -= fref.timecode_frame
                out_f -= fref.timecode_frame
                warnings.append(
                    f"Clip '{clip_name}' had absolute timecode in <in>/<out>; normalized by subtracting {fref.timecode_frame} frames."
                )

            speed_ratio, reverse, is_var_speed, graph_pts = _extract_speed_from_clip(child)
            # Convert FCP7 XML <in>/<out> back to true source frames for variable or constant retime
            src_in_f = max(0, in_f)
            src_out_f = max(0, out_f)
            if is_var_speed and graph_pts is not None and out_f > in_f:
                g_in = _eval_graphdict(graph_pts, float(in_f))
                g_out = _eval_graphdict(graph_pts, float(out_f))
                src_in_f = max(0, int(round(min(g_in, g_out))))
                src_out_f = max(src_in_f + 1, int(round(max(g_in, g_out))))
                speed_ratio = max(0.01, (src_out_f - src_in_f) / float(out_f - in_f))
            elif (
                not is_var_speed
                and abs(speed_ratio - 1.0) > 1e-2
                and graph_pts is not None
                and len(graph_pts) == 4
                and abs(graph_pts[1][0] - in_f) <= 1.5
                and abs(graph_pts[2][0] - out_f) <= 1.5
            ):
                # Resolve emits exact unquantized handle/out source frames at graphdict[1] and graphdict[2]
                g_in = graph_pts[1][1]
                g_out = graph_pts[2][1]
                src_in_f = max(0, int(round(min(g_in, g_out))))
                src_out_f = max(src_in_f + 1, int(round(max(g_in, g_out))))
            elif abs(speed_ratio - 1.0) > 1e-2 and end_f > start_f and abs((out_f - in_f) - (end_f - start_f)) <= 2:
                src_in_f = max(0, int(round(in_f * speed_ratio)))
                src_out_f = max(src_in_f + 1, int(round(out_f * speed_ratio)))

            clip_obj = XmlVideoClip(
                clip_id=clip_id,
                track_index=t_idx,
                name=clip_name or fref.name,
                file_id=fref.file_id,
                media_path=fref.path,
                media_name=os.path.basename(fref.path) if fref.path else fref.name,
                media_exists=fref.exists,
                media_probed=fref.probed,
                media_width=fref.width or seq_width,
                media_height=fref.height or seq_height,
                media_fps=fref.fps or clip_fps or seq_fps,
                media_duration_frames=fref.duration_frames,
                media_duration_us=fref.duration_us,
                media_has_audio=fref.has_audio,
                timeline_start_frame=max(0, start_f),
                timeline_end_frame=end_f,
                source_in_frame=src_in_f,
                source_out_frame=src_out_f,
                timeline_start_us=_frames_to_us(max(0, start_f), seq_fps),
                timeline_end_us=_frames_to_us(max(0, end_f), seq_fps) if end_f >= 0 else -1,
                source_in_us=_frames_to_us(src_in_f, clip_fps),
                source_out_us=_frames_to_us(src_out_f, clip_fps),
                has_transition_before=has_trans_before,
                speed_ratio=speed_ratio,
                reverse=reverse,
                media_timecode_frame=fref.timecode_frame,
            )
            track_clips.append(clip_obj)

        # Resolve any trailing unresolved -1 boundaries cleanly
        for tc in track_clips:
            if tc.timeline_end_frame < 0:
                span = max(1, tc.source_out_frame - tc.source_in_frame)
                tc.timeline_end_frame = tc.timeline_start_frame + span
            tc.timeline_end_us = _frames_to_us(tc.timeline_end_frame, seq_fps)
        clips.extend(track_clips)

    if seq_dur_frames <= 0 and clips:
        seq_dur_frames = max(c.timeline_end_frame for c in clips)

    return XmlTimeline(
        name=seq_name,
        fps=seq_fps,
        timebase=seq_tb,
        ntsc=seq_ntsc,
        width=seq_width,
        height=seq_height,
        duration_frames=seq_dur_frames,
        clips=clips,
        files=files,
        warnings=warnings,
    )
