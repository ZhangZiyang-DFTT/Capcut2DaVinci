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
from .fcp7_xml import us_to_frames


# Standard AAF AUIDs from aaf2.model.datadefs
_INTERP_LINEAR = "5b6c85a4-0ede-11d3-80a9-006008143e6f"

_PARAM_LEVEL = ("e4962320-2267-11d3-8a4c-0050040ef7d2", "Level", "Rational")
_PARAM_SPEED_RATIO = ("72559a80-24d7-11d3-8a50-0050040ef7d2", "SpeedRatio", "Rational")
_PARAM_POS_X = ("c573a510-071a-454f-b617-ad6ae69054c2", "PositionOffsetX", "Rational")
_PARAM_POS_Y = ("82e27478-1336-4ea3-bcb9-6b8f17864c42", "PositionOffsetY", "Rational")
_PARAM_SCALE_X = ("8d568129-847e-11d5-935a-50f857c10000", "ScaleX", "Rational")
_PARAM_SCALE_Y = ("8d56812a-847e-11d5-935a-50f857c10000", "ScaleY", "Rational")
_PARAM_ROTATION = ("062cfbd8-f4b1-4a50-b944-f39e2fc73c17", "Rotation", "Rational")
_PARAM_OPACITY = ("cb7c0ec4-f45f-4ee6-aef0-c63ddb134924", "OpacityLevel", "Rational")
_PARAM_AMPLITUDE = ("e4962321-2267-11d3-8a4c-0050040ef7d2", "Amplitude", "Rational")
_PARAM_SMPTE_WIPE = ("e4962323-2267-11d3-8a4c-0050040ef7d2", "SMPTEWipeNumber", "Int32")

_OP_VIDEO_DISSOLVE = ("0c3bea40-fc05-11d2-8a29-0050040ef7d2", "Video Dissolve", "picture", 2, False)
_OP_SMPTE_WIPE = ("0c3bea44-fc05-11d2-8a29-0050040ef7d2", "SMPTE Video Wipe", "picture", 2, False)
_OP_FADE_TO_BLACK = ("0c3bea43-fc05-11d2-8a29-0050040ef7d2", "Video Fade To Black", "picture", 2, False)
_OP_MONO_AUDIO_DISSOLVE = ("0c3bea41-fc05-11d2-8a29-0050040ef7d2", "Mono Audio Dissolve", "sound", 2, False)
_OP_SPEED_CONTROL = ("9d2ea890-0968-11d3-8a38-0050040ef7d2", "Motion Control", "picture", 1, True)
_OP_VIDEO_SCALE = ("2e0a119d-e6f7-4bee-b5dc-6dd42988687e", "Video Scale", "picture", 1, False)
_OP_VIDEO_POS = ("86f5711e-ee72-450c-a118-17cf3b175dff", "Video Position", "picture", 1, False)
_OP_VIDEO_ROTATE = ("f2ca330d-8d45-4db4-b1b5-136ab055586f", "Video Rotate", "picture", 1, False)
_OP_VIDEO_OPACITY = ("9bb90dfd-2aad-49af-b09c-8ba6cd5281d1", "Video Opacity", "picture", 1, False)
_OP_MONO_AUDIO_GAIN = ("9d2ea894-0968-11d3-8a38-0050040ef7d2", "Mono Audio Gain", "sound", 1, False)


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
    tape_mob.name = asset.reel_name or Path(asset.path or asset.name).stem or asset.name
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


