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
    """Detect whether timestamps in the draft are microseconds ('us') or nanoseconds ('ns').

    Note: Still photos in Jianying (e.g. '黑场') have a nominal duration of 10,800,000,000 us
    (3 hours), so material durations must NOT be used as a naive 10e9 threshold. Instead,
    inspect actual timeline segment target_timerange durations.
    """
    seg_durs: List[int] = []
    for track in raw.get("tracks") or []:
        for seg in track.get("segments") or []:
            td = int((seg.get("target_timerange") or {}).get("duration") or 0)
            if td > 0:
                if td < 10_000_000:
                    # < 10 ms in ns (shorter than a single frame at <=100 fps) -> definitely us
                    return "us"
                seg_durs.append(td)

    raw_dur = int(raw.get("duration") or 0)
    if 0 < raw_dur < 10_000_000:
        return "us"

    if seg_durs:
        seg_durs.sort()
        median_td = seg_durs[len(seg_durs) // 2]
        # >= 1e9 per segment would mean >= 16.6 minutes median clip length in us (1s in ns)
        if median_td >= 1_000_000_000:
            return "ns"
        return "us"

    # Empty timeline fallback: >= 100s in ns (~27.7h in us, well above 3h photo nominal duration)
    if raw_dur >= 100_000_000_000:
        return "ns"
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


def _detect_black_chroma_screen(
    extra_refs: Sequence[str],
    chromas_by_id: Dict[str, Dict[str, Any]],
) -> str:
    """If a segment uses Jianying Chroma Key targeting near-black, map to FCP7 'screen' composite mode."""
    for ref_id in extra_refs:
        ch = chromas_by_id.get(ref_id)
        if not ch:
            continue
        intensity = float(ch.get("intensity_value") or 0.0)
        color = str(ch.get("color") or "").strip().lstrip("#")
        if intensity > 0.05 and len(color) >= 6:
            try:
                r = int(color[0:2], 16)
                g = int(color[2:4], 16)
                b = int(color[4:6], 16)
                if max(r, g, b) <= 24:
                    return "screen"
            except ValueError:
                pass
    return ""


def _parse_clip_transform(
    seg_data: Dict[str, Any],
    mat_data: Optional[Dict[str, Any]] = None,
    composite_mode: str = "",
) -> ClipTransform:
    clip = seg_data.get("clip") or {}
    scale = clip.get("scale") or {}
    trans = clip.get("transform") or {}
    flip = clip.get("flip") or {}
    crop_left = crop_right = crop_top = crop_bottom = 0.0
    if isinstance(mat_data, dict):
        crop = mat_data.get("crop")
        if isinstance(crop, dict) and crop:
            ulx = float(crop.get("upper_left_x", 0.0) if crop.get("upper_left_x") is not None else 0.0)
            urx = float(crop.get("upper_right_x", 1.0) if crop.get("upper_right_x") is not None else 1.0)
            uly = float(crop.get("upper_left_y", 0.0) if crop.get("upper_left_y") is not None else 0.0)
            lly = float(crop.get("lower_left_y", 1.0) if crop.get("lower_left_y") is not None else 1.0)
            crop_left = max(0.0, min(1.0, ulx))
            crop_right = max(0.0, min(1.0, 1.0 - urx))
            crop_top = max(0.0, min(1.0, uly))
            crop_bottom = max(0.0, min(1.0, 1.0 - lly))
    return ClipTransform(
        scale_x=float(scale.get("x", 1.0)),
        scale_y=float(scale.get("y", 1.0)),
        pos_x=float(trans.get("x", 0.0)),
        pos_y=float(trans.get("y", 0.0)),
        rotation=float(clip.get("rotation", 0.0)),
        alpha=float(clip.get("alpha", 1.0)),
        flip_h=bool(flip.get("horizontal", False)),
        flip_v=bool(flip.get("vertical", False)),
        crop_left=crop_left,
        crop_right=crop_right,
        crop_top=crop_top,
        crop_bottom=crop_bottom,
        composite_mode=composite_mode,
    )


def _eval_kf_curve(pts: List[KeyframePoint], t_us: int) -> float:
    if len(pts) == 1 or t_us <= pts[0].time_offset_us:
        return pts[0].value
    if t_us >= pts[-1].time_offset_us:
        return pts[-1].value
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        if a.time_offset_us <= t_us <= b.time_offset_us:
            span = b.time_offset_us - a.time_offset_us
            if span <= 0:
                return b.value
            frac = (t_us - a.time_offset_us) / span
            return a.value + (b.value - a.value) * frac
    return pts[-1].value


def _project_wrapper_kfs(
    wrap_pts: List[KeyframePoint],
    ov_start: int,
    ov_end: int,
    new_src_start: int,
    sub_spd: float,
    *,
    mul: float = 1.0,
    add: float = 0.0,
) -> List[KeyframePoint]:
    if not wrap_pts:
        return []
    sample_times = [ov_start]
    for p in wrap_pts:
        if ov_start < p.time_offset_us < ov_end:
            sample_times.append(p.time_offset_us)
    sample_times.append(ov_end)
    out: List[KeyframePoint] = []
    for t_w in sample_times:
        val = _eval_kf_curve(wrap_pts, t_w) * mul + add
        t_sub = new_src_start + int(round((t_w - ov_start) * sub_spd))
        if out and out[-1].time_offset_us == t_sub:
            out[-1] = KeyframePoint(time_offset_us=t_sub, value=val)
        else:
            out.append(KeyframePoint(time_offset_us=t_sub, value=val))
    return out


_FADE_IN_ANIM_NAMES = ("渐显", "淡入", "渐入", "fade in", "fadein")
_FADE_OUT_ANIM_NAMES = ("渐隐", "淡出", "渐出", "fade out", "fadeout")


def _extract_video_animations(
    extra_refs: List[str],
    anims_by_id: Dict[str, Dict[str, Any]],
    unit: str,
) -> Tuple[int, int, List[Tuple[str, str, int]]]:
    """Extract fade-in/fade-out durations (us) and unmapped animations from material_animations.

    Returns (fade_in_us, fade_out_us, unmapped_list[(anim_type, name, duration_us)]).
    """
    fade_in_us = 0
    fade_out_us = 0
    unmapped: List[Tuple[str, str, int]] = []
    for ref in extra_refs:
        amat = anims_by_id.get(ref)
        if not amat:
            continue
        for anim in amat.get("animations") or []:
            if not isinstance(anim, dict):
                continue
            atype = str(anim.get("type") or "").strip().lower()
            aname = str(anim.get("name") or "").strip()
            aname_l = aname.lower()
            adur_us = max(0, to_us(anim.get("duration", 0), unit))
            if adur_us <= 0:
                continue
            if atype == "in" and any(k in aname_l for k in _FADE_IN_ANIM_NAMES):
                fade_in_us = max(fade_in_us, adur_us)
            elif atype == "out" and any(k in aname_l for k in _FADE_OUT_ANIM_NAMES):
                fade_out_us = max(fade_out_us, adur_us)
            else:
                unmapped.append((atype or "anim", aname or "动画", adur_us))
    return fade_in_us, fade_out_us, unmapped


def _apply_fade_animations_to_alpha_kfs(
    alpha_kfs: List[KeyframePoint],
    base_alpha: float,
    fade_in_us: int,
    fade_out_us: int,
    src_start_us: int,
    src_dur_us: int,
    speed: float,
) -> List[KeyframePoint]:
    """Synthesize linear opacity keyframes from Jianying 渐显/渐隐 animations when no manual alpha keyframes exist."""
    if alpha_kfs or (fade_in_us <= 0 and fade_out_us <= 0) or src_dur_us <= 0:
        return alpha_kfs
    spd = max(0.01, abs(speed))
    src_end_us = src_start_us + src_dur_us
    fi_src = min(src_dur_us, int(round(fade_in_us * spd))) if fade_in_us > 0 else 0
    fo_src = min(src_dur_us, int(round(fade_out_us * spd))) if fade_out_us > 0 else 0
    a = max(0.0, min(1.0, float(base_alpha)))
    pts: List[KeyframePoint] = []

    if fi_src > 0 and fo_src > 0:
        t_in_end = src_start_us + fi_src
        t_out_start = src_end_us - fo_src
        if t_in_end < t_out_start:
            pts = [
                KeyframePoint(src_start_us, 0.0),
                KeyframePoint(t_in_end, a),
                KeyframePoint(t_out_start, a),
                KeyframePoint(src_end_us, 0.0),
            ]
        else:
            mid = (src_start_us + src_end_us) // 2
            pts = [
                KeyframePoint(src_start_us, 0.0),
                KeyframePoint(mid, a),
                KeyframePoint(src_end_us, 0.0),
            ]
    elif fi_src > 0:
        pts = [
            KeyframePoint(src_start_us, 0.0),
            KeyframePoint(src_start_us + fi_src, a),
        ]
    elif fo_src > 0:
        pts = [
            KeyframePoint(src_end_us - fo_src, a),
            KeyframePoint(src_end_us, 0.0),
        ]
    return pts


def _merge_effect_track_markers(
    entries: List[Tuple[int, int, str, str]],
    fps: float,
) -> List[MarkerIR]:
    """Group simultaneous unrepresented effect/filter/sticker track clips into clean ranged markers."""
    if not entries:
        return []
    tol_us = max(42_000, int(round(2.5 * 1_000_000.0 / max(1.0, fps))))
    entries_sorted = sorted(entries, key=lambda e: (e[0], e[1], e[2], e[3]))
    groups: List[Dict[str, Any]] = []
    for st, du, kind, name in entries_sorted:
        placed = False
        for g in groups:
            if g["kind"] == kind and abs(g["start"] - st) <= tol_us and abs(g["dur"] - du) <= tol_us:
                if name not in g["names"]:
                    g["names"].append(name)
                g["start"] = min(g["start"], st)
                g["end"] = max(g["end"], st + du)
                g["dur"] = g["end"] - g["start"]
                placed = True
                break
        if not placed:
            groups.append({"kind": kind, "start": st, "end": st + du, "dur": du, "names": [name]})

    kind_labels = {
        "effect": ("画面特效", "purple"),
        "filter": ("滤镜轨", "cyan"),
        "adjust": ("调节层", "cyan"),
        "sticker": ("贴纸轨", "pink"),
    }
    out: List[MarkerIR] = []
    for g in groups:
        prefix, color = kind_labels.get(g["kind"], (g["kind"], "purple"))
        joined = " / ".join(g["names"])
        out.append(
            MarkerIR(
                name=f"{prefix}: {joined}",
                comment=f"剪映{prefix}（{joined}）无法通过 XML/AAF 直接还原，请在达芬奇按需补做或回批剪映保留。",
                time_us=g["start"],
                duration_us=g["dur"],
                color=color,
            )
        )
    return out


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
    relink_index: Optional[_RelinkIndex] = None,
    defer_offline_warnings: bool = False,
) -> Tuple[Dict[str, MediaAsset], Dict[str, str]]:
    """Parse materials.* into deduplicated MediaAsset objects and material_id -> media_key map."""
    materials = raw.get("materials") or {}
    assets: Dict[str, MediaAsset] = {}
    mat_to_key: Dict[str, str] = {}
    if relink_index is None and relink_dirs:
        relink_index = _RelinkIndex(relink_dirs)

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
            if not defer_offline_warnings and path and not asset.exists:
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
    flatten_compounds: bool = True,
    _probe_cache: Optional[MediaProbeCache] = None,
    _relink_index: Optional[_RelinkIndex] = None,
    _depth: int = 0,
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
    probe_cache = _probe_cache if _probe_cache is not None else MediaProbeCache(enable_probe=probe_media)
    relink_index = _relink_index if _relink_index is not None else (_RelinkIndex(relink_dirs) if relink_dirs else None)
    media_assets, mat_to_key = _build_media_assets(
        raw,
        unit,
        fps,
        probe_cache,
        warnings,
        draft_dir=draft_dir,
        relink_dirs=relink_dirs,
        relink_existing=relink_existing,
        relink_index=relink_index,
        defer_offline_warnings=True,
    )

    materials = raw.get("materials") or {}
    video_mats = {str(v["id"]): v for v in (materials.get("videos") or []) if isinstance(v, dict) and "id" in v}
    chromas_by_id = {str(c["id"]): c for c in (materials.get("chromas") or []) if isinstance(c, dict) and "id" in c}
    speeds_by_id = {str(s["id"]): s for s in (materials.get("speeds") or []) if "id" in s}
    transitions_by_id = {str(t["id"]): t for t in (materials.get("transitions") or []) if "id" in t}
    audio_fades_by_id = {str(f["id"]): f for f in (materials.get("audio_fades") or []) if "id" in f}
    anims_by_id = {str(a["id"]): a for a in (materials.get("material_animations") or []) if isinstance(a, dict) and "id" in a}
    video_effects_by_id = {str(e["id"]): e for e in (materials.get("video_effects") or []) if isinstance(e, dict) and "id" in e}
    effects_by_id = {str(e["id"]): e for e in (materials.get("effects") or []) if isinstance(e, dict) and "id" in e}
    stickers_by_id = {str(st["id"]): st for st in (materials.get("stickers") or []) if isinstance(st, dict) and "id" in st}
    texts_by_id = {str(tx["id"]): tx for tx in (materials.get("texts") or []) if "id" in tx}
    drafts_by_id: Dict[str, Dict[str, Any]] = {
        str(d["id"]): d["draft"]
        for d in (materials.get("drafts") or [])
        if isinstance(d, dict) and d.get("id") and isinstance(d.get("draft"), dict)
    }

    raw_tracks = raw.get("tracks") or []
    tracks_out: List[TrackIR] = []
    extra_flattened_tracks: List[TrackIR] = []
    subtitle_tracks_out: List[SubtitleTrackIR] = []
    skipped_track_types: Dict[str, int] = {}
    raw_effect_marker_entries: List[Tuple[int, int, str, str]] = []
    flattened_compound_count = 0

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
            for seg in raw_segs:
                target_tr = seg.get("target_timerange") or {}
                st_us = to_us(target_tr.get("start", 0), unit)
                du_us = to_us(target_tr.get("duration", 0), unit)
                if du_us <= 0:
                    continue
                mid = str(seg.get("material_id") or "")
                mat_obj = video_effects_by_id.get(mid) or effects_by_id.get(mid) or stickers_by_id.get(mid) or {}
                eff_name = str(mat_obj.get("name") or mat_obj.get("material_name") or tr_type).strip()
                raw_effect_marker_entries.append((st_us, du_us, tr_type, eff_name))
            continue
        raw_segs = tr.get("segments") or []
        # Jianying sometimes puts render_index on segments (`track_render_index` / `render_index`)
        tr_render_index = tr.get("render_index")
        if tr_render_index is None and raw_segs:
            tr_render_index = raw_segs[0].get("track_render_index", raw_segs[0].get("render_index", 0))
        tr_render_index = int(tr_render_index or 0)

        segments_out: List[SegmentIR] = []
        for seg in raw_segs:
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

            # Auto-flatten Jianying compound clips (materials.drafts) into real source segments
            compound_ref = next((r for r in extra_refs if r in drafts_by_id), None) if (flatten_compounds and _depth < 8) else None
            if compound_ref is not None:
                sub_raw = drafts_by_id[compound_ref]
                sub_tl = parse_draft_to_timeline(
                    sub_raw,
                    probe_media=probe_media,
                    draft_dir=draft_dir,
                    relink_dirs=relink_dirs,
                    relink_existing=relink_existing,
                    flatten_compounds=True,
                    _probe_cache=probe_cache,
                    _relink_index=relink_index,
                    _depth=_depth + 1,
                )
                wrap_speed_info = _extract_speed_info(
                    seg, extra_refs, speeds_by_id, source_dur_us, target_dur_us, fps
                )
                wrap_speed = max(0.01, wrap_speed_info.speed)
                wrap_vol = float(seg.get("volume", 1.0))
                wrap_mute = bool(seg.get("mute", False) or tr.get("mute", False))
                wrap_mat = video_mats.get(str(seg.get("material_id") or ""))
                wrap_transform = _parse_clip_transform(seg, wrap_mat)
                wrap_kfs = _parse_keyframes(seg.get("common_keyframes") or [], unit)
                wrap_fi_us, wrap_fo_us, wrap_unmapped_anims = _extract_video_animations(extra_refs, anims_by_id, unit)
                if tr_type == "video":
                    wrap_kfs.alpha = _apply_fade_animations_to_alpha_kfs(
                        wrap_kfs.alpha,
                        wrap_transform.alpha,
                        wrap_fi_us,
                        wrap_fo_us,
                        source_start_us,
                        source_dur_us,
                        wrap_speed,
                    )
                    for atype, aname, adur_us in wrap_unmapped_anims:
                        lbl = "入场动画" if atype == "in" else ("出场动画" if atype == "out" else "动画")
                        markers.append(
                            MarkerIR(
                                name=f"未支持{lbl}: {aname}",
                                comment=f"剪映复合片段上的{lbl}「{aname}」无法通过 XML/AAF 直接还原。",
                                time_us=target_start_us if atype != "out" else max(target_start_us, target_start_us + target_dur_us - adur_us),
                                duration_us=min(target_dur_us, adur_us),
                                color="cyan",
                            )
                        )
                win_start = source_start_us
                win_end = source_start_us + source_dur_us

                def _clip_sub_segments(sub_segs: List[SegmentIR]) -> List[SegmentIR]:
                    out_list: List[SegmentIR] = []
                    for ss in sub_segs:
                        s_start = ss.target_start_us
                        s_end = ss.target_start_us + ss.target_duration_us
                        ov_start = max(s_start, win_start)
                        ov_end = min(s_end, win_end)
                        if ov_end <= ov_start:
                            continue
                        left_trim = ov_start - s_start
                        vis_dur = ov_end - ov_start
                        sub_spd = max(0.01, ss.speed.speed)
                        new_src_start = ss.source_start_us + int(round(left_trim * sub_spd))
                        new_src_dur = max(1, int(round(vis_dur * sub_spd)))
                        new_tgt_start = target_start_us + int(round((ov_start - win_start) / wrap_speed))
                        new_tgt_dur = max(1, int(round(vis_dur / wrap_speed)))

                        combined_speed = SpeedInfo(
                            speed=ss.speed.speed * wrap_speed,
                            reverse=(ss.speed.reverse != wrap_speed_info.reverse),
                            is_curve=(ss.speed.is_curve or wrap_speed_info.is_curve),
                            curve_points=ss.speed.curve_points or wrap_speed_info.curve_points,
                        )
                        comp_transform = ClipTransform(
                            scale_x=ss.transform.scale_x * wrap_transform.scale_x,
                            scale_y=ss.transform.scale_y * wrap_transform.scale_y,
                            pos_x=ss.transform.pos_x * wrap_transform.scale_x + wrap_transform.pos_x,
                            pos_y=ss.transform.pos_y * wrap_transform.scale_y + wrap_transform.pos_y,
                            rotation=ss.transform.rotation + wrap_transform.rotation,
                            alpha=ss.transform.alpha * wrap_transform.alpha,
                            flip_h=(ss.transform.flip_h != wrap_transform.flip_h),
                            flip_v=(ss.transform.flip_v != wrap_transform.flip_v),
                            crop_left=max(ss.transform.crop_left, wrap_transform.crop_left),
                            crop_right=max(ss.transform.crop_right, wrap_transform.crop_right),
                            crop_top=max(ss.transform.crop_top, wrap_transform.crop_top),
                            crop_bottom=max(ss.transform.crop_bottom, wrap_transform.crop_bottom),
                        )
                        comp_kfs = ClipKeyframes(
                            pos_x=ss.keyframes.pos_x or _project_wrapper_kfs(wrap_kfs.pos_x, ov_start, ov_end, new_src_start, sub_spd, add=ss.transform.pos_x),
                            pos_y=ss.keyframes.pos_y or _project_wrapper_kfs(wrap_kfs.pos_y, ov_start, ov_end, new_src_start, sub_spd, add=ss.transform.pos_y),
                            scale_x=ss.keyframes.scale_x or _project_wrapper_kfs(wrap_kfs.scale_x, ov_start, ov_end, new_src_start, sub_spd, mul=ss.transform.scale_x),
                            scale_y=ss.keyframes.scale_y or _project_wrapper_kfs(wrap_kfs.scale_y, ov_start, ov_end, new_src_start, sub_spd, mul=ss.transform.scale_y),
                            rotation=ss.keyframes.rotation or _project_wrapper_kfs(wrap_kfs.rotation, ov_start, ov_end, new_src_start, sub_spd, add=ss.transform.rotation),
                            alpha=ss.keyframes.alpha or _project_wrapper_kfs(wrap_kfs.alpha, ov_start, ov_end, new_src_start, sub_spd, mul=ss.transform.alpha),
                            volume=ss.keyframes.volume or _project_wrapper_kfs(wrap_kfs.volume, ov_start, ov_end, new_src_start, sub_spd, mul=ss.volume),
                        )
                        if ss.media_key in sub_tl.media:
                            media_assets.setdefault(ss.media_key, sub_tl.media[ss.media_key])
                        out_list.append(
                            SegmentIR(
                                segment_id=f"{seg.get('id', 'cmp')}_{ss.segment_id}",
                                material_id=ss.material_id,
                                media_key=ss.media_key,
                                track_type=ss.track_type,
                                target_start_us=new_tgt_start,
                                target_duration_us=new_tgt_dur,
                                source_start_us=new_src_start,
                                source_duration_us=new_src_dur,
                                speed=combined_speed,
                                volume=ss.volume * wrap_vol,
                                mute=(ss.mute or wrap_mute),
                                transform=comp_transform,
                                keyframes=comp_kfs,
                                audio_fade=ss.audio_fade,
                                outgoing_transition=ss.outgoing_transition if ov_end == s_end else None,
                                has_embedded_audio=ss.has_embedded_audio,
                                audio_separated=ss.audio_separated,
                                notes=list(ss.notes) + [f"Flattened from compound clip ({compound_ref[:8]})"],
                            )
                        )
                    return out_list

                same_type_tracks = [st for st in sub_tl.tracks if st.track_type == tr_type and st.segments]
                other_type_tracks = [st for st in sub_tl.tracks if st.track_type != tr_type and st.segments]
                if same_type_tracks or other_type_tracks:
                    flattened_compound_count += 1
                    for st_i, st in enumerate(same_type_tracks):
                        clipped = _clip_sub_segments(st.segments)
                        if not clipped:
                            continue
                        if st_i == 0:
                            segments_out.extend(clipped)
                        else:
                            extra_flattened_tracks.append(
                                TrackIR(
                                    track_id=f"cmp-{compound_ref[:8]}-{tr_type}-{st_i}",
                                    track_type=tr_type,
                                    name=f"Compound {tr_type} +{st_i}",
                                    render_index=tr_render_index + st_i,
                                    mute=wrap_mute or st.mute,
                                    segments=clipped,
                                )
                            )
                    for ot_i, ot in enumerate(other_type_tracks):
                        clipped = _clip_sub_segments(ot.segments)
                        if clipped:
                            extra_flattened_tracks.append(
                                TrackIR(
                                    track_id=f"cmp-{compound_ref[:8]}-{ot.track_type}-{ot_i}",
                                    track_type=ot.track_type,
                                    name=f"Compound {ot.track_type}",
                                    render_index=100 + ot_i,
                                    mute=wrap_mute or ot.mute,
                                    segments=clipped,
                                )
                            )
                    for sub_st in sub_tl.subtitle_tracks:
                        clipped_subs: List[SubtitleSegmentIR] = []
                        for ssub in sub_st.segments:
                            ov_start = max(ssub.target_start_us, win_start)
                            ov_end = min(ssub.target_start_us + ssub.target_duration_us, win_end)
                            if ov_end <= ov_start:
                                continue
                            clipped_subs.append(
                                SubtitleSegmentIR(
                                    segment_id=f"{seg.get('id', 'cmp')}_{ssub.segment_id}",
                                    material_id=ssub.material_id,
                                    text=ssub.text,
                                    target_start_us=target_start_us + int(round((ov_start - win_start) / wrap_speed)),
                                    target_duration_us=max(1, int(round((ov_end - ov_start) / wrap_speed))),
                                    transform=ssub.transform,
                                    keyframes=ssub.keyframes,
                                    style=ssub.style,
                                )
                            )
                        if clipped_subs:
                            subtitle_tracks_out.append(
                                SubtitleTrackIR(
                                    track_id=f"cmp-{compound_ref[:8]}-sub",
                                    track_type="text",
                                    name=sub_st.name,
                                    render_index=sub_st.render_index,
                                    mute=sub_st.mute,
                                    segments=clipped_subs,
                                )
                            )
                    continue

            mat_id = str(seg.get("material_id") or "")
            media_key = mat_to_key.get(mat_id, "")
            if not media_key or media_key not in media_assets:
                warnings.append(f"Skipped segment {seg.get('id', '?')}: missing material {mat_id}")
                continue

            asset = media_assets[media_key]
            speed_info = _extract_speed_info(
                seg, extra_refs, speeds_by_id, source_dur_us, target_dur_us, fps
            )
            comp_mode = _detect_black_chroma_screen(extra_refs, chromas_by_id)
            transform = _parse_clip_transform(seg, video_mats.get(mat_id), composite_mode=comp_mode)
            keyframes = _parse_keyframes(seg.get("common_keyframes") or [], unit)

            # Video fade-in / fade-out animations (渐显/渐隐) -> Opacity keyframes; others -> Markers
            if tr_type == "video":
                anim_fi_us, anim_fo_us, unmapped_anims = _extract_video_animations(extra_refs, anims_by_id, unit)
                keyframes.alpha = _apply_fade_animations_to_alpha_kfs(
                    keyframes.alpha,
                    transform.alpha,
                    anim_fi_us,
                    anim_fo_us,
                    source_start_us,
                    source_dur_us,
                    speed_info.speed,
                )
                for atype, aname, adur_us in unmapped_anims:
                    lbl = "入场动画" if atype == "in" else ("出场动画" if atype == "out" else "动画")
                    markers.append(
                        MarkerIR(
                            name=f"未支持{lbl}: {aname}",
                            comment=f"剪映片段 '{asset.name}' 上的{lbl}「{aname}」无法通过 XML/AAF 直接还原。",
                            time_us=target_start_us if atype != "out" else max(target_start_us, target_start_us + target_dur_us - adur_us),
                            duration_us=min(target_dur_us, adur_us),
                            color="cyan",
                        )
                    )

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
                if speed_info.curve_points:
                    notes.append(
                        f"Curve speed detected (avg {speed_info.speed:.2f}x; exported as variable speed ramp in XML)."
                    )
                else:
                    notes.append(
                        f"Curve speed detected (approximated as constant {speed_info.speed:.2f}x)."
                    )
                    markers.append(
                        MarkerIR(
                            name=f"Curve Speed ({speed_info.speed:.2f}x)",
                            comment="Jianying curve speed approximated as constant speed (no curve_points present).",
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

    tracks_out.extend(extra_flattened_tracks)

    # Prune unused compound wrapper materials and emit offline warnings only for referenced assets
    used_media_keys = {s.media_key for t in tracks_out for s in t.segments}
    if used_media_keys:
        media_assets = {k: v for k, v in media_assets.items() if k in used_media_keys}
    if _depth == 0:
        for asset in media_assets.values():
            if asset.path and not asset.exists:
                warnings.append(f"Media file not found on disk (will link as offline): {asset.path}")
        if flattened_compound_count > 0:
            warnings.append(f"已自动展开 {flattened_compound_count} 处复合片段为真实子素材片段。")

    if raw_effect_marker_entries:
        markers.extend(_merge_effect_track_markers(raw_effect_marker_entries, fps))

    if skipped_track_types:
        summary = ", ".join(f"{k}x{v}" for k, v in sorted(skipped_track_types.items()))
        warnings.append(f"Non-video/audio tracks not represented in FCP7 XML (marked on timeline): {summary}")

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
