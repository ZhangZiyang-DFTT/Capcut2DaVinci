"""AAF (Advanced Authoring Format) timeline exporter using pyaaf2.

Targets Avid Media Composer, DaVinci Resolve, and Pro Tools compatibility
with linked external media mobs (AMA/Import descriptors), contiguous track
sequences with Filler gaps, transitions, transforms, speed control, audio gain
keyframes, and timeline comment markers.
"""

from __future__ import annotations

import os
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aaf2
from aaf2.rational import AAFRational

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
from .fcp7_xml import _crop_scale_and_offset, _solid_generator_rgb, us_to_frames


# Standard AAF AUIDs from aaf2.model.datadefs
_INTERP_LINEAR = "5b6c85a4-0ede-11d3-80a9-006008143e6f"

_PARAM_LEVEL = ("e4962320-2267-11d3-8a4c-0050040ef7d2", "Level", "Rational")
_PARAM_SPEED_RATIO = ("72559a80-24d7-11d3-8a50-0050040ef7d2", "SpeedRatio", "Rational")
_PARAM_AFX_OPACITY = ("8d56813d-847e-11d5-935a-50f857c10000", "AFX_FG_KEY_OPACITY_U", "Rational")
_PARAM_AFX_BORDER_H = ("8d568135-847e-11d5-935a-50f857c10000", "AFX_BORDER_H_U", "Rational")
_PARAM_AFX_BORDER_S = ("8d568136-847e-11d5-935a-50f857c10000", "AFX_BORDER_S_U", "Rational")
_PARAM_AFX_BORDER_L = ("8d568137-847e-11d5-935a-50f857c10000", "AFX_BORDER_L_U", "Rational")
_PARAM_POS_X = ("c573a510-071a-454f-b617-ad6ae69054c2", "PositionOffsetX", "Rational")
_PARAM_POS_Y = ("82e27478-1336-4ea3-bcb9-6b8f17864c42", "PositionOffsetY", "Rational")
_PARAM_SCALE_X = ("8d568129-847e-11d5-935a-50f857c10000", "ScaleX", "Rational")
_PARAM_SCALE_Y = ("8d56812a-847e-11d5-935a-50f857c10000", "ScaleY", "Rational")
_PARAM_ROTATION = ("062cfbd8-f4b1-4a50-b944-f39e2fc73c17", "Rotation", "Rational")
_PARAM_OPACITY = ("cb7c0ec4-f45f-4ee6-aef0-c63ddb134924", "OpacityLevel", "Rational")
_PARAM_CROP_LEFT = ("d47b3377-318c-4657-a9d8-75811b6dc3d1", "CropLeft", "Rational")
_PARAM_CROP_RIGHT = ("5ecc9dd5-21c1-462b-9fec-c2bd85f14033", "CropRight", "Rational")
_PARAM_CROP_TOP = ("8170a539-9b55-4051-9d4e-46598d01b914", "CropTop", "Rational")
_PARAM_CROP_BOTTOM = ("154ba82b-990a-4c80-9101-3037e28839a1", "CropBottom", "Rational")
_PARAM_AMPLITUDE = ("e4962321-2267-11d3-8a4c-0050040ef7d2", "Amplitude", "Rational")
_PARAM_SMPTE_WIPE = ("e4962323-2267-11d3-8a4c-0050040ef7d2", "SMPTEWipeNumber", "Int32")

_OP_VIDEO_DISSOLVE = ("89d9b67e-5584-302d-9abd-8bd330c46841", "Avid Video Dissolve", "picture", 2, False)
_OP_DIP_TO_COLOR = ("5e9010d1-2ab3-37bc-9166-5d74846558ac", "Avid Dip To Color", "picture", 2, False)
_OP_SMPTE_WIPE = ("0c3bea44-fc05-11d2-8a29-0050040ef7d2", "SMPTE Video Wipe", "picture", 2, False)
_OP_MONO_AUDIO_DISSOLVE = ("0c3bea41-fc05-11d2-8a29-0050040ef7d2", "Avid Audio Dissolve", "sound", 2, False)
_OP_SPEED_CONTROL = ("9d2ea890-0968-11d3-8a38-0050040ef7d2", "Motion Control", "picture", 1, True)
_OP_VIDEO_SCALE = ("2e0a119d-e6f7-4bee-b5dc-6dd42988687e", "Video Scale", "picture", 1, False)
_OP_VIDEO_POS = ("86f5711e-ee72-450c-a118-17cf3b175dff", "Video Position", "picture", 1, False)
_OP_VIDEO_ROTATE = ("f2ca330d-8d45-4db4-b1b5-136ab055586f", "Video Rotate", "picture", 1, False)
_OP_VIDEO_CROP = ("f5826680-26c5-4149-8554-43d3c7a3bc09", "Video Crop", "picture", 1, False)
_OP_VIDEO_OPACITY = ("9bb90dfd-2aad-49af-b09c-8ba6cd5281d1", "Video Opacity", "picture", 1, False)
_OP_MONO_AUDIO_GAIN = ("9d2ea894-0968-11d3-8a38-0050040ef7d2", "Audio Gain", "sound", 1, False)


def _aaf_rate(fps: float, ntsc: bool) -> AAFRational:
    tb, is_ntsc = classify_fps(fps)
    if is_ntsc or ntsc:
        if tb in (24, 30, 48, 60):
            return AAFRational(tb * 1000, 1001)
    return AAFRational(max(1, tb), 1)


def _to_rational(val: float, denom: int = 10000) -> AAFRational:
    return AAFRational(int(round(val * denom)), denom)


def _path_to_file_url(path: str) -> str:
    if not path:
        return ""
    try:
        return Path(path).resolve().as_uri()
    except Exception:
        from urllib.parse import quote

        norm = path.replace("\\", "/")
        if norm.startswith("/"):
            return f"file://{quote(norm, safe='/')}"
        return f"file:///{quote(norm, safe='/:')}"