def _apply_video_effects_aaf(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    seg: SegmentIR,
    component: Any,
    length_frames: int,
    fps: float,
) -> Any:
    t: ClipTransform = seg.transform
    kfs: ClipKeyframes = seg.keyframes
    dur_us = max(1, seg.target_duration_us)

    # 1) Speed / Reverse
    if not seg.speed.is_normal():
        ratio = -abs(seg.speed.speed) if seg.speed.reverse else seg.speed.speed
        component = _wrap_const_param(
            f, reg, component, _OP_SPEED_CONTROL, _PARAM_SPEED_RATIO, _to_rational(ratio), length_frames
        )

    # 2) Scale
    has_scale = abs(t.scale_x - 1.0) > 1e-4 or abs(t.scale_y - 1.0) > 1e-4 or bool(kfs.scale_x) or bool(kfs.scale_y)
    if has_scale:
        op_def = reg.op(_OP_VIDEO_SCALE, [_PARAM_SCALE_X, _PARAM_SCALE_Y])
        og = f.create.OperationGroup(op_def, length=length_frames)
        if kfs.scale_x:
            vv_x = f.create.VaryingValue(reg.param(_PARAM_SCALE_X), reg.linear_interp)
            for p in kfs.scale_x:
                vv_x.add_keyframe(_to_rational(max(0.0, min(1.0, p.time_offset_us / dur_us))), _to_rational(p.value), "Proportional")
            og.parameters.append(vv_x)
        else:
            og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_SCALE_X), _to_rational(t.scale_x)))

        sy_list = kfs.scale_y or kfs.scale_x
        if sy_list:
            vv_y = f.create.VaryingValue(reg.param(_PARAM_SCALE_Y), reg.linear_interp)
            for p in sy_list:
                vv_y.add_keyframe(_to_rational(max(0.0, min(1.0, p.time_offset_us / dur_us))), _to_rational(p.value), "Proportional")
            og.parameters.append(vv_y)
        else:
            og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_SCALE_Y), _to_rational(t.scale_y)))
        og.segments.append(component)
        component = og

    # 3) Position (Jianying half-canvas normalized offset)
    has_pos = abs(t.pos_x) > 1e-4 or abs(t.pos_y) > 1e-4 or bool(kfs.pos_x) or bool(kfs.pos_y)
    if has_pos:
        op_def = reg.op(_OP_VIDEO_POS, [_PARAM_POS_X, _PARAM_POS_Y])
        og = f.create.OperationGroup(op_def, length=length_frames)
        if kfs.pos_x:
            vv_x = f.create.VaryingValue(reg.param(_PARAM_POS_X), reg.linear_interp)
            for p in kfs.pos_x:
                vv_x.add_keyframe(_to_rational(max(0.0, min(1.0, p.time_offset_us / dur_us))), _to_rational(p.value * 0.5), "Proportional")
            og.parameters.append(vv_x)
        else:
            og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_POS_X), _to_rational(t.pos_x * 0.5)))

        if kfs.pos_y:
            vv_y = f.create.VaryingValue(reg.param(_PARAM_POS_Y), reg.linear_interp)
            for p in kfs.pos_y:
                vv_y.add_keyframe(_to_rational(max(0.0, min(1.0, p.time_offset_us / dur_us))), _to_rational(-p.value * 0.5), "Proportional")
            og.parameters.append(vv_y)
        else:
            og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_POS_Y), _to_rational(-t.pos_y * 0.5)))
        og.segments.append(component)
        component = og

    # 4) Rotation
    has_rot = abs(t.rotation) > 1e-4 or bool(kfs.rotation)
    if has_rot:
        if kfs.rotation:
            pts = [(p.time_offset_us / dur_us, p.value) for p in kfs.rotation]
            component = _wrap_varying_param(f, reg, component, _OP_VIDEO_ROTATE, _PARAM_ROTATION, pts, length_frames)
        else:
            component = _wrap_const_param(
                f, reg, component, _OP_VIDEO_ROTATE, _PARAM_ROTATION, _to_rational(t.rotation), length_frames
            )

    # 5) Opacity
    has_alpha = abs(t.alpha - 1.0) > 1e-4 or bool(kfs.alpha)
    if has_alpha:
        if kfs.alpha:
            pts = [(p.time_offset_us / dur_us, max(0.0, min(1.0, p.value))) for p in kfs.alpha]
            component = _wrap_varying_param(f, reg, component, _OP_VIDEO_OPACITY, _PARAM_OPACITY, pts, length_frames)
        else:
            component = _wrap_const_param(
                f, reg, component, _OP_VIDEO_OPACITY, _PARAM_OPACITY, _to_rational(max(0.0, min(1.0, t.alpha))), length_frames
            )

    return component


