"""Parser converting Jianying / CapCut draft JSON into TimelineIR."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .media_probe import MediaProbeCache, classify_fps, enrich_media_asset
from .models import (
    AudioFadeIR,
    ClipKeyframes,
    ClipTransform,
    KeyframePoint,
    MarkerIR,
    MediaAsset,
    SegmentIR,
    SpeedInfo,
    SubtitleSegmentIR,
    SubtitleStyle,
    SubtitleTrackIR,
    TimelineIR,
    TrackIR,
    TransitionIR,
)
from .transform import describe_transform_notes


def detect_time_unit(raw: Dict[str, Any]) -> str:
    """Detect whether timestamps in the draft are microseconds ('us') or nanoseconds ('ns')."""
    threshold = 10_000_000_000  # >= 10,000s in us (~2.77h) or 10s in ns
    if int(raw.get("duration") or 0) >= threshold:
        return "ns"
    materials = raw.get("materials") or {}
    for bucket in ("videos", "audios"):
        for item in materials.get(bucket) or []:
            if int(item.get("duration") or 0) >= threshold:
                return "ns"
    for track in raw.get("tracks", []):
        for seg in track.get("segments", []):
            td = int((seg.get("target_timerange") or {}).get("duration") or 0)
            if td >= threshold:
                return "ns"
            if td > 0:
                return "us"
    return "us"


def to_us(value: Any, unit: str) -> int:
    """Convert raw numeric timestamp to integer microseconds."""
    if value is None:
        return 0
    iv = int(value)
    return iv // 1000 if unit == "ns" else iv


def _parse_keyframes(raw_kfs: List[Dict[str, Any]], unit: str) -> ClipKeyframes:
    kfs = ClipKeyframes()
    prop_map = {
        "KFTypePositionX": kfs.pos_x,
        "KFTypePositionY": kfs.pos_y,
        "KFTypeScaleX": kfs.scale_x,
        "KFTypeScaleY": kfs.scale_y,
        "KFTypeRotation": kfs.rotation,
        "KFTypeAlpha": kfs.alpha,
        "KFTypeVolume": kfs.volume,
    }
    for kf_list in raw_kfs or []:
        prop = kf_list.get("keyframe_property") or kf_list.get("property_type") or ""
        points_raw = kf_list.get("keyframe_list") or kf_list.get("keyframes") or []
        parsed = []
        for pt in points_raw:
            vals = pt.get("values") or []
            if not vals:
                continue
            parsed.append(
                KeyframePoint(
                    time_offset_us=to_us(pt.get("time_offset", 0), unit),
                    value=float(vals[0]),
                )
            )
        parsed.sort(key=lambda p: p.time_offset_us)
        if prop == "UNIFORM_SCALE":
            kfs.scale_x.extend(parsed)
            kfs.scale_y.extend(parsed)
        elif prop in prop_map:
            prop_map[prop].extend(parsed)
    return kfs


def _parse_clip_transform(seg_data: Dict[str, Any]) -> ClipTransform:
    clip = seg_data.get("clip") or {}
    scale = clip.get("scale") or {}
    trans = clip.get("transform") or {}
    flip = clip.get("flip") or {}
    return ClipTransform(
        scale_x=float(scale.get("x", 1.0)),
        scale_y=float(scale.get("y", 1.0)),
        pos_x=float(trans.get("x", 0.0)),
        pos_y=float(trans.get("y", 0.0)),
        rotation=float(clip.get("rotation", 0.0)),
        alpha=float(clip.get("alpha", 1.0)),
        flip_h=bool(flip.get("horizontal", False)),
        flip_v=bool(flip.get("vertical", False)),
    )


def _normalize_hex_color(value: Any, default: str = "#ffffff") -> str:
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            r, g, b = (max(0, min(255, int(round(float(c) * 255)))) for c in value[:3])
            return f"#{r:02x}{g:02x}{b:02x}"
        except (TypeError, ValueError):
            return default
    if isinstance(value, str):
        s = value.strip()
        if s.startswith("#") and len(s) in (7, 9):
            return "#" + s[-6:].lower()
    return default


def _strip_xml_text_tags(raw_text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", "", raw_text)
    return cleaned.strip()


def _extract_text_and_style(mat: Dict[str, Any]) -> Tuple[str, SubtitleStyle]:
    """Extract plain subtitle text and styling from a Jianying materials.texts entry."""
    raw_content = mat.get("content")
    parsed_content: Dict[str, Any] = {}
    text = ""

    if isinstance(raw_content, dict):
        parsed_content = raw_content
        text = str(raw_content.get("text") or "").strip()
    elif isinstance(raw_content, str):
        s = raw_content.strip()
        if s.startswith("{"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    parsed_content = obj
                    text = str(obj.get("text") or "").strip()
            except json.JSONDecodeError:
                text = _strip_xml_text_tags(s)
        else:
            text = _strip_xml_text_tags(s)

    if not text:
        fallback = mat.get("base_content") or mat.get("text") or ""
        text = _strip_xml_text_tags(str(fallback))

    styles = parsed_content.get("styles") or []
    first_style = styles[0] if isinstance(styles, list) and styles and isinstance(styles[0], dict) else {}

    fill_color = (
        (((first_style.get("fill") or {}).get("content") or {}).get("solid") or {}).get("color")
        or mat.get("text_color")
    )
    font_obj = first_style.get("font") or {}
    font_name = str(mat.get("font_title") or mat.get("font_name") or font_obj.get("title") or "").strip()
    font_path = str(mat.get("font_path") or font_obj.get("path") or "").strip()
    if not font_name and font_path:
        font_name = Path(font_path).stem

    font_size = float(mat.get("font_size") or first_style.get("size") or 0.0)
    border_color = _normalize_hex_color(mat.get("border_color"), default="#000000")
    border_width = float(mat.get("border_width") or 0.0)
    strokes = first_style.get("strokes") or []
    if isinstance(strokes, list) and strokes and isinstance(strokes[0], dict):
        st0 = strokes[0]
        if border_width <= 0 and st0.get("width") is not None:
            border_width = float(st0.get("width") or 0.0)
        st_color = (((st0.get("content") or {}).get("solid") or {}).get("color"))
        if st_color is not None:
            border_color = _normalize_hex_color(st_color, default=border_color)

    style = SubtitleStyle(
        font_name=font_name,
        font_path=font_path,
        font_size=font_size,
        text_color=_normalize_hex_color(fill_color, default="#ffffff"),
        border_color=border_color,
        border_width=border_width,
        bold=bool(mat.get("is_bold", False) or first_style.get("bold", False)),
        italic=bool(mat.get("is_italic", False) or first_style.get("italic", False)),
        underline=bool(mat.get("is_underline", False) or first_style.get("underline", False)),
        alignment=int(mat.get("alignment", 1)),
        is_subtitle=(str(mat.get("type") or "subtitle").lower() == "subtitle"),
    )
    return text, style


def _extract_speed_info(
    seg_data: Dict[str, Any],
    extra_refs: List[str],
    speeds_by_id: Dict[str, Dict[str, Any]],
    source_dur_us: int,
    target_dur_us: int,
    fps: float,
) -> SpeedInfo:
    reverse = bool(seg_data.get("reverse", False))
    explicit_speed: Optional[float] = None
    is_curve = False
    curve_points: List[Tuple[float, float]] = []

    if "speed" in seg_data and seg_data["speed"] is not None:
        explicit_speed = float(seg_data["speed"])

    for ref_id in extra_refs:
        sp = speeds_by_id.get(ref_id)
        if not sp:
            continue
        curve = sp.get("curve_speed")
        if isinstance(curve, dict) and curve.get("speed_points"):
            is_curve = True
            for pt in curve["speed_points"]:
                curve_points.append((float(pt.get("x", 0.0)), float(pt.get("y", 1.0))))
        if sp.get("speed") is not None:
            explicit_speed = float(sp["speed"])

    if explicit_speed is None and source_dur_us > 0 and target_dur_us > 0:
        # Ignore 1-frame / microsecond rounding jitter (e.g. 666666 vs 666667 us).
        src_frames = round(source_dur_us * fps / 1_000_000)
        tgt_frames = round(target_dur_us * fps / 1_000_000)
        if abs(source_dur_us - target_dur_us) > 1000 and src_frames != tgt_frames:
            explicit_speed = source_dur_us / target_dur_us
        else:
            explicit_speed = 1.0

    speed_val = explicit_speed if explicit_speed is not None else 1.0
    if speed_val <= 0:
        speed_val = 1.0

    return SpeedInfo(
        speed=speed_val,
        reverse=reverse,
        is_curve=is_curve,
        curve_points=curve_points,
    )


_PLACEHOLDER_RE = re.compile(r"^##_[^#/\\]+_##[/\\]+(.+)$")
_CROSS_USER_JIANYING_RE = re.compile(
    r"^/Users/[^/]+/((?:Library/Containers/com\.lemon\.lvpro|Movies/JianyingPro|Movies/CapCut)/.+)$"
)


class _RelinkIndex:
    """Case-insensitive recursive filename/stem index for offline media relinking."""

    def __init__(self, dirs: Sequence[str]) -> None:
        self.by_name: Dict[str, str] = {}
        self.by_stem: Dict[str, str] = {}
        for d in dirs:
            if not d or not os.path.isdir(d):
                continue
            for root, dirnames, filenames in os.walk(d):
                dirnames[:] = [dn for dn in dirnames if not dn.startswith(".")]
                for fn in filenames:
                    if fn.startswith("."):
                        continue
                    full = os.path.join(root, fn)
                    low_name = fn.lower()
                    self.by_name.setdefault(low_name, full)
                    stem = os.path.splitext(low_name)[0]
                    if stem:
                        self.by_stem.setdefault(stem, full)

    def match(self, path: str, display_name: str) -> Optional[str]:
        candidates: List[str] = []
        if path:
            candidates.append(os.path.basename(path.replace("\\", "/")))
        if display_name:
            candidates.append(os.path.basename(display_name.replace("\\", "/")))

        for c in candidates:
            if c and c.lower() in self.by_name:
                return self.by_name[c.lower()]
        for c in candidates:
            stem = os.path.splitext(c)[0].lower()
            if stem and stem in self.by_stem:
                return self.by_stem[stem]
        return None


def _resolve_draft_media_path(
    raw_path: str,
    draft_dir: str,
    display_name: str,
    relink_index: Optional[_RelinkIndex],
    relink_existing: bool,
) -> str:
    """Resolve Jianying draft placeholders, cross-user caches, and optional relink dirs."""
    resolved = raw_path
    if resolved:
        m_ph = _PLACEHOLDER_RE.match(resolved.strip())
        if m_ph:
            rel_part = m_ph.group(1).replace("\\", os.sep).lstrip(os.sep)
            candidate_roots: List[Path] = []
            if draft_dir:
                dd = Path(draft_dir)
                candidate_roots.append(dd)
                if dd.parent.name == "Timelines":
                    candidate_roots.append(dd.parent.parent)
                elif dd.parent != dd:
                    candidate_roots.append(dd.parent)
            for root in candidate_roots:
                cand = root / rel_part
                if cand.is_file():
                    resolved = str(cand.resolve())
                    break
            else:
                if candidate_roots:
                    resolved = str(candidate_roots[0] / rel_part)

        if not os.path.isfile(resolved):
            m_user = _CROSS_USER_JIANYING_RE.match(resolved)
            if m_user:
                home_cand = Path.home() / m_user.group(1)
                if home_cand.is_file():
                    resolved = str(home_cand)
            if not os.path.isfile(resolved) and ("/Cache/music/" in resolved or "\\Cache\\music\\" in resolved):
                base = os.path.basename(resolved.replace("\\", "/"))
                for cache_dir in (
                    Path.home() / "Library/Containers/com.lemon.lvpro/Data/Movies/JianyingPro/User Data/Cache/music",
                    Path.home() / "Movies/JianyingPro/User Data/Cache/music",
                    Path.home() / "Movies/CapCut/User Data/Cache/music",
                ):
                    cand = cache_dir / base
                    if cand.is_file():
                        resolved = str(cand)
                        break

    if relink_index is not None and (relink_existing or not resolved or not os.path.isfile(resolved)):
        matched = relink_index.match(resolved or raw_path, display_name)
        if matched:
            return matched

    return resolved


def _build_media_assets(
    raw: Dict[str, Any],
    unit: str,
    draft_fps: float,
    probe_cache: MediaProbeCache,
    warnings: List[str],
    *,
    draft_dir: str = "",
    relink_dirs: Sequence[str] = (),
    relink_existing: bool = False,
) -> Tuple[Dict[str, MediaAsset], Dict[str, str]]:
    """Parse materials.* into deduplicated MediaAsset objects and material_id -> media_key map."""
    materials = raw.get("materials") or {}
    assets: Dict[str, MediaAsset] = {}
    mat_to_key: Dict[str, str] = {}
    relink_index = _RelinkIndex(relink_dirs) if relink_dirs else None

    def register_item(item: Dict[str, Any], default_kind: str) -> None:
        mat_id = str(item.get("id") or "")
        if not mat_id:
            return
        raw_type = str(item.get("type") or default_kind)
        kind = "photo" if raw_type in ("photo", "image") else ("audio" if default_kind == "audio" or raw_type == "audio" else "video")
        raw_path = str(item.get("path") or "").strip()
        name = str(item.get("material_name") or item.get("name") or (os.path.basename(raw_path) if raw_path else mat_id))
        path = _resolve_draft_media_path(raw_path, draft_dir, name, relink_index, relink_existing)

        media_key = os.path.normpath(path) if path else f"material:{mat_id}"
        mat_to_key[mat_id] = media_key

        if media_key not in assets:
            dur_us = to_us(item.get("duration", 0), unit)
            asset = MediaAsset(
                media_key=media_key,
                path=path,
                name=name,
                media_type=kind,
                duration_us=dur_us,
                width=int(item.get("width") or 0),
                height=int(item.get("height") or 0),
                has_video=(kind != "audio"),
                has_audio=(kind == "audio") or bool(item.get("has_audio", False)),
            )
            enrich_media_asset(asset, probe_cache, timeline_fps=draft_fps)
            assets[media_key] = asset
            if path and not asset.exists:
                warnings.append(f"Media file not found on disk (will link as offline): {path}")

    for v in materials.get("videos") or []:
        register_item(v, "video")
    for a in materials.get("audios") or []:
        register_item(a, "audio")
    for p in materials.get("photos") or []:
        register_item(p, "photo")
    for im in materials.get("images") or []:
        register_item(im, "photo")

    return assets, mat_to_key


def parse_draft_to_timeline(
    raw: Dict[str, Any],
    *,
    probe_media: bool = True,
    draft_name_override: Optional[str] = None,
    draft_dir: str = "",
    relink_dirs: Sequence[str] = (),
    relink_existing: bool = False,
) -> TimelineIR:
    """Convert raw Jianying/CapCut JSON dict into normalized TimelineIR."""
    unit = detect_time_unit(raw)
    canvas = raw.get("canvas_config") or {}
    fps = float(raw.get("fps") or canvas.get("fps") or 30.0)
    if fps <= 0:
        fps = 30.0
    _, ntsc = classify_fps(fps)
    width = int(canvas.get("width") or 1920)
    height = int(canvas.get("height") or 1080)

    timeline_id = str(raw.get("id") or "timeline-1")
    name = str(
        draft_name_override
        or raw.get("name")
        or (Path(draft_dir).name if draft_dir else "")
        or timeline_id
    )
    app_version = str((raw.get("platform") or {}).get("app_version") or "")

    warnings: List[str] = []
    markers: List[MarkerIR] = []
    probe_cache = MediaProbeCache(enable_probe=probe_media)
    media_assets, mat_to_key = _build_media_assets(
        raw,
        unit,
        fps,
        probe_cache,
        warnings,
        draft_dir=draft_dir,
        relink_dirs=relink_dirs,
        relink_existing=relink_existing,
    )

    materials = raw.get("materials") or {}
    speeds_by_id = {str(s["id"]): s for s in (materials.get("speeds") or []) if "id" in s}
    transitions_by_id = {str(t["id"]): t for t in (materials.get("transitions") or []) if "id" in t}
    audio_fades_by_id = {str(f["id"]): f for f in (materials.get("audio_fades") or []) if "id" in f}
    texts_by_id = {str(tx["id"]): tx for tx in (materials.get("texts") or []) if "id" in tx}

    raw_tracks = raw.get("tracks") or []
    tracks_out: List[TrackIR] = []
    subtitle_tracks_out: List[SubtitleTrackIR] = []
    skipped_track_types: Dict[str, int] = {}

    for idx, tr in enumerate(raw_tracks):
        raw_segs = tr.get("segments") or []
        tr_type = str(tr.get("type") or "video")
        is_text_track = (
            tr_type in ("text", "subtitle")
            or (raw_segs and all(str(s.get("material_id") or "") in texts_by_id for s in raw_segs))
        )

        if is_text_track:
            tr_render_index = tr.get("render_index")
            if tr_render_index is None and raw_segs:
                tr_render_index = raw_segs[0].get("track_render_index", raw_segs[0].get("render_index", 0))
            tr_render_index = int(tr_render_index or 0)
            sub_segs: List[SubtitleSegmentIR] = []
            for seg in raw_segs:
                mat_id = str(seg.get("material_id") or "")
                tmat = texts_by_id.get(mat_id)
                if not tmat:
                    continue
                target_tr = seg.get("target_timerange") or {}
                target_start_us = to_us(target_tr.get("start", 0), unit)
                target_dur_us = to_us(target_tr.get("duration", 0), unit)
                if target_dur_us <= 0:
                    continue
                text, style = _extract_text_and_style(tmat)
                if not text:
                    continue
                sub_segs.append(
                    SubtitleSegmentIR(
                        segment_id=str(seg.get("id") or f"sub-{idx}-{len(sub_segs)}"),
                        material_id=mat_id,
                        text=text,
                        target_start_us=target_start_us,
                        target_duration_us=target_dur_us,
                        transform=_parse_clip_transform(seg),
                        keyframes=_parse_keyframes(seg.get("common_keyframes") or [], unit),
                        style=style,
                    )
                )
            sub_segs.sort(key=lambda s: s.target_start_us)
            if sub_segs:
                subtitle_tracks_out.append(
                    SubtitleTrackIR(
                        track_id=str(tr.get("id") or f"text-track-{idx}"),
                        track_type="text",
                        name=str(tr.get("name") or ""),
                        render_index=tr_render_index,
                        mute=bool(tr.get("mute", False)),
                        segments=sub_segs,
                    )
                )
            continue

        if tr_type not in ("video", "audio"):
            skipped_track_types[tr_type] = skipped_track_types.get(tr_type, 0) + 1
            continue
        raw_segs = tr.get("segments") or []
        # Jianying sometimes puts render_index on segments (`track_render_index` / `render_index`)
        tr_render_index = tr.get("render_index")
        if tr_render_index is None and raw_segs:
            tr_render_index = raw_segs[0].get("track_render_index", raw_segs[0].get("render_index", 0))
        tr_render_index = int(tr_render_index or 0)

        segments_out: List[SegmentIR] = []
        for seg in raw_segs:
            mat_id = str(seg.get("material_id") or "")
            media_key = mat_to_key.get(mat_id, "")
            if not media_key or media_key not in media_assets:
                warnings.append(f"Skipped segment {seg.get('id', '?')}: missing material {mat_id}")
                continue

            asset = media_assets[media_key]
            target_tr = seg.get("target_timerange") or {}
            target_start_us = to_us(target_tr.get("start", 0), unit)
            target_dur_us = to_us(target_tr.get("duration", 0), unit)
            if target_dur_us <= 0:
                continue

            source_tr = seg.get("source_timerange")
            if isinstance(source_tr, dict):
                source_start_us = to_us(source_tr.get("start", 0), unit)
                source_dur_us = to_us(source_tr.get("duration", target_dur_us), unit)
            else:
                source_start_us = 0
                source_dur_us = target_dur_us

            extra_refs = [str(r) for r in (seg.get("extra_material_refs") or [])]
            speed_info = _extract_speed_info(
                seg, extra_refs, speeds_by_id, source_dur_us, target_dur_us, fps
            )
            transform = _parse_clip_transform(seg)
            keyframes = _parse_keyframes(seg.get("common_keyframes") or [], unit)

            # Audio fade
            fade_ir: Optional[AudioFadeIR] = None
            for ref in extra_refs:
                af = audio_fades_by_id.get(ref)
                if af:
                    fade_ir = AudioFadeIR(
                        fade_in_us=to_us(af.get("fade_in_duration", 0), unit),
                        fade_out_us=to_us(af.get("fade_out_duration", 0), unit),
                    )
                    break

            # Outgoing transition (attached to the preceding segment in Jianying)
            trans_ir: Optional[TransitionIR] = None
            for ref in extra_refs:
                tr_mat = transitions_by_id.get(ref)
                if tr_mat:
                    dur_us = to_us(tr_mat.get("duration", 0), unit)
                    if dur_us > 0:
                        trans_ir = TransitionIR(
                            name=str(tr_mat.get("name") or "Transition"),
                            duration_us=dur_us,
                            is_overlap=bool(tr_mat.get("is_overlap", True)),
                            effect_id=str(tr_mat.get("effect_id") or ""),
                            resource_id=str(tr_mat.get("resource_id") or ""),
                        )
                    break

            notes = describe_transform_notes(transform) if tr_type == "video" else []
            if speed_info.is_curve:
                notes.append(
                    f"Curve speed detected (approximated as constant {speed_info.speed:.2f}x)."
                )
                markers.append(
                    MarkerIR(
                        name=f"Curve Speed ({speed_info.speed:.2f}x)",
                        comment="Jianying curve speed approximated as constant speed in FCP7 XML.",
                        time_us=target_start_us,
                        duration_us=target_dur_us,
                        color="yellow",
                    )
                )

            volume = float(seg.get("volume", 1.0))
            mute = bool(seg.get("mute", False) or tr.get("mute", False))
            # Check if audio was extracted/separated from this video clip
            audio_separated = bool(seg.get("is_tone_modify", False) and False)
            if seg.get("source") == "segmentsource_audio_separated":
                audio_separated = True

            has_embedded_audio = (
                tr_type == "video"
                and asset.media_type == "video"
                and asset.has_audio
                and not audio_separated
            )

            segments_out.append(
                SegmentIR(
                    segment_id=str(seg.get("id") or f"seg-{idx}-{len(segments_out)}"),
                    material_id=mat_id,
                    media_key=media_key,
                    track_type=tr_type,
                    target_start_us=target_start_us,
                    target_duration_us=target_dur_us,
                    source_start_us=source_start_us,
                    source_duration_us=source_dur_us,
                    speed=speed_info,
                    volume=volume,
                    mute=mute,
                    transform=transform,
                    keyframes=keyframes,
                    audio_fade=fade_ir,
                    outgoing_transition=trans_ir,
                    has_embedded_audio=has_embedded_audio,
                    audio_separated=audio_separated,
                    notes=notes,
                )
            )

        segments_out.sort(key=lambda s: s.target_start_us)
        tracks_out.append(
            TrackIR(
                track_id=str(tr.get("id") or f"track-{idx}"),
                track_type=tr_type,
                name=str(tr.get("name") or ""),
                render_index=tr_render_index,
                mute=bool(tr.get("mute", False)),
                segments=segments_out,
            )
        )

    if skipped_track_types:
        summary = ", ".join(f"{k}x{v}" for k, v in sorted(skipped_track_types.items()))
        warnings.append(f"Non-video/audio tracks not represented in FCP7 XML: {summary}")

    # Sort tracks: video first by render_index asc (V1, V2, ...), then audio by render_index asc
    video_tracks = [t for t in tracks_out if t.track_type == "video"]
    audio_tracks = [t for t in tracks_out if t.track_type == "audio"]
    video_tracks.sort(key=lambda t: t.render_index)
    audio_tracks.sort(key=lambda t: t.render_index)

    subtitle_tracks_out.sort(key=lambda t: t.render_index)

    max_seg_end = max(
        [s.target_start_us + s.target_duration_us for t in tracks_out for s in t.segments]
        + [s.target_start_us + s.target_duration_us for t in subtitle_tracks_out for s in t.segments],
        default=0,
    )
    duration_us = max(to_us(raw.get("duration", 0), unit), max_seg_end)

    return TimelineIR(
        name=name,
        timeline_id=timeline_id,
        width=width,
        height=height,
        fps=fps,
        ntsc=ntsc,
        duration_us=duration_us,
        time_unit=unit,
        media=media_assets,
        tracks=video_tracks + audio_tracks,
        subtitle_tracks=subtitle_tracks_out,
        markers=markers,
        warnings=warnings,
        source_draft_dir=draft_dir,
        app_version=app_version,
    )