class _DefRegistry:
    """Lazily registers AAF Dictionary definitions once per file."""

    def __init__(self, f: aaf2.file.AAFFile) -> None:
        self.f = f
        self._params: Dict[str, Any] = {}
        self._ops: Dict[str, Any] = {}
        self.linear_interp = f.create.InterpolationDef(_INTERP_LINEAR, "Linear")
        f.dictionary.register_def(self.linear_interp)

    def param(self, spec: Tuple[str, str, str]) -> Any:
        auid, name, typedef = spec
        if auid not in self._params:
            p = self.f.create.ParameterDef(auid, name, name, typedef=typedef)
            self.f.dictionary.register_def(p)
            self._params[auid] = p
        return self._params[auid]

    def op(self, spec: Tuple[str, str, str, int, bool], param_specs: List[Tuple[str, str, str]]) -> Any:
        auid, name, media_kind, num_inputs, is_timewarp = spec
        if auid not in self._ops:
            op_def = self.f.create.OperationDef(auid, name, name)
            op_def.media_kind = media_kind
            op_def["IsTimeWarp"].value = is_timewarp
            op_def["NumberInputs"].value = num_inputs
            op_def["Bypass"].value = 1 if num_inputs == 2 else 0
            for ps in param_specs:
                op_def["ParametersDefined"].append(self.param(ps))
            self.f.dictionary.register_def(op_def)
            self._ops[auid] = op_def
        return self._ops[auid]