def _apply_audio_effects_aaf(
    f: aaf2.file.AAFFile,
    reg: _DefRegistry,
    seg: SegmentIR,
    component: Any,
    length_frames: int,
) -> Any:
    dur_us = max(1, seg.target_duration_us)
    fade: Optional[AudioFadeIR] = seg.audio_fade
    kfs = seg.keyframes.volume
    vol = 0.0 if seg.mute else max(0.0, seg.volume)

    if kfs:
        pts = [(p.time_offset_us / dur_us, max(0.0, p.value)) for p in kfs]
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
        op_def = reg.op(_OP_FADE_TO_BLACK, [_PARAM_LEVEL])
    elif any(k in nl for k in ("擦除", "划像", "wipe")):
        op_def = reg.op(_OP_SMPTE_WIPE, [_PARAM_LEVEL, _PARAM_SMPTE_WIPE])
    else:
        is_known = any(k in nl for k in ("叠化", "溶解", "混合", "cross dissolve", "dissolve", "mix"))
        if not is_known:
            extra_markers.append(
                MarkerIR(
                    name=f"Jianying Transition: {trans.name}",
                    comment=f"Original transition '{trans.name}' mapped to Video Dissolve in AAF.",
                    time_us=cut_us,
                    duration_us=trans.duration_us,
                    color="purple",
                )
            )
        op_def = reg.op(_OP_VIDEO_DISSOLVE, [_PARAM_LEVEL])

    og = f.create.OperationGroup(op_def, length=total)
    vv = f.create.VaryingValue(reg.param(_PARAM_LEVEL), reg.linear_interp)
    vv.add_keyframe(_to_rational(0.0), _to_rational(0.0), "Proportional")
    vv.add_keyframe(_to_rational(1.0), _to_rational(1.0), "Proportional")
    og.parameters.append(vv)

    if op_def.auid == _OP_SMPTE_WIPE[0]:
        og.parameters.append(f.create.ConstantValue(reg.param(_PARAM_SMPTE_WIPE), 1))

    tr = f.create.Transition(media_kind="picture", length=total)
    tr.cutpoint = d_left
    tr["OperationGroup"].value = og
    return tr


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
) -> None:
    """Populate an AAF Sequence with contiguous Filler + SourceClip/OperationGroup + Transition."""
    fps = timeline.fps
    if not segments:
        total_f = max(1, us_to_frames(timeline.duration_us, fps))
        sequence.components.append(f.create.Filler(media_kind=media_kind, length=total_f))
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
            sequence.components.append(f.create.Filler(media_kind=media_kind, length=clip_start_tl - cursor))
            cursor = clip_start_tl

        clip_len = (item["end"] - item["start"]) + item["ext_left"] + item["ext_right"]
        clip_src_start = max(0, item["in"] - item["ext_left"])

        mmob, pic_slot_id, sound_slot_ids = master_mobs[seg.media_key]
        if media_kind == "picture":
            slot_id = pic_slot_id or 1
        else:
            ch_idx = min(audio_channel_index, len(sound_slot_ids) - 1) if sound_slot_ids else 0
            slot_id = sound_slot_ids[ch_idx] if sound_slot_ids else 1

        sc = mmob.create_source_clip(slot_id=slot_id, start=clip_src_start, length=clip_len, media_kind=media_kind)
        if media_kind == "picture":
            comp = _apply_video_effects_aaf(f, reg, seg, sc, clip_len, fps)
        else:
            comp = _apply_audio_effects_aaf(f, reg, seg, sc, clip_len)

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
        sequence.components.append(f.create.Filler(media_kind=media_kind, length=total_f - cursor))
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
    extra_markers: List[MarkerIR] = list(timeline.markers)

    with aaf2.open(str(output_path), "w") as f:
        reg = _DefRegistry(f)

        # Create MasterMobs for each unique media asset
        master_mobs: Dict[str, Tuple[Any, Optional[int], List[int]]] = {}
        for key, asset in timeline.media.items():
            master_mobs[key] = _create_linked_master_mob(f, asset, timeline.fps, timeline.ntsc)

        comp = f.create.CompositionMob(timeline.name)
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)

        # Timecode track (01:00:00:00)
        tc_slot = comp.create_timeline_slot(edit_rate=seq_rate)
        tc_seg = f.create.Timecode(fps=tb, drop=False, length=total_frames)
        tc_seg.start = tb * 3600
        tc_slot.segment = tc_seg

        video_tracks = [t for t in timeline.tracks if t.track_type == "video"]
        audio_tracks = [t for t in timeline.tracks if t.track_type == "audio"]

        # 1) Video slots
        for v_idx, vtrack in enumerate(video_tracks, start=1):
            slot = comp.create_picture_slot(edit_rate=seq_rate)
            slot.name = vtrack.name or f"V{v_idx}"
            _populate_sequence_from_segments(
                f, reg, slot.segment, vtrack.segments, timeline, master_mobs, "picture", 0, extra_markers
            )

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