def _create_linked_master_mob(
    f: aaf2.file.AAFFile,
    asset: MediaAsset,
    timeline_fps: float,
    timeline_ntsc: bool,
    mob_index: int = 1,
) -> Tuple[Any, Optional[int], List[int]]:
    """Create TapeMob -> SourceMob -> MasterMob linked to external media path.

    Returns (master_mob, picture_slot_id, sound_slot_ids).
    """
    media_fps = asset.fps if asset.fps > 0 else timeline_fps
    _, media_ntsc = classify_fps(media_fps)
    edit_rate = _aaf_rate(media_fps, media_ntsc)
    tb, _ = classify_fps(media_fps)
    length_frames = max(1, asset.duration_frames or us_to_frames(asset.duration_us, media_fps) or tb * 10)
    sound_rate = AAFRational(asset.audio_sample_rate or 48000, 1)
    sound_samples = max(1, int(round((length_frames / float(edit_rate)) * float(sound_rate))))

    # 1) Tape / Origin SourceMob (name serves as Reel / Tape ID in Avid & Resolve)
    tape_mob = f.create.SourceMob()
    if asset.reel_name:
        tape_mob.name = asset.reel_name
    elif not asset.exists:
        # Prevent Resolve/Avid from falsely conforming offline clips (like 黑场)
        # onto unrelated 00:00:00:00 clips in the Media Pool.
        tag = "OFFLINE_MATTE" if _solid_generator_rgb(asset) is not None else "OFFLINE"
        tape_mob.name = f"{tag}_{mob_index:03d}"
    else:
        tape_mob.name = Path(asset.path or asset.name).stem or asset.name
    tape_mob.descriptor = f.create.ImportDescriptor()

    tape_pic_slot = None
    if asset.has_video:
        tape_pic_slot = tape_mob.create_picture_slot(edit_rate=edit_rate)
        tape_pic_slot.segment.length = length_frames
        sc = f.create.SourceClip(media_kind="picture", length=length_frames)
        tape_pic_slot.segment.components.append(sc)

    tape_sound_slots = []
    num_ch = max(1, min(2, asset.audio_channels)) if asset.has_audio else 0
    for ch in range(num_ch):
        s_slot = tape_mob.create_sound_slot(edit_rate=edit_rate)
        s_slot.segment.length = length_frames
        sc = f.create.SourceClip(media_kind="sound", length=length_frames)
        s_slot.segment.components.append(sc)
        tape_sound_slots.append(s_slot)

    parsed_tc = timecode_to_frames(asset.timecode, tb)
    is_df = parsed_tc[1] if parsed_tc is not None else False
    tc_slot = tape_mob.create_timecode_slot(edit_rate=edit_rate, timecode_fps=tb, drop_frame=is_df, length=length_frames)
    if parsed_tc is not None:
        tc_slot.segment.start = parsed_tc[0]

    f.content.mobs.append(tape_mob)

    # 2) File SourceMob with CDCIDescriptor / PCMDescriptor + NetworkLocator
    disk_name = os.path.basename(asset.path) if asset.path else asset.name
    source_mob = f.create.SourceMob()
    source_mob.name = disk_name or asset.name

    descriptors = []
    if asset.has_video:
        cdci = f.create.CDCIDescriptor()
        w = asset.width or 1920
        h = asset.height or 1080
        cdci["ComponentWidth"].value = 8
        cdci["HorizontalSubsampling"].value = 2
        cdci["VerticalSubsampling"].value = 2
        cdci["FrameLayout"].value = "FullFrame"
        cdci["VideoLineMap"].value = [0, 0]
        cdci["ImageAspectRatio"].value = f"{w}/{h}"
        cdci["StoredWidth"].value = w
        cdci["StoredHeight"].value = h
        cdci["SampleRate"].value = edit_rate
        cdci["Length"].value = length_frames
        cdci["ContainerFormat"].value = f.dictionary.lookup_containerdef("AAF")
        if asset.path:
            loc = f.create.NetworkLocator()
            loc["URLString"].value = _path_to_file_url(asset.path)
            cdci["Locator"].append(loc)
        descriptors.append(cdci)

    if asset.has_audio:
        pcm = f.create.PCMDescriptor()
        pcm["SampleRate"].value = sound_rate
        pcm["AudioSamplingRate"].value = sound_rate
        pcm["Channels"].value = num_ch
        pcm["QuantizationBits"].value = asset.audio_depth or 16
        pcm["BlockAlign"].value = num_ch * ((asset.audio_depth or 16) // 8)
        pcm["AverageBPS"].value = int(float(sound_rate)) * num_ch * ((asset.audio_depth or 16) // 8)
        pcm["Length"].value = sound_samples
        pcm["ContainerFormat"].value = f.dictionary.lookup_containerdef("AAF")
        if asset.path:
            loc = f.create.NetworkLocator()
            loc["URLString"].value = _path_to_file_url(asset.path)
            pcm["Locator"].append(loc)
        descriptors.append(pcm)

    if len(descriptors) > 1:
        multi = f.create.MultipleDescriptor()
        multi["Length"].value = length_frames
        multi["SampleRate"].value = edit_rate
        multi["FileDescriptors"].value = descriptors
        if asset.path:
            loc = f.create.NetworkLocator()
            loc["URLString"].value = _path_to_file_url(asset.path)
            multi["Locator"].append(loc)
        source_mob.descriptor = multi
    elif descriptors:
        source_mob.descriptor = descriptors[0]
    else:
        source_mob.descriptor = f.create.ImportDescriptor()

    src_pic_slot = None
    if tape_pic_slot is not None:
        clip = tape_mob.create_source_clip(slot_id=tape_pic_slot.slot_id, media_kind="picture")
        src_pic_slot = source_mob.create_empty_sequence_slot(edit_rate=edit_rate, media_kind="picture")
        src_pic_slot.segment.components.append(clip)

    src_sound_slots = []
    for idx, t_slot in enumerate(tape_sound_slots, start=1):
        clip = tape_mob.create_source_clip(slot_id=t_slot.slot_id, media_kind="sound")
        s_slot = source_mob.create_empty_sequence_slot(edit_rate=edit_rate, media_kind="sound")
        s_slot["PhysicalTrackNumber"].value = idx
        s_slot.segment.components.append(clip)
        src_sound_slots.append(s_slot)

    f.content.mobs.append(source_mob)

    # 3) MasterMob referenced by CompositionMob
    master_mob = f.create.MasterMob()
    master_mob.name = asset.name

    master_pic_slot_id: Optional[int] = None
    if src_pic_slot is not None:
        clip = source_mob.create_source_clip(slot_id=src_pic_slot.slot_id, media_kind="picture")
        m_slot = master_mob.create_empty_sequence_slot(edit_rate=edit_rate, media_kind="picture")
        m_slot.segment.components.append(clip)
        master_pic_slot_id = m_slot.slot_id

    master_sound_slot_ids: List[int] = []
    for idx, s_slot in enumerate(src_sound_slots, start=1):
        clip = source_mob.create_source_clip(slot_id=s_slot.slot_id, media_kind="sound")
        m_slot = master_mob.create_empty_sequence_slot(edit_rate=edit_rate, media_kind="sound")
        m_slot["PhysicalTrackNumber"].value = idx
        m_slot.segment.components.append(clip)
        master_sound_slot_ids.append(m_slot.slot_id)

    f.content.mobs.append(master_mob)
    return master_mob, master_pic_slot_id, master_sound_slot_ids


def _wrap_const_param(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    inner: Any,
    op_spec: Tuple[str, str, str, int, bool],
    param_spec: Tuple[str, str, str],
    val: Any,
    length: int,
) -> Any:
    op_def = reg.op(op_spec, [param_spec])
    p_def = reg.param(param_spec)
    og = f.create.OperationGroup(op_def, length=length)
    cv = f.create.ConstantValue(p_def, val)
    og.parameters.append(cv)
    og.segments.append(inner)
    return og


def _wrap_varying_param(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    inner: Any,
    op_spec: Tuple[str, str, str, int, bool],
    param_spec: Tuple[str, str, str],
    points: List[Tuple[float, float]],
    length: int,
) -> Any:
    op_def = reg.op(op_spec, [param_spec])
    p_def = reg.param(param_spec)
    og = f.create.OperationGroup(op_def, length=length)
    vv = f.create.VaryingValue(p_def, reg.linear_interp)
    for t_norm, v in points:
        t_clamped = max(0.0, min(1.0, float(t_norm)))
        vv.add_keyframe(_to_rational(t_clamped), _to_rational(v), "Proportional")
    og.parameters.append(vv)
    og.segments.append(inner)
    return og


def _normalize_aaf_kf_points(
    raw_points: List[Tuple[int, float]],
    clip_src_start_f: int,
    clip_src_span_f: float,
    fps: float,
) -> List[Tuple[float, float]]:
    """Convert Jianying source-coordinate keyframes (time_offset_us, val) to sorted,
    clamped proportional AAF control points in [0.0, 1.0].
    """
    if not raw_points:
        return []
    span = max(1e-6, float(clip_src_span_f))
    mapped: List[Tuple[float, float]] = []
    for ts_us, val in sorted(raw_points, key=lambda kv: kv[0]):
        src_f = ts_us * fps / 1_000_000.0
        t_norm = (src_f - clip_src_start_f) / span
        mapped.append((t_norm, float(val)))

    def _eval(t: float) -> float:
        if t <= mapped[0][0]:
            return mapped[0][1]
        if t >= mapped[-1][0]:
            return mapped[-1][1]
        for idx in range(len(mapped) - 1):
            t0, v0 = mapped[idx]
            t1, v1 = mapped[idx + 1]
            if t0 <= t <= t1:
                if abs(t1 - t0) < 1e-9:
                    return v1
                return v0 + (v1 - v0) * ((t - t0) / (t1 - t0))
        return mapped[-1][1]

    in_range: List[Tuple[float, float]] = [(t, v) for t, v in mapped if 0.0 <= t <= 1.0]
    if any(t < 0.0 for t, _ in mapped) and (not in_range or in_range[0][0] > 1e-5):
        in_range.insert(0, (0.0, _eval(0.0)))
    if any(t > 1.0 for t, _ in mapped) and (not in_range or in_range[-1][0] < 1.0 - 1e-5):
        in_range.append((1.0, _eval(1.0)))
    if not in_range:
        in_range = [(0.0, _eval(0.0)), (1.0, _eval(1.0))]

    deduped: List[Tuple[float, float]] = []
    for t, v in in_range:
        t_c = max(0.0, min(1.0, t))
        if deduped and abs(deduped[-1][0] - t_c) < 1e-5:
            deduped[-1] = (t_c, v)
        else:
            deduped.append((t_c, v))
    return deduped


def _apply_video_effects_aaf(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    seg: SegmentIR,
    asset: MediaAsset,
    component: Any,
    length_frames: int,
    clip_src_start_f: int,
    clip_src_len_f: int,
    fps: float,
    canvas_w: int,
    canvas_h: int,
    extra_markers: List[MarkerIR],
) -> Any:
    t: ClipTransform = seg.transform
    kfs: ClipKeyframes = seg.keyframes

    # 1) Speed / Reverse (AAF Motion Control SpeedRatio = edit_length / input_length = 1 / speed)
    if not seg.speed.is_normal():
        ratio = AAFRational(max(1, length_frames), max(1, clip_src_len_f))
        if seg.speed.reverse:
            ratio = AAFRational(-max(1, length_frames), max(1, clip_src_len_f))
        component = _wrap_const_param(
            f, reg, component, _OP_SPEED_CONTROL, _PARAM_SPEED_RATIO, ratio, length_frames
        )
        if seg.speed.is_curve:
            extra_markers.append(
                MarkerIR(
                    name=f"Curve Speed ({seg.speed.speed:.2f}x)",
                    comment="Jianying curve speed approximated as constant average speed in AAF.",
                    time_us=seg.target_start_us,
                    duration_us=seg.target_duration_us,
                    color="yellow",
                )
            )

    crop_boost, crop_dx_per_scale, crop_dy_per_scale = _crop_scale_and_offset(t, asset, canvas_w, canvas_h)

    # 2) Crop (standard SMPTE AAF Video Crop)
    if t.has_crop():
        op_def = reg.op(_OP_VIDEO_CROP, [_PARAM_CROP_LEFT, _PARAM_CROP_RIGHT, _PARAM_CROP_TOP, _PARAM_CROP_BOTTOM])
        og = f.create.OperationGroup(op_def, length=length_frames)
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_CROP_LEFT), _to_rational(t.crop_left)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_CROP_RIGHT), _to_rational(t.crop_right)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_CROP_TOP), _to_rational(t.crop_top)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_CROP_BOTTOM), _to_rational(t.crop_bottom)))
        og.segments.append(component)
        component = og

    # 3) Scale (including crop-then-fit boost)
    has_scale = (
        abs(t.scale_x * crop_boost - 1.0) > 1e-4
        or abs(t.scale_y * crop_boost - 1.0) > 1e-4
        or bool(kfs.scale_x)
        or bool(kfs.scale_y)
    )
    if has_scale:
        op_def = reg.op(_OP_VIDEO_SCALE, [_PARAM_SCALE_X, _PARAM_SCALE_Y])
        og = f.create.OperationGroup(op_def, length=length_frames)
        if kfs.scale_x:
            pts_x = _normalize_aaf_kf_points(
                [(p.time_offset_us, p.value * crop_boost) for p in kfs.scale_x],
                clip_src_start_f,
                clip_src_len_f,
                fps,
            )
            vv_x = f.create.VaryingValue(reg.param(_PARAM_SCALE_X), reg.linear_interp)
            for t_n, v in pts_x:
                vv_x.add_keyframe(_to_rational(t_n), _to_rational(v), "Proportional")
            og.parameters.append(vv_x)
        else:
            og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_SCALE_X), _to_rational(t.scale_x * crop_boost)))

        sy_list = kfs.scale_y or kfs.scale_x
        if sy_list:
            pts_y = _normalize_aaf_kf_points(
                [(p.time_offset_us, p.value * crop_boost) for p in sy_list],
                clip_src_start_f,
                clip_src_len_f,
                fps,
            )
            vv_y = f.create.VaryingValue(reg.param(_PARAM_SCALE_Y), reg.linear_interp)
            for t_n, v in pts_y:
                vv_y.add_keyframe(_to_rational(t_n), _to_rational(v), "Proportional")
            og.parameters.append(vv_y)
        else:
            og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_SCALE_Y), _to_rational(t.scale_y * crop_boost)))
        og.segments.append(component)
        component = og

    # 4) Position (Jianying half-canvas normalized offset + crop recentering compensation)
    has_pos = (
        abs(t.pos_x) > 1e-4
        or abs(t.pos_y) > 1e-4
        or abs(crop_dx_per_scale) > 1e-5
        or abs(crop_dy_per_scale) > 1e-5
        or bool(kfs.pos_x)
        or bool(kfs.pos_y)
    )
    if has_pos:
        op_def = reg.op(_OP_VIDEO_POS, [_PARAM_POS_X, _PARAM_POS_Y])
        og = f.create.OperationGroup(op_def, length=length_frames)
        if kfs.pos_x or (abs(crop_dx_per_scale) > 1e-5 and kfs.scale_x):
            times = sorted({p.time_offset_us for p in kfs.pos_x} | ({p.time_offset_us for p in kfs.scale_x} if abs(crop_dx_per_scale) > 1e-5 else set()))
            px_map = {p.time_offset_us: p.value for p in kfs.pos_x}
            sx_map = {p.time_offset_us: p.value for p in kfs.scale_x}
            cx, cs = t.pos_x, t.scale_x
            raw_x: List[Tuple[int, float]] = []
            for ts in times:
                if ts in px_map:
                    cx = px_map[ts]
                if ts in sx_map:
                    cs = sx_map[ts]
                raw_x.append((ts, cx * 0.5 + crop_dx_per_scale * cs * crop_boost))
            pts_x = _normalize_aaf_kf_points(raw_x, clip_src_start_f, clip_src_len_f, fps)
            vv_x = f.create.VaryingValue(reg.param(_PARAM_POS_X), reg.linear_interp)
            for t_n, v in pts_x:
                vv_x.add_keyframe(_to_rational(t_n), _to_rational(v), "Proportional")
            og.parameters.append(vv_x)
        else:
            og.parameters.append(
                f.create.ConstantValue(
                    reg.param(_PARAM_POS_X),
                    _to_rational(t.pos_x * 0.5 + crop_dx_per_scale * t.scale_x * crop_boost),
                )
            )

        if kfs.pos_y or (abs(crop_dy_per_scale) > 1e-5 and kfs.scale_x):
            times = sorted({p.time_offset_us for p in kfs.pos_y} | ({p.time_offset_us for p in kfs.scale_x} if abs(crop_dy_per_scale) > 1e-5 else set()))
            py_map = {p.time_offset_us: p.value for p in kfs.pos_y}
            sx_map = {p.time_offset_us: p.value for p in kfs.scale_x}
            cy, cs = t.pos_y, t.scale_x
            raw_y: List[Tuple[int, float]] = []
            for ts in times:
                if ts in py_map:
                    cy = py_map[ts]
                if ts in sx_map:
                    cs = sx_map[ts]
                raw_y.append((ts, -cy * 0.5 + crop_dy_per_scale * cs * crop_boost))
            pts_y = _normalize_aaf_kf_points(raw_y, clip_src_start_f, clip_src_len_f, fps)
            vv_y = f.create.VaryingValue(reg.param(_PARAM_POS_Y), reg.linear_interp)
            for t_n, v in pts_y:
                vv_y.add_keyframe(_to_rational(t_n), _to_rational(v), "Proportional")
            og.parameters.append(vv_y)
        else:
            og.parameters.append(
                f.create.ConstantValue(
                    reg.param(_PARAM_POS_Y),
                    _to_rational(-t.pos_y * 0.5 + crop_dy_per_scale * t.scale_x * crop_boost),
                )
            )
        og.segments.append(component)
        component = og

    # 5) Rotation
    has_rot = abs(t.rotation) > 1e-4 or bool(kfs.rotation)
    if has_rot:
        if kfs.rotation:
            pts = _normalize_aaf_kf_points(
                [(p.time_offset_us, p.value) for p in kfs.rotation],
                clip_src_start_f,
                clip_src_len_f,
                fps,
            )
            component = _wrap_varying_param(f, reg, component, _OP_VIDEO_ROTATE, _PARAM_ROTATION, pts, length_frames)
        else:
            component = _wrap_const_param(
                f, reg, component, _OP_VIDEO_ROTATE, _PARAM_ROTATION, _to_rational(t.rotation), length_frames
            )

    # 6) Opacity
    has_alpha = abs(t.alpha - 1.0) > 1e-4 or bool(kfs.alpha)
    if has_alpha:
        if kfs.alpha:
            pts = _normalize_aaf_kf_points(
                [(p.time_offset_us, max(0.0, min(1.0, p.value))) for p in kfs.alpha],
                clip_src_start_f,
                clip_src_len_f,
                fps,
            )
            component = _wrap_varying_param(f, reg, component, _OP_VIDEO_OPACITY, _PARAM_OPACITY, pts, length_frames)
        else:
            component = _wrap_const_param(
                f, reg, component, _OP_VIDEO_OPACITY, _PARAM_OPACITY, _to_rational(max(0.0, min(1.0, t.alpha))), length_frames
            )

    # 7) Emit descriptive timeline markers for AAF-protocol-limited compositing/matte items
    if t.composite_mode:
        extra_markers.append(
            MarkerIR(
                name=f"Blend Mode: {t.composite_mode}",
                comment=f"Clip '{asset.name}' used black-key/blend in Jianying; set Composite Mode to '{t.composite_mode}' in NLE.",
                time_us=seg.target_start_us,
                duration_us=seg.target_duration_us,
                color="cyan",
            )
        )
    if _solid_generator_rgb(asset) is not None:
        extra_markers.append(
            MarkerIR(
                name=f"Solid Matte: {asset.name}",
                comment=f"Built-in Jianying matte '{asset.name}' (offline placeholder in AAF to avoid false conform).",
                time_us=seg.target_start_us,
                duration_us=seg.target_duration_us,
                color="yellow",
            )
        )

    return component


def _apply_audio_effects_aaf(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    seg: SegmentIR,
    component: Any,
    length_frames: int,
    clip_src_start_f: int,
    clip_src_len_f: int,
    fps: float,
) -> Any:
    dur_us = max(1, seg.target_duration_us)
    fade: Optional[AudioFadeIR] = seg.audio_fade
    kfs = seg.keyframes.volume
    vol = 0.0 if seg.mute else max(0.0, seg.volume)

    if kfs:
        pts = _normalize_aaf_kf_points(
            [(p.time_offset_us, max(0.0, p.value)) for p in kfs],
            clip_src_start_f,
            clip_src_len_f,
            fps,
        )
        return _wrap_varying_param(f, reg, component, _OP_MONO_AUDIO_GAIN, _PARAM_AMPLITUDE, pts, length_frames)

    if fade is not None and (fade.fade_in_us > 0 or fade.fade_out_us > 0):
        pts: List[Tuple[float, float]] = []
        in_frac = min(1.0, max(0.0, fade.fade_in_us / dur_us))
        out_frac = min(1.0, max(0.0, fade.fade_out_us / dur_us))
        if in_frac > 0:
            pts.append((0.0, 0.0))
            pts.append((in_frac, vol))
        else:
            pts.append((0.0, vol))
        if out_frac > 0:
            out_start = max(in_frac, 1.0 - out_frac)
            if out_start > pts[-1][0]:
                pts.append((out_start, vol))
            pts.append((1.0, 0.0))
        return _wrap_varying_param(f, reg, component, _OP_MONO_AUDIO_GAIN, _PARAM_AMPLITUDE, pts, length_frames)

    if abs(vol - 1.0) > 1e-4 or seg.mute:
        return _wrap_const_param(
            f, reg, component, _OP_MONO_AUDIO_GAIN, _PARAM_AMPLITUDE, _to_rational(vol), length_frames
        )
    return component


def _make_aaf_transition(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    trans: Optional[TransitionIR],
    d_left: int,
    d_right: int,
    is_audio: bool,
    extra_markers: List[MarkerIR],
    cut_us: int,
) -> Any:
    total = d_left + d_right
    if is_audio:
        op_def = reg.op(_OP_MONO_AUDIO_DISSOLVE, [_PARAM_LEVEL])
        og = f.create.OperationGroup(op_def, length=total)
        vv = f.create.VaryingValue(reg.param(_PARAM_LEVEL), reg.linear_interp)
        vv.add_keyframe(_to_rational(0.0), _to_rational(0.0), "Proportional")
        vv.add_keyframe(_to_rational(1.0), _to_rational(1.0), "Proportional")
        og.parameters.append(vv)
        tr = f.create.Transition(media_kind="sound", length=total)
        tr.cutpoint = d_left
        tr["OperationGroup"].value = og
        return tr

    assert trans is not None
    nl = trans.name.strip().lower()
    if any(k in nl for k in ("闪黑", "黑场", "dip to black", "fade to black")):
        op_def = reg.op(
            _OP_DIP_TO_COLOR,
            [_PARAM_AFX_BORDER_H, _PARAM_AFX_BORDER_S, _PARAM_AFX_BORDER_L, _PARAM_AFX_OPACITY],
        )
        og = f.create.OperationGroup(op_def, length=total)
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_AFX_BORDER_H), AAFRational(0, 1)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_AFX_BORDER_S), AAFRational(0, 1)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_AFX_BORDER_L), AAFRational(0, 1)))
        vv = f.create.VaryingValue(reg.param(_PARAM_AFX_OPACITY), reg.linear_interp)
        vv.add_keyframe(AAFRational(0, 1), AAFRational(0, 1), "Proportional")
        vv.add_keyframe(AAFRational(1, 1), AAFRational(100, 1), "Proportional")
        og.parameters.append(vv)
    elif any(k in nl for k in ("闪白", "白场", "白闪", "光闪", "炫光", "泛白", "dip to white", "fade to white")):
        op_def = reg.op(
            _OP_DIP_TO_COLOR,
            [_PARAM_AFX_BORDER_H, _PARAM_AFX_BORDER_S, _PARAM_AFX_BORDER_L, _PARAM_AFX_OPACITY],
        )
        og = f.create.OperationGroup(op_def, length=total)
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_AFX_BORDER_H), AAFRational(0, 1)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_AFX_BORDER_S), AAFRational(0, 1)))
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_AFX_BORDER_L), AAFRational(255, 1)))
        vv = f.create.VaryingValue(reg.param(_PARAM_AFX_OPACITY), reg.linear_interp)
        vv.add_keyframe(AAFRational(0, 1), AAFRational(0, 1), "Proportional")
        vv.add_keyframe(AAFRational(1, 1), AAFRational(100, 1), "Proportional")
        og.parameters.append(vv)
        extra_markers.append(
            MarkerIR(
                name=f"Dip to White ({trans.name})",
                comment=(
                    f"Jianying transition '{trans.name}' exported as Avid Dip To Color (L=255 white). "
                    "DaVinci Resolve's AAF importer defaults Dip color to black — change color swatch to White if needed."
                ),
                time_us=cut_us,
                duration_us=trans.duration_us,
                color="cream",
            )
        )
    elif any(k in nl for k in ("擦除", "划像", "wipe")):
        op_def = reg.op(_OP_SMPTE_WIPE, [_PARAM_LEVEL, _PARAM_SMPTE_WIPE])
        og = f.create.OperationGroup(op_def, length=total)
        vv = f.create.VaryingValue(reg.param(_PARAM_LEVEL), reg.linear_interp)
        vv.add_keyframe(_to_rational(0.0), _to_rational(0.0), "Proportional")
        vv.add_keyframe(_to_rational(1.0), _to_rational(1.0), "Proportional")
        og.parameters.append(vv)
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_SMPTE_WIPE), 1))
    else:
        is_known = any(k in nl for k in ("叠化", "溶解", "混合", "cross dissolve", "dissolve", "mix"))
        if not is_known:
            extra_markers.append(
                MarkerIR(
                    name=f"Jianying Transition: {trans.name}",
                    comment=f"Original transition '{trans.name}' mapped to Avid Video Dissolve in AAF.",
                    time_us=cut_us,
                    duration_us=trans.duration_us,
                    color="purple",
                )
            )
        op_def = reg.op(_OP_VIDEO_DISSOLVE, [_PARAM_AFX_OPACITY])
        og = f.create.OperationGroup(op_def, length=total)
        vv = f.create.VaryingValue(reg.param(_PARAM_AFX_OPACITY), reg.linear_interp)
        vv.add_keyframe(AAFRational(0, 1), AAFRational(0, 1), "Proportional")
        vv.add_keyframe(AAFRational(1, 1), AAFRational(100, 1), "Proportional")
        og.parameters.append(vv)

    tr = f.create.Transition(media_kind="picture", length=total)
    tr.cutpoint = d_left
    tr["OperationGroup"].value = og
    return tr


def _make_gap_component(f: aaf2.file.AAFFile, media_kind: str, length: int, *, use_scope_ref: bool) -> Any:
    if use_scope_ref and media_kind == "picture":
        sr = f.create.ScopeReference(media_kind="picture", length=length)
        sr["RelativeScope"].value = 0
        sr["RelativeSlot"].value = 1
        return sr
    return f.create.Filler(media_kind=media_kind, length=length)


def _populate_sequence_from_segments(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    sequence: Any,
    segments: List[SegmentIR],
    timeline: TimelineIR,
    master_mobs: Dict[str, Tuple[Any, Optional[int], List[int]]],
    media_kind: str,
    audio_channel_index: int,
    extra_markers: List[MarkerIR],
    *,
    use_scope_ref_gaps: bool = False,
) -> None:
    """Populate an AAF Sequence with contiguous Filler/ScopeReference + SourceClip/OperationGroup + Transition."""
    fps = timeline.fps
    if not segments:
        total_f = max(1, us_to_frames(timeline.duration_us, fps))
        sequence.components.append(_make_gap_component(f, media_kind, total_f, use_scope_ref=use_scope_ref_gaps))
        sequence.length = total_f
        return

    # Pre-quantize frames and compute transition handles
    items: List[Dict[str, Any]] = []
    for seg in segments:
        asset = timeline.media[seg.media_key]
        sf = us_to_frames(seg.target_start_us, fps)
        ef = us_to_frames(seg.target_start_us + seg.target_duration_us, fps)
        if ef <= sf:
            ef = sf + 1
        in_f = max(0, us_to_frames(seg.source_start_us, fps))
        dur_f = ef - sf
        src_dur_f = dur_f if seg.speed.is_normal() else max(1, us_to_frames(seg.source_duration_us, fps))
        out_f = in_f + src_dur_f
        items.append(
            {
                "seg": seg,
                "asset": asset,
                "start": sf,
                "end": ef,
                "in": in_f,
                "out": out_f,
                "ext_right": 0,
                "ext_left": 0,
                "trans_after": None,
            }
        )

    # Snap 1-frame rounding jitter between adjacent clips
    for i in range(len(items) - 1):
        cur, nxt = items[i], items[i + 1]
        if abs(cur["end"] - nxt["start"]) == 1:
            gap_us = abs(nxt["seg"].target_start_us - (cur["seg"].target_start_us + cur["seg"].target_duration_us))
            if gap_us <= 5000:
                nxt["start"] = cur["end"]
                if nxt["seg"].speed.is_normal():
                    nxt["end"] = nxt["start"] + (nxt["out"] - nxt["in"])

    # Resolve transitions & handles
    for i in range(len(items) - 1):
        cur, nxt = items[i], items[i + 1]
        trans: Optional[TransitionIR] = cur["seg"].outgoing_transition
        if trans is None or abs(cur["end"] - nxt["start"]) > 1:
            continue

        desired = max(2, us_to_frames(trans.duration_us, fps))
        cur_asset: MediaAsset = cur["asset"]
        nxt_asset: MediaAsset = nxt["asset"]
        tail_h = (cur_asset.duration_frames - cur["out"]) if (cur_asset.duration_frames > 0 and cur_asset.media_type != "photo") else desired
        tail_h = max(0, tail_h)
        head_h = max(0, nxt["in"] if nxt_asset.media_type != "photo" else desired)

        hl = desired // 2
        hr = desired - hl
        if head_h >= hl and tail_h >= hr:
            d_left, d_right = hl, hr
        elif tail_h >= desired and head_h == 0:
            d_left, d_right = 0, desired
        elif head_h >= desired and tail_h == 0:
            d_left, d_right = desired, 0
        else:
            d_left, d_right = min(hl, head_h), min(hr, tail_h)

        if d_left + d_right < 2:
            if media_kind == "picture":
                extra_markers.append(
                    MarkerIR(
                        name=f"Skipped Transition: {trans.name}",
                        comment="Insufficient source media handles for transition in AAF.",
                        time_us=cur["seg"].target_start_us + cur["seg"].target_duration_us,
                        color="red",
                    )
                )
            continue

        cur["ext_right"] = d_right
        nxt["ext_left"] = d_left
        cur["trans_after"] = (d_left, d_right, trans)

    cursor = 0
    for i, item in enumerate(items):
        seg: SegmentIR = item["seg"]
        asset: MediaAsset = item["asset"]
        clip_start_tl = item["start"] - item["ext_left"]
        if clip_start_tl > cursor:
            sequence.components.append(
                _make_gap_component(f, media_kind, clip_start_tl - cursor, use_scope_ref=use_scope_ref_gaps)
            )
            cursor = clip_start_tl

        clip_len = (item["end"] - item["start"]) + item["ext_left"] + item["ext_right"]
        spd = max(0.01, abs(seg.speed.speed)) if not seg.speed.is_normal() else 1.0
        ext_left_src = int(round(item["ext_left"] * spd))
        ext_right_src = int(round(item["ext_right"] * spd))
        clip_src_start = max(0, item["in"] - ext_left_src)
        clip_src_len = clip_len if seg.speed.is_normal() else max(1, (item["out"] - item["in"]) + ext_left_src + ext_right_src)

        mmob, pic_slot_id, sound_slot_ids = master_mobs[seg.media_key]
        if media_kind == "picture":
            slot_id = pic_slot_id or 1
        else:
            ch_idx = min(audio_channel_index, len(sound_slot_ids) - 1) if sound_slot_ids else 0
            slot_id = sound_slot_ids[ch_idx] if sound_slot_ids else 1

        # In SMPTE AAF / DaVinci Resolve Motion Control, the outer OperationGroup has
        # length == edit length (clip_len) and SpeedRatio = clip_len / clip_src_len (1/speed),
        # while the inner SourceClip MUST carry the source span (clip_src_len) so Resolve's
        # retime curve spans [start, start + clip_src_len] over clip_len edit frames.
        sc_len = clip_src_len if (media_kind == "picture" and not seg.speed.is_normal()) else clip_len
        sc = mmob.create_source_clip(slot_id=slot_id, start=clip_src_start, length=sc_len, media_kind=media_kind)
        if media_kind == "picture":
            comp = _apply_video_effects_aaf(
                f,
                reg,
                seg,
                asset,
                sc,
                clip_len,
                clip_src_start,
                clip_src_len,
                fps,
                timeline.width,
                timeline.height,
                extra_markers,
            )
        else:
            comp = _apply_audio_effects_aaf(f, reg, seg, sc, clip_len, clip_src_start, clip_src_len, fps)

        sequence.components.append(comp)
        cursor += clip_len

        if item["trans_after"] is not None:
            d_left, d_right, tr_obj = item["trans_after"]
            aaf_tr = _make_aaf_transition(
                f,
                reg,
                tr_obj,
                d_left,
                d_right,
                is_audio=(media_kind == "sound"),
                extra_markers=extra_markers,
                cut_us=seg.target_start_us + seg.target_duration_us,
            )
            sequence.components.append(aaf_tr)
            cursor -= (d_left + d_right)

    total_f = max(cursor, us_to_frames(timeline.duration_us, fps))
    if total_f > cursor:
        sequence.components.append(
            _make_gap_component(f, media_kind, total_f - cursor, use_scope_ref=use_scope_ref_gaps)
        )
    sequence.length = total_f


def export_aaf(timeline: TimelineIR, output_path: Path) -> Path:
    """Export TimelineIR as an AAF file compatible with Avid Media Composer, DaVinci Resolve, and Premiere Pro."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    seq_rate = _aaf_rate(timeline.fps, timeline.ntsc)
    tb, _ = classify_fps(timeline.fps)
    total_frames = max(1, us_to_frames(timeline.duration_us, timeline.fps))
    extra_markers: List[MarkerIR] = [
        MarkerIR(
            name=m.name,
            comment=m.comment.replace("in FCP7 XML", "in AAF") if m.comment else m.comment,
            time_us=m.time_us,
            duration_us=m.duration_us,
            color=m.color,
        )
        for m in timeline.markers
    ]

    with aaf2.open(str(output_path), "w") as f:
        reg = _DefRegistry(f)

        # Create MasterMobs for each unique media asset
        master_mobs: Dict[str, Tuple[Any, Optional[int], List[int]]] = {}
        for mob_idx, (key, asset) in enumerate(timeline.media.items(), start=1):
            master_mobs[key] = _create_linked_master_mob(f, asset, timeline.fps, timeline.ntsc, mob_index=mob_idx)

        comp = f.create.CompositionMob(timeline.name)
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)

        # Timecode track (01:00:00:00)
        tc_slot = comp.create_timeline_slot(edit_rate=seq_rate)
        tc_slot["PhysicalTrackNumber"].value = 1
        tc_seg = f.create.Timecode(fps=tb, drop=False, length=total_frames)
        tc_seg.start = tb * 3600
        tc_slot.segment = tc_seg

        video_tracks = [t for t in timeline.tracks if t.track_type == "video"]
        audio_tracks = [t for t in timeline.tracks if t.track_type == "audio"]

        # 1) Video tracks: wrap multiple video tracks inside a single Picture slot's NestedScope
        #    (matching Resolve & Avid native AAF so multi-track AAF never pops up "Choose a source timeline").
        if len(video_tracks) == 1:
            slot = comp.create_picture_slot(edit_rate=seq_rate)
            slot["PhysicalTrackNumber"].value = 1
            slot.name = video_tracks[0].name or "V1"
            _populate_sequence_from_segments(
                f, reg, slot.segment, video_tracks[0].segments, timeline, master_mobs, "picture", 0, extra_markers
            )
        elif len(video_tracks) > 1:
            pic_slot = comp.create_timeline_slot(edit_rate=seq_rate)
            pic_slot["PhysicalTrackNumber"].value = 1
            ns = f.create.NestedScope(media_kind="picture")
            max_len = total_frames
            for v_idx, vtrack in enumerate(video_tracks, start=1):
                sub_seq = f.create.Sequence(media_kind="picture")
                _populate_sequence_from_segments(
                    f,
                    reg,
                    sub_seq,
                    vtrack.segments,
                    timeline,
                    master_mobs,
                    "picture",
                    0,
                    extra_markers,
                    use_scope_ref_gaps=(v_idx > 1),
                )
                max_len = max(max_len, sub_seq.length)
                ns.slots.append(sub_seq)
            ns.length = max_len
            pic_slot.segment = ns

        # 2) Embedded video audio slots
        a_slot_counter = 0
        for v_idx, vtrack in enumerate(video_tracks, start=1):
            emb_segs = [s for s in vtrack.segments if s.has_embedded_audio]
            if not emb_segs:
                continue
            max_ch = max((min(2, max(1, timeline.media[s.media_key].audio_channels)) for s in emb_segs), default=2)
            for ch in range(max_ch):
                a_slot_counter += 1
                slot = comp.create_sound_slot(edit_rate=seq_rate)
                slot["PhysicalTrackNumber"].value = a_slot_counter
                slot.name = f"A{a_slot_counter}"
                _populate_sequence_from_segments(
                    f, reg, slot.segment, emb_segs, timeline, master_mobs, "sound", ch, extra_markers
                )

        # 3) Independent audio tracks
        for atrack in audio_tracks:
            max_ch = max((min(2, max(1, timeline.media[s.media_key].audio_channels)) for s in atrack.segments), default=2)
            for ch in range(max_ch):
                a_slot_counter += 1
                slot = comp.create_sound_slot(edit_rate=seq_rate)
                slot["PhysicalTrackNumber"].value = a_slot_counter
                slot.name = atrack.name or f"A{a_slot_counter}"
                _populate_sequence_from_segments(
                    f, reg, slot.segment, atrack.segments, timeline, master_mobs, "sound", ch, extra_markers
                )

        # 4) Timeline markers as EventMobSlot
        if extra_markers:
            ev_slot = f.create.EventMobSlot()
            ev_slot.slot_id = len(comp.slots) + 1
            ev_slot.name = "Markers"
            ev_slot.edit_rate = seq_rate
            ev_seq = f.create.Sequence(media_kind="DescriptiveMetadata")
            ev_seq.length = total_frames
            for m in extra_markers:
                cm = f.create.CommentMarker()
                cm["Position"].value = max(0, us_to_frames(m.time_us, timeline.fps))
                cm["Comment"].value = f"{m.name}: {m.comment}" if m.comment else m.name
                ev_seq.components.append(cm)
            ev_slot.segment = ev_seq
            comp.slots.append(ev_slot)

        f.save()

    return output_path
