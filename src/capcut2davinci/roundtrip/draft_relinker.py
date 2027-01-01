"""Clone an existing Jianying/CapCut draft and replace video clips using a graded FCP7 XML."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..importers.fcp7_xml_import import XmlTimeline, XmlVideoClip, _parse_tc_to_frames, import_fcp7_xml
from ..loader import (
    discover_draft_timelines,
    is_probably_plaintext_json,
    read_json_file,
    write_json_file,
)
from ..media_probe import MediaProbeCache, enrich_media_asset
from ..models import MediaAsset
from ..parser import _RelinkIndex, _resolve_draft_media_path, detect_time_unit, to_us

DEFAULT_JIANYING_DRAFTS_ROOT = Path.home() / "Movies/JianyingPro/User Data/Projects/com.lveditor.draft"
DEFAULT_EXPORT_ROOT = Path.home() / "Movies/Capcut2DaVinci Exports"
DRAFT_PLACEHOLDER_PREFIX = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"


@dataclass
class _DraftVideoSegRef:
    track_order: int  # 0-based V1=0, V2=1, ...
    track_idx_raw: int
    seg_idx_raw: int
    seg: Dict[str, Any]
    mat: Dict[str, Any]
    tl_start_us: int
    tl_dur_us: int
    tl_start_frame: int
    tl_end_frame: int
    orig_in_us: int
    orig_dur_us: int
    orig_in_frame: int
    orig_out_frame: int
    orig_path: str
    orig_resolved_path: str
    orig_name: str
    orig_has_audio: bool
    is_compound: bool = False
    orig_tc_frame: int = 0


def _us_to_frames(us: int, fps: float) -> int:
    if fps <= 0:
        return 0
    return int(round(us * fps / 1_000_000.0))


def _frames_to_us(frames: int, fps: float) -> int:
    if fps <= 0:
        return 0
    return int(round(frames * 1_000_000.0 / fps))


def _interval_iou(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    inter = max(0, min(a_end, b_end) - max(a_start, b_start))
    if inter <= 0:
        return 0.0
    union = max(a_end, b_end) - min(a_start, b_start)
    return (inter / union) if union > 0 else 0.0


def _collect_draft_video_segments(
    raw: Dict[str, Any],
    draft_dir: str,
    probe_cache: MediaProbeCache,
    relink_dirs: Sequence[str] = (),
) -> Tuple[float, str, List[_DraftVideoSegRef]]:
    relink_index = _RelinkIndex(relink_dirs) if relink_dirs else None
    unit = detect_time_unit(raw)
    canvas = raw.get("canvas_config") or {}
    fps = float(raw.get("fps") or canvas.get("fps") or 30.0)
    if fps <= 0:
        fps = 30.0

    videos_by_id = {
        str(m["id"]): m
        for m in ((raw.get("materials") or {}).get("videos") or [])
        if isinstance(m, dict) and "id" in m
    }
    drafts_ids = {
        str(d["id"])
        for d in ((raw.get("materials") or {}).get("drafts") or [])
        if isinstance(d, dict) and "id" in d
    }

    raw_video_tracks: List[Tuple[int, int, Dict[str, Any]]] = []
    for raw_idx, tr in enumerate(raw.get("tracks") or []):
        if str(tr.get("type") or "") != "video":
            continue
        segs = tr.get("segments") or []
        r_idx = tr.get("render_index")
        if r_idx is None and segs:
            r_idx = segs[0].get("track_render_index", segs[0].get("render_index", 0))
        raw_video_tracks.append((int(r_idx or 0), raw_idx, tr))

    raw_video_tracks.sort(key=lambda item: (item[0], item[1]))

    refs: List[_DraftVideoSegRef] = []
    for order_idx, (_, raw_t_idx, tr) in enumerate(raw_video_tracks):
        for seg_idx, seg in enumerate(tr.get("segments") or []):
            mat_id = str(seg.get("material_id") or "")
            mat = videos_by_id.get(mat_id)
            if not mat:
                continue
            target_tr = seg.get("target_timerange") or {}
            tl_start_us = to_us(target_tr.get("start", 0), unit)
            tl_dur_us = to_us(target_tr.get("duration", 0), unit)
            if tl_dur_us <= 0:
                continue
            source_tr = seg.get("source_timerange") or {}
            src_start_us = to_us(source_tr.get("start", 0), unit)
            src_dur_us = to_us(source_tr.get("duration", tl_dur_us), unit)

            orig_path = str(mat.get("path") or "").strip()
            resolved = _resolve_draft_media_path(
                orig_path, draft_dir, str(mat.get("material_name") or ""), relink_index, False
            )
            has_audio = bool(mat.get("has_audio", False))
            orig_tc_frame = 0
            if resolved and os.path.isfile(resolved):
                probe_asset = MediaAsset(
                    media_key=resolved,
                    path=resolved,
                    name=os.path.basename(resolved),
                    media_type="video",
                )
                enrich_media_asset(probe_asset, probe_cache, timeline_fps=fps)
                if not has_audio:
                    has_audio = probe_asset.has_audio
                if probe_asset.timecode:
                    orig_tc_frame = _parse_tc_to_frames(probe_asset.timecode, fps)

            is_compound = any(str(r) in drafts_ids for r in (seg.get("extra_material_refs") or []))
            refs.append(
                _DraftVideoSegRef(
                    track_order=order_idx,
                    track_idx_raw=raw_t_idx,
                    seg_idx_raw=seg_idx,
                    seg=seg,
                    mat=mat,
                    tl_start_us=tl_start_us,
                    tl_dur_us=tl_dur_us,
                    tl_start_frame=_us_to_frames(tl_start_us, fps),
                    tl_end_frame=_us_to_frames(tl_start_us + tl_dur_us, fps),
                    orig_in_us=src_start_us,
                    orig_dur_us=src_dur_us,
                    orig_in_frame=_us_to_frames(src_start_us, fps),
                    orig_out_frame=_us_to_frames(src_start_us + src_dur_us, fps),
                    orig_path=orig_path,
                    orig_resolved_path=resolved,
                    orig_name=str(mat.get("material_name") or os.path.basename(orig_path) or mat_id),
                    orig_has_audio=has_audio,
                    is_compound=is_compound,
                    orig_tc_frame=orig_tc_frame,
                )
            )
    return fps, unit, refs


def _is_excluded(patterns: Sequence[str], *candidates: str) -> bool:
    if not patterns:
        return False
    cleaned = [p.strip().lower() for p in patterns if p and p.strip()]
    if not cleaned:
        return False
    for cand in candidates:
        low = (cand or "").lower()
        if not low:
            continue
        for pat in cleaned:
            if pat in low:
                return True
    return False


def _match_segments_to_xml(
    refs: List[_DraftVideoSegRef],
    xml_tl: XmlTimeline,
    exclude_names: Sequence[str] = (),
) -> Tuple[Dict[int, Tuple[XmlVideoClip, float]], Dict[int, List[XmlVideoClip]]]:
    """Match draft video segments to XML video clips (1-to-1 and 1-to-Many for expanded compound/split clips)."""
    matches: Dict[int, Tuple[XmlVideoClip, float]] = {}
    compound_matches: Dict[int, List[XmlVideoClip]] = {}
    used_xml_ids: set = set()
    excluded_ref_indices = {
        idx for idx, ref in enumerate(refs) if _is_excluded(exclude_names, ref.orig_name, ref.orig_path)
    }
    eligible_clips = [
        xc for xc in xml_tl.clips if not _is_excluded(exclude_names, xc.name, xc.media_name, xc.media_path)
    ]

    # Pass 1: same track index with IoU >= 0.85
    for idx, ref in enumerate(refs):
        if idx in excluded_ref_indices:
            continue
        best_clip: Optional[XmlVideoClip] = None
        best_iou = 0.0
        for xc in eligible_clips:
            if xc.clip_id in used_xml_ids or xc.track_index != ref.track_order:
                continue
            iou = _interval_iou(ref.tl_start_frame, ref.tl_end_frame, xc.timeline_start_frame, xc.timeline_end_frame)
            if iou > best_iou:
                best_iou = iou
                best_clip = xc
        if best_clip is not None and best_iou >= 0.85:
            matches[idx] = (best_clip, best_iou)
            used_xml_ids.add(best_clip.clip_id)

    # Pass 2: cross-track fallback with IoU >= 0.90
    for idx, ref in enumerate(refs):
        if idx in matches or idx in excluded_ref_indices:
            continue
        best_clip = None
        best_iou = 0.0
        for xc in eligible_clips:
            if xc.clip_id in used_xml_ids:
                continue
            iou = _interval_iou(ref.tl_start_frame, ref.tl_end_frame, xc.timeline_start_frame, xc.timeline_end_frame)
            if iou > best_iou:
                best_iou = iou
                best_clip = xc
        if best_clip is not None and best_iou >= 0.90:
            matches[idx] = (best_clip, best_iou)
            used_xml_ids.add(best_clip.clip_id)

    # Pass 3: 1-to-Many matching for flattened compound clips (or split clips)
    for idx, ref in enumerate(refs):
        if idx in matches or idx in excluded_ref_indices:
            continue
        ref_dur = ref.tl_end_frame - ref.tl_start_frame
        if ref_dur <= 0:
            continue
        win_start = ref.tl_start_frame - 2
        win_end = ref.tl_end_frame + 2

        def _collect_subclips(same_track_only: bool) -> List[XmlVideoClip]:
            found: List[XmlVideoClip] = []
            for xc in eligible_clips:
                if xc.clip_id in used_xml_ids:
                    continue
                if same_track_only and xc.track_index != ref.track_order:
                    continue
                xc_dur = xc.timeline_end_frame - xc.timeline_start_frame
                if xc_dur <= 0:
                    continue
                overlap = max(0, min(win_end, xc.timeline_end_frame) - max(win_start, xc.timeline_start_frame))
                if overlap >= 0.80 * xc_dur:
                    found.append(xc)
            found.sort(key=lambda c: (c.timeline_start_frame, c.timeline_end_frame))
            return found

        sub_clips = _collect_subclips(same_track_only=True)
        if not sub_clips and ref.is_compound:
            sub_clips = _collect_subclips(same_track_only=False)

        min_required = 1 if ref.is_compound else 2
        if len(sub_clips) < min_required:
            continue

        covered = sum(
            max(0, min(ref.tl_end_frame, c.timeline_end_frame) - max(ref.tl_start_frame, c.timeline_start_frame))
            for c in sub_clips
        )
        if covered / ref_dur >= 0.50:
            compound_matches[idx] = sub_clips
            for c in sub_clips:
                used_xml_ids.add(c.clip_id)

    # Pass 4: relaxed same-track 1-to-1 matching (IoU >= 0.55) for slightly slid/rolled cut points
    for idx, ref in enumerate(refs):
        if idx in matches or idx in compound_matches or idx in excluded_ref_indices:
            continue
        best_clip = None
        best_iou = 0.0
        for xc in eligible_clips:
            if xc.clip_id in used_xml_ids or xc.track_index != ref.track_order:
                continue
            iou = _interval_iou(ref.tl_start_frame, ref.tl_end_frame, xc.timeline_start_frame, xc.timeline_end_frame)
            if iou > best_iou:
                best_iou = iou
                best_clip = xc
        if best_clip is not None and best_iou >= 0.55:
            matches[idx] = (best_clip, best_iou)
            used_xml_ids.add(best_clip.clip_id)

    return matches, compound_matches


def _build_preview_dict(
    draft_name: str,
    draft_dir: Path,
    xml_path: Path,
    xml_tl: XmlTimeline,
    refs: List[_DraftVideoSegRef],
    matches: Dict[int, Tuple[XmlVideoClip, float]],
    compound_matches: Dict[int, List[XmlVideoClip]],
    preserve_audio: bool,
) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    matched_count = 0
    online_count = 0
    audio_preserve_count = 0
    compound_expanded_count = 0
    expanded_subclips_count = 0

    for idx, ref in enumerate(refs):
        pair = matches.get(idx)
        sub_clips = compound_matches.get(idx)
        if pair is None and not sub_clips:
            items.append(
                {
                    "track_label": f"V{ref.track_order + 1}",
                    "timeline_start_frame": ref.tl_start_frame,
                    "timeline_end_frame": ref.tl_end_frame,
                    "orig_name": ref.orig_name,
                    "orig_in_frame": ref.orig_in_frame,
                    "orig_out_frame": ref.orig_out_frame,
                    "matched": False,
                    "graded_name": "",
                    "graded_path": "",
                    "graded_exists": False,
                    "graded_has_audio": False,
                    "new_in_frame": ref.orig_in_frame,
                    "new_out_frame": ref.orig_out_frame,
                    "iou": 0.0,
                    "will_preserve_audio": False,
                }
            )
            continue

        if sub_clips:
            matched_count += 1
            compound_expanded_count += 1
            expanded_subclips_count += len(sub_clips)
            if all(xc.media_exists for xc in sub_clips):
                online_count += 1
            for k, xc in enumerate(sub_clips, start=1):
                items.append(
                    {
                        "track_label": f"V{ref.track_order + 1}",
                        "timeline_start_frame": xc.timeline_start_frame,
                        "timeline_end_frame": xc.timeline_end_frame,
                        "orig_name": f"{ref.orig_name} [复合子片段 {k}/{len(sub_clips)}]",
                        "orig_in_frame": ref.orig_in_frame,
                        "orig_out_frame": ref.orig_out_frame,
                        "matched": True,
                        "is_compound_subclip": True,
                        "graded_name": xc.media_name,
                        "graded_path": xc.media_path,
                        "graded_exists": xc.media_exists,
                        "graded_has_audio": xc.media_has_audio,
                        "new_in_frame": xc.source_in_frame,
                        "new_out_frame": xc.source_out_frame,
                        "iou": 1.0,
                        "will_preserve_audio": False,
                    }
                )
            continue

        xc, iou = pair
        matched_count += 1
        if xc.media_exists:
            online_count += 1
        seg_vol = float(ref.seg.get("volume", 1.0))
        seg_mute = bool(ref.seg.get("mute", False))
        will_preserve = (
            preserve_audio
            and ref.orig_has_audio
            and (not seg_mute)
            and seg_vol > 1e-4
            and xc.media_exists
            and (not xc.media_has_audio)
        )
        if will_preserve:
            audio_preserve_count += 1

        items.append(
            {
                "track_label": f"V{ref.track_order + 1}",
                "timeline_start_frame": ref.tl_start_frame,
                "timeline_end_frame": ref.tl_end_frame,
                "orig_name": ref.orig_name,
                "orig_in_frame": ref.orig_in_frame,
                "orig_out_frame": ref.orig_out_frame,
                "matched": True,
                "graded_name": xc.media_name,
                "graded_path": xc.media_path,
                "graded_exists": xc.media_exists,
                "graded_has_audio": xc.media_has_audio,
                "new_in_frame": xc.source_in_frame,
                "new_out_frame": xc.source_out_frame,
                "iou": round(iou, 3),
                "will_preserve_audio": will_preserve,
            }
        )

    matched_track_orders = {refs[i].track_order for i in matches} | {refs[i].track_order for i in compound_matches}
    return {
        "draft_name": draft_name,
        "draft_dir": str(draft_dir),
        "xml_path": str(xml_path),
        "xml_name": xml_tl.name,
        "total_segments": len(refs),
        "matched_count": matched_count,
        "unmatched_count": len(refs) - matched_count,
        "online_count": online_count,
        "compound_expanded_count": compound_expanded_count,
        "expanded_subclips_count": expanded_subclips_count,
        "audio_preserve_count": audio_preserve_count,
        "stacked_tracks_count": len(matched_track_orders),
        "jianying_drafts_root": str(DEFAULT_JIANYING_DRAFTS_ROOT),
        "items": items,
        "warnings": list(xml_tl.warnings),
    }


def preview_graded_relink(
    draft_path: Path,
    xml_path: Path,
    *,
    timeline_id: Optional[str] = None,
    probe_media: bool = True,
    relink_dirs: Sequence[str] = (),
    preserve_audio: bool = True,
    exclude_names: Sequence[str] = (),
) -> Dict[str, Any]:
    """Build a non-destructive preview of how graded XML clips match an existing Jianying draft."""
    loaded = discover_draft_timelines(Path(draft_path), auto_decrypt=True)
    entry = (
        next((t for t in loaded.timelines if t.timeline_id == timeline_id or t.name == timeline_id), None)
        if timeline_id
        else next((t for t in loaded.timelines if t.is_main), loaded.timelines[0])
    )
    if entry is None:
        raise ValueError(f"Timeline '{timeline_id}' not found in {loaded.draft_dir}")

    raw = read_json_file(entry.json_path, auto_decrypt=True)
    xml_tl = import_fcp7_xml(Path(xml_path), probe_media=probe_media, relink_dirs=relink_dirs)
    probe_cache = MediaProbeCache(enable_probe=probe_media)
    _, _, refs = _collect_draft_video_segments(raw, str(loaded.draft_dir), probe_cache, relink_dirs=relink_dirs)
    matches, compound_matches = _match_segments_to_xml(refs, xml_tl, exclude_names=exclude_names)
    return _build_preview_dict(
        loaded.draft_name,
        loaded.draft_dir,
        Path(xml_path),
        xml_tl,
        refs,
        matches,
        compound_matches,
        preserve_audio=preserve_audio,
    )


def _is_jianying_running() -> bool:
    for proc_name in ("VideoFusion-macOS", "JianyingPro", "CapCut"):
        res = subprocess.run(["pgrep", "-x", proc_name], capture_output=True, check=False)
        if res.returncode == 0:
            return True
    return False


def _unique_output_dir(parent_dir: Path, desired_name: str) -> Path:
    safe_name = desired_name.strip().replace("/", "_").replace("\\", "_") or "GradedDraft"
    candidate = parent_dir / safe_name
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        cand = parent_dir / f"{safe_name}_{idx}"
        if not cand.exists():
            return cand
        idx += 1


def _sync_draft_info_copies(new_draft_dir: Path, main_tl_id: str, data: Dict[str, Any], encrypt: bool) -> None:
    targets = [
        new_draft_dir / "draft_info.json",
        new_draft_dir / "draft_info.json.bak",
        new_draft_dir / "template-2.tmp",
    ]
    tl_dir = new_draft_dir / "Timelines" / main_tl_id
    if tl_dir.is_dir():
        targets.extend(
            [
                tl_dir / "draft_info.json",
                tl_dir / "draft_info.json.bak",
                tl_dir / "template-2.tmp",
            ]
        )
    for t in targets:
        if t.parent.is_dir():
            write_json_file(t, data, encrypt=encrypt)


def _register_in_root_meta(
    drafts_root: Path,
    new_draft_dir: Path,
    new_draft_id: str,
    new_name: str,
    duration_us: int,
    warnings: List[str],
) -> bool:
    root_meta_path = drafts_root / "root_meta_info.json"
    if not root_meta_path.is_file():
        return False
    if _is_jianying_running():
        warnings.append("检测到剪映正在运行，已跳过自动写入首页列表（退出剪映后可手动导入或重新导出）。")
        return False

    try:
        backup_path = drafts_root / "root_meta_info.json.bak"
        shutil.copy2(root_meta_path, backup_path)
        meta = json.loads(root_meta_path.read_text(encoding="utf-8-sig"))
        store = meta.setdefault("all_draft_store", [])
        now_us = int(time.time() * 1_000_000)
        entry = {
            "cloud_draft_cover": False,
            "cloud_draft_sync": False,
            "draft_cloud_last_action_download": False,
            "draft_cloud_purchase_info": "",
            "draft_cloud_template_id": "",
            "draft_cloud_tutorial_info": "",
            "draft_cloud_videocut_purchase_info": "",
            "draft_cover": str(new_draft_dir / "draft_cover.jpg"),
            "draft_fold_path": str(new_draft_dir),
            "draft_id": new_draft_id,
            "draft_is_ai_shorts": False,
            "draft_is_cloud_temp_draft": False,
            "draft_is_infinite_canvas_draft": False,
            "draft_is_invisible": False,
            "draft_is_pippit_draft": False,
            "draft_is_web_article_video": False,
            "draft_json_file": str(new_draft_dir / "draft_info.json"),
            "draft_name": new_name,
            "draft_new_version": "",
            "draft_root_path": str(drafts_root),
            "draft_timeline_materials_size": 0,
            "draft_type": "",
            "draft_web_article_video_enter_from": "",
            "pippit_avatar_url": "",
            "pippit_extra_info": "",
            "pippit_id": "",
            "pippit_user_name": "",
            "streaming_edit_draft_ready": True,
            "tm_draft_cloud_completed": "",
            "tm_draft_cloud_entry_id": -1,
            "tm_draft_cloud_modified": 0,
            "tm_draft_cloud_parent_entry_id": -1,
            "tm_draft_cloud_space_id": -1,
            "tm_draft_cloud_user_id": -1,
            "tm_draft_create": now_us,
            "tm_draft_modified": now_us,
            "tm_draft_removed": 0,
            "tm_duration": duration_us,
        }
        store.insert(0, entry)
        meta["draft_ids"] = max(int(meta.get("draft_ids", 0)), len(store))
        root_meta_path.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return True
    except Exception as exc:
        warnings.append(f"自动注册剪映首页列表失败（草稿文件夹仍已正常生成）：{exc}")
        return False


_AUDIO_ONLY_BUCKETS = {
    "audio_fades",
    "audio_effects",
    "beats",
    "audio_balances",
    "audio_track_indexes",
}
_SPATIAL_KF_PROPS = {
    "KFTypePositionX",
    "KFTypePositionY",
    "KFTypeScaleX",
    "KFTypeScaleY",
    "UNIFORM_SCALE",
    "KFTypeRotation",
}


def _build_material_id_lookup(materials: Dict[str, Any]) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    lookup: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for bucket, items in materials.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and "id" in item:
                lookup[str(item["id"])] = (bucket, item)
    return lookup


def _clone_extra_material_refs(
    orig_refs: Sequence[str],
    materials: Dict[str, Any],
    lookup: Dict[str, Tuple[str, Dict[str, Any]]],
    id_remap: Dict[str, str],
    *,
    exclude_buckets: Sequence[str] = (),
) -> List[str]:
    """Deep-copy visual extra_material_refs with fresh UUIDs, excluding audio-only (and specified) objects."""
    skip_buckets = _AUDIO_ONLY_BUCKETS | set(exclude_buckets)
    new_refs: List[str] = []
    for ref_id in orig_refs:
        sid = str(ref_id)
        found = lookup.get(sid)
        if not found:
            continue
        bucket, orig_obj = found
        if bucket in skip_buckets:
            continue
        if sid in id_remap:
            new_refs.append(id_remap[sid])
            continue
        cloned = copy.deepcopy(orig_obj)
        new_id = str(uuid.uuid4()).upper()
        cloned["id"] = new_id
        materials.setdefault(bucket, []).append(cloned)
        lookup[new_id] = (bucket, cloned)
        id_remap[sid] = new_id
        new_refs.append(new_id)
    return new_refs


def _clone_visual_keyframes(orig_kfs: Any) -> List[Dict[str, Any]]:
    """Deep-copy visual common_keyframes (dropping KFTypeVolume) with fresh UUIDs."""
    if not isinstance(orig_kfs, list):
        return []
    out: List[Dict[str, Any]] = []
    for kf in orig_kfs:
        if not isinstance(kf, dict):
            continue
        prop = str(kf.get("keyframe_property") or kf.get("property_type") or "")
        if prop == "KFTypeVolume":
            continue
        cloned = copy.deepcopy(kf)
        if "id" in cloned:
            cloned["id"] = str(uuid.uuid4()).upper()
        for list_key in ("keyframe_list", "keyframes"):
            pts = cloned.get(list_key)
            if isinstance(pts, list):
                for pt in pts:
                    if isinstance(pt, dict) and "id" in pt:
                        pt["id"] = str(uuid.uuid4()).upper()
        out.append(cloned)
    return out


def _sync_virtual_store(new_draft_dir: Path, new_local_ids: Sequence[str]) -> None:
    if not new_local_ids:
        return
    vs_path = new_draft_dir / "draft_virtual_store.json"
    if not vs_path.is_file():
        return
    try:
        vs = json.loads(vs_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return
    buckets = vs.get("draft_virtual_store")
    if not isinstance(buckets, list):
        return
    target_bucket = next((b for b in buckets if isinstance(b, dict) and b.get("type") == 1), None)
    if target_bucket is None:
        return
    values = target_bucket.setdefault("value", [])
    existing = {str(v.get("child_id") or "") for v in values if isinstance(v, dict)}
    changed = False
    for lid in new_local_ids:
        if lid and lid not in existing:
            values.append({"child_id": lid, "parent_id": ""})
            existing.add(lid)
            changed = True
    if changed:
        vs_path.write_text(json.dumps(vs, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _apply_track_render_index(track: Dict[str, Any], new_ri: int, *, is_overlay: bool) -> None:
    if is_overlay or new_ri > 0:
        track["flag"] = 2
    for seg in track.get("segments") or []:
        if new_ri > 0:
            seg["render_index"] = new_ri
            seg["track_render_index"] = new_ri
        else:
            seg.pop("render_index", None)
            seg.pop("track_render_index", None)


def _hide_original_video_track(track: Dict[str, Any]) -> None:
    """Hide a Jianying 12.0 video track (eye off) while leaving audio/effects intact."""
    track["attribute"] = int(track.get("attribute") or 0) | 2
    for seg in track.get("segments") or []:
        seg["track_attribute"] = int(seg.get("track_attribute") or 0) | 2


def _hide_matched_original_segment(seg: Dict[str, Any], ref: _DraftVideoSegRef) -> None:
    """Hide a single matched segment's video on an original track while preserving its audio & effects."""
    clip_cfg = seg.setdefault("clip", {})
    clip_cfg["alpha"] = 0.0
    kfs = seg.get("common_keyframes")
    if isinstance(kfs, list):
        seg["common_keyframes"] = [
            kf
            for kf in kfs
            if str(kf.get("keyframe_property") or kf.get("property_type") or "") != "KFTypeAlpha"
        ]
    vol_raw = seg.get("volume")
    vol_val = 1.0 if vol_raw is None else float(vol_raw)
    seg_mute = bool(seg.get("mute", False))
    if (not ref.orig_has_audio) or seg_mute or vol_val <= 1e-4:
        seg["visible"] = False


def _fast_copy_file(src: Any, dst: Any) -> str:
    """Copy file using instant APFS CoW clonefile on macOS when possible, else shutil.copy2."""
    src_s, dst_s = str(src), str(dst)
    if sys.platform == "darwin":
        res = subprocess.run(["cp", "-c", src_s, dst_s], capture_output=True, check=False)
        if res.returncode == 0:
            return dst_s
    return str(shutil.copy2(src_s, dst_s))


def _stage_graded_media_path(
    xc: XmlVideoClip,
    new_draft_dir: Path,
    copy_media: bool,
    copied_cache: Dict[str, str],
) -> str:
    if copy_media and xc.media_exists and xc.media_path:
        if xc.media_path in copied_cache:
            return copied_cache[xc.media_path]
        local_res_dir = new_draft_dir / "Resources" / "local"
        local_res_dir.mkdir(parents=True, exist_ok=True)
        dest_filename = f"{uuid.uuid4().hex[:8]}_{os.path.basename(xc.media_path)}"
        dest_file = local_res_dir / dest_filename
        _fast_copy_file(xc.media_path, dest_file)
        placeholder = f"{DRAFT_PLACEHOLDER_PREFIX}/Resources/local/{dest_filename}"
        copied_cache[xc.media_path] = placeholder
        return placeholder
    return xc.media_path


def _shift_segment_keyframe_offsets(seg: Dict[str, Any], delta_raw: int) -> None:
    """Shift Jianying common_keyframes time_offset (source-media coordinates) when source_timerange.start moves."""
    if delta_raw == 0:
        return
    kfs = seg.get("common_keyframes")
    if not isinstance(kfs, list):
        return
    for kf in kfs:
        if not isinstance(kf, dict):
            continue
        for list_key in ("keyframe_list", "keyframes"):
            pts = kf.get(list_key)
            if not isinstance(pts, list):
                continue
            for pt in pts:
                if isinstance(pt, dict):
                    old_to = int(pt.get("time_offset") or 0)
                    pt["time_offset"] = max(0, old_to + delta_raw)


def _patch_segment_for_graded_clip(
    seg: Dict[str, Any],
    target_mat: Dict[str, Any],
    xc: XmlVideoClip,
    tl_dur_us: int,
    unit: str,
    stored_path: str,
    reset_transform: bool,
    meta_by_local_id: Dict[str, Dict[str, Any]],
    warnings: List[str],
    *,
    ref_tl_start_us: Optional[int] = None,
    ref_orig_dur_us: Optional[int] = None,
    ref_orig_in_frame: Optional[int] = None,
    ref_orig_tc_frame: int = 0,
    fps: float = 0.0,
) -> None:
    mult = 1000 if unit == "ns" else 1
    orig_src_start_raw = int((seg.get("source_timerange") or {}).get("start") or 0)
    new_dur_raw = xc.media_duration_us * mult
    target_mat["path"] = stored_path
    target_mat["material_name"] = xc.media_name
    if xc.media_width > 0:
        target_mat["width"] = xc.media_width
    if xc.media_height > 0:
        target_mat["height"] = xc.media_height
    if new_dur_raw > 0:
        target_mat["duration"] = new_dur_raw
    target_mat["has_audio"] = bool(xc.media_has_audio)

    # Clear stale pre-rendered algorithm/proxy cache files (e.g. optical-flow ComplementFrame mp4 in Resources/videoAlg/)
    va = target_mat.get("video_algorithm")
    if isinstance(va, dict) and (va.get("path") or va.get("algorithms")):
        alg_types = [
            str(a.get("type") or "")
            for a in (va.get("algorithms") or [])
            if isinstance(a, dict) and a.get("type")
        ]
        label = "/".join(alg_types) if alg_types else "视频算法缓存"
        warnings.append(
            f"调色片段 '{xc.media_name}' 原先带有剪映预渲染缓存（{label}），已自动清除旧代理缓存以显示新调色画面；"
            "如需该效果请在剪映中对调色片段重新开启。"
        )
        target_mat["video_algorithm"] = {"path": "", "story_video_modify_video_config": {}}
    if isinstance(target_mat.get("stable"), dict):
        target_mat["stable"] = {"time_range": {}}
    if isinstance(target_mat.get("matting"), dict) and target_mat["matting"].get("path"):
        target_mat["matting"] = {"path": ""}
    for stale_key in ("intensifies_path", "reverse_intensifies_path", "reverse_path"):
        if target_mat.get(stale_key):
            target_mat[stale_key] = ""

    new_src_start_us = max(0, xc.source_in_us)
    if ref_tl_start_us is not None:
        tl_shift_us = ref_tl_start_us - xc.timeline_start_us
        if abs(tl_shift_us) >= 1000:
            spd = xc.speed_ratio if xc.speed_ratio > 0 else 1.0
            src_shift_us = int(round(tl_shift_us * spd))
            if xc.reverse:
                src_shift_us = -src_shift_us
            new_src_start_us = max(0, new_src_start_us + src_shift_us)
            if abs(tl_shift_us) >= 42_000:
                warnings.append(
                    f"调色片段 '{xc.media_name}' 在达芬奇与剪映入点相差 {tl_shift_us / 1_000_000.0:+.2f}s，"
                    "已利用手柄余量自动补偿源入点以保持帧精确同步。"
                )

    # Fine-align ±1..3 frame retime quantization using SMPTE timecode when both original and graded carry TC
    if (
        fps > 0
        and ref_orig_tc_frame > 0
        and xc.media_timecode_frame > 0
        and ref_orig_in_frame is not None
        and abs((xc.media_fps or fps) - fps) < 0.05
    ):
        xml_in_f = _us_to_frames(new_src_start_us, fps)
        tc_in_f = (ref_orig_tc_frame + ref_orig_in_frame) - xc.media_timecode_frame
        if 0 <= tc_in_f and abs(tc_in_f - xml_in_f) <= 3 and tc_in_f != xml_in_f:
            new_src_start_us = _frames_to_us(tc_in_f, fps)

    is_normal_speed = abs(xc.speed_ratio - 1.0) < 1e-2 and not xc.reverse
    if is_normal_speed:
        new_src_dur_us = tl_dur_us
    elif ref_orig_dur_us is not None and ref_orig_dur_us > 0 and (
        xc.media_duration_us <= 0 or new_src_start_us + ref_orig_dur_us <= xc.media_duration_us
    ):
        new_src_dur_us = ref_orig_dur_us
    else:
        new_src_dur_us = max(1, xc.source_out_us - xc.source_in_us)

    if xc.media_duration_us > 0 and new_src_start_us + new_src_dur_us > xc.media_duration_us:
        if xc.media_duration_us >= new_src_dur_us:
            new_src_start_us = max(0, xc.media_duration_us - new_src_dur_us)
            warnings.append(
                f"调色片段 '{xc.media_name}' 尾部余量不足，已自动前移源起点以匹配剪辑时长。"
            )
        else:
            warnings.append(
                f"调色片段 '{xc.media_name}' 总时长短于时间线片段长度，已按文件全长填充。"
            )
            new_src_start_us = 0
            new_src_dur_us = xc.media_duration_us

    new_src_start_raw = new_src_start_us * mult
    seg["source_timerange"] = {
        "start": new_src_start_raw,
        "duration": new_src_dur_us * mult,
    }
    _shift_segment_keyframe_offsets(seg, new_src_start_raw - orig_src_start_raw)

    if reset_transform:
        clip_cfg = seg.setdefault("clip", {})
        clip_cfg["scale"] = {"x": 1.0, "y": 1.0}
        clip_cfg["transform"] = {"x": 0.0, "y": 0.0}
        clip_cfg["rotation"] = 0.0
        kfs = seg.get("common_keyframes") or []
        if isinstance(kfs, list):
            seg["common_keyframes"] = [
                kf
                for kf in kfs
                if str(kf.get("keyframe_property") or kf.get("property_type") or "") not in _SPATIAL_KF_PROPS
            ]

    local_id = str(target_mat.get("local_material_id") or "")
    meta_it = meta_by_local_id.get(local_id)
    if meta_it is not None:
        meta_it["file_Path"] = stored_path
        meta_it["extra_info"] = xc.media_name
        if xc.media_width > 0:
            meta_it["width"] = xc.media_width
        if xc.media_height > 0:
            meta_it["height"] = xc.media_height
        if new_dur_raw > 0:
            meta_it["duration"] = new_dur_raw


def _clone_video_material(
    orig_mat: Dict[str, Any],
    videos_list: List[Dict[str, Any]],
    meta_items: List[Dict[str, Any]],
    meta_by_local_id: Dict[str, Dict[str, Any]],
    new_local_ids: List[str],
) -> Dict[str, Any]:
    new_mat = copy.deepcopy(orig_mat)
    new_mid = str(uuid.uuid4()).upper()
    new_local_id = str(uuid.uuid4()).lower()
    new_mat["id"] = new_mid
    new_mat["local_material_id"] = new_local_id
    new_mat["unique_id"] = uuid.uuid4().hex
    videos_list.append(new_mat)

    orig_meta = meta_by_local_id.get(str(orig_mat.get("local_material_id") or ""))
    if orig_meta is not None:
        cloned_meta = copy.deepcopy(orig_meta)
        cloned_meta["id"] = new_local_id
    else:
        cloned_meta = {
            "ai_group_type": "",
            "create_time": int(time.time()),
            "duration": int(orig_mat.get("duration") or 0),
            "enter_from": 0,
            "extra_info": str(orig_mat.get("material_name") or ""),
            "file_Path": str(orig_mat.get("path") or ""),
            "height": int(orig_mat.get("height") or 0),
            "id": new_local_id,
            "import_time": int(time.time()),
            "import_time_ms": int(time.time() * 1_000_000),
            "item_source": 1,
            "material_color_tag": "",
            "md5": "",
            "metetype": "video",
            "roughcut_time_range": {"duration": -1, "start": -1},
            "sub_time_range": {"duration": -1, "start": -1},
            "type": 0,
            "width": int(orig_mat.get("width") or 0),
        }
    meta_items.append(cloned_meta)
    meta_by_local_id[new_local_id] = cloned_meta
    new_local_ids.append(new_local_id)
    return new_mat


def _build_expanded_graded_segments(
    template_seg: Dict[str, Any],
    ref: _DraftVideoSegRef,
    sub_clips: Sequence[XmlVideoClip],
    materials: Dict[str, Any],
    videos_list: List[Dict[str, Any]],
    mat_lookup: Dict[str, Tuple[str, Dict[str, Any]]],
    unit: str,
    new_draft_dir: Path,
    copy_media: bool,
    copied_cache: Dict[str, str],
    reset_transform: bool,
    meta_items: List[Dict[str, Any]],
    meta_by_local_id: Dict[str, Dict[str, Any]],
    new_local_ids: List[str],
    warnings: List[str],
    *,
    mute_segment: bool = True,
) -> List[Dict[str, Any]]:
    """Expand one original (compound) draft segment slot into M graded video segments."""
    mult = 1000 if unit == "ns" else 1
    out_segs: List[Dict[str, Any]] = []
    speeds_list: List[Dict[str, Any]] = materials.setdefault("speeds", [])
    orig_extra = list(template_seg.get("extra_material_refs") or [])

    for sub_idx, xc in enumerate(sub_clips):
        sub_seg = copy.deepcopy(template_seg)
        sub_seg["id"] = str(uuid.uuid4()).upper()
        if "track_attribute" in sub_seg:
            cleared = int(sub_seg.get("track_attribute") or 0) & ~2
            if cleared == 0:
                sub_seg.pop("track_attribute", None)
            else:
                sub_seg["track_attribute"] = cleared
        if mute_segment:
            sub_seg["volume"] = 0.0

        # Strip compound 'drafts' ref and wrapper 'speeds' ref; keep outgoing transition only on last split piece
        is_last = sub_idx == len(sub_clips) - 1
        sub_extra = _clone_extra_material_refs(
            orig_extra,
            materials,
            mat_lookup,
            {},
            exclude_buckets=("drafts", "speeds") if is_last else ("drafts", "speeds", "transitions"),
        )
        speed_val = float(xc.speed_ratio) if xc.speed_ratio > 0 else 1.0
        sub_seg["speed"] = speed_val
        sub_seg["reverse"] = bool(xc.reverse)
        if abs(speed_val - 1.0) > 1e-3:
            spd_id = str(uuid.uuid4()).upper()
            spd_obj = {
                "id": spd_id,
                "type": "speed",
                "mode": 0,
                "speed": speed_val,
                "curve_speed": None,
            }
            speeds_list.append(spd_obj)
            mat_lookup[spd_id] = ("speeds", spd_obj)
            sub_extra.append(spd_id)
        sub_seg["extra_material_refs"] = sub_extra

        # Wrapper keyframes don't map cleanly across M sub-clips; drop them on multi-clip expansion
        if len(sub_clips) > 1 and "common_keyframes" in sub_seg:
            sub_seg["common_keyframes"] = []
        elif "common_keyframes" in sub_seg:
            sub_seg["common_keyframes"] = _clone_visual_keyframes(sub_seg.get("common_keyframes"))

        sub_tl_start_us = max(0, xc.timeline_start_us)
        sub_tl_dur_us = max(1, xc.timeline_end_us - xc.timeline_start_us)
        sub_seg["target_timerange"] = {
            "start": sub_tl_start_us * mult,
            "duration": sub_tl_dur_us * mult,
        }

        cloned_mat = _clone_video_material(
            ref.mat, videos_list, meta_items, meta_by_local_id, new_local_ids
        )
        cloned_mat["type"] = "video"
        sub_seg["material_id"] = cloned_mat["id"]
        stored_path = _stage_graded_media_path(xc, new_draft_dir, copy_media, copied_cache)
        _patch_segment_for_graded_clip(
            sub_seg,
            cloned_mat,
            xc,
            sub_tl_dur_us,
            unit,
            stored_path,
            reset_transform,
            meta_by_local_id,
            warnings,
        )
        out_segs.append(sub_seg)
    return out_segs


def _relink_compound_clip_editable(
    template_seg: Dict[str, Any],
    ref: _DraftVideoSegRef,
    sub_clips: Sequence[XmlVideoClip],
    materials: Dict[str, Any],
    videos_list: List[Dict[str, Any]],
    mat_lookup: Dict[str, Tuple[str, Dict[str, Any]]],
    orig_draft_dir: Path,
    new_draft_dir: Path,
    fps: float,
    unit: str,
    copy_media: bool,
    copied_cache: Dict[str, str],
    reset_transform: bool,
    meta_items: List[Dict[str, Any]],
    meta_by_local_id: Dict[str, Dict[str, Any]],
    new_local_ids: List[str],
    warnings: List[str],
    *,
    probe_cache: MediaProbeCache,
    relink_dirs: Sequence[str] = (),
    exclude_names: Sequence[str] = (),
    mute_segment: bool = True,
    keep_transition: bool = True,
) -> Optional[Dict[str, Any]]:
    """Re-synthesize an editable graded Jianying compound clip (materials['drafts'] + subdraft/) in place of flattening."""
    drafts_list: List[Dict[str, Any]] = materials.setdefault("drafts", [])
    drafts_by_id = {str(d["id"]): d for d in drafts_list if isinstance(d, dict) and "id" in d}
    orig_extra = list(template_seg.get("extra_material_refs") or [])
    orig_draft_ref_id = next((str(r) for r in orig_extra if str(r) in drafts_by_id), None)
    if orig_draft_ref_id is None:
        return None
    orig_draft_entry = drafts_by_id[orig_draft_ref_id]
    orig_inner = orig_draft_entry.get("draft")
    if not isinstance(orig_inner, dict):
        return None
    has_inner_videos = any(
        str(tr.get("type") or "") == "video" and bool(tr.get("segments"))
        for tr in (orig_inner.get("tracks") or [])
    )
    if not has_inner_videos:
        return None

    new_draft_entry = copy.deepcopy(orig_draft_entry)
    new_draft_ref_id = str(uuid.uuid4()).upper()
    new_sub_id = str(uuid.uuid4()).upper()
    new_comb_id = str(uuid.uuid4()).upper()
    orig_sub_id = str(orig_inner.get("id") or "")

    new_draft_entry["id"] = new_draft_ref_id
    if "combination_id" in new_draft_entry:
        new_draft_entry["combination_id"] = new_comb_id
    new_inner: Dict[str, Any] = new_draft_entry["draft"]
    new_inner["id"] = new_sub_id
    new_draft_entry["draft_file_path"] = f"{DRAFT_PLACEHOLDER_PREFIX}/subdraft/{new_sub_id}/draft_content.json"
    new_draft_entry["draft_cover_path"] = f"{DRAFT_PLACEHOLDER_PREFIX}/subdraft/{new_sub_id}/draft_cover.jpg"
    new_draft_entry["draft_config_path"] = f"{DRAFT_PLACEHOLDER_PREFIX}/subdraft/{new_sub_id}/sub_draft_config.json"

    inner_fps, inner_unit, inner_refs = _collect_draft_video_segments(
        new_inner, str(orig_draft_dir), probe_cache, relink_dirs=relink_dirs
    )
    if not inner_refs:
        return None

    wrap_spd = float(ref.seg.get("speed") or 1.0)
    if wrap_spd <= 0:
        wrap_spd = 1.0
    min_track = min(c.track_index for c in sub_clips)
    projected_clips: List[XmlVideoClip] = []
    for xc in sub_clips:
        loc_s_us = max(0, ref.orig_in_us + int(round((xc.timeline_start_us - ref.tl_start_us) * wrap_spd)))
        loc_e_us = max(loc_s_us + 1, ref.orig_in_us + int(round((xc.timeline_end_us - ref.tl_start_us) * wrap_spd)))
        proj_c = copy.copy(xc)
        proj_c.track_index = xc.track_index - min_track
        proj_c.timeline_start_us = loc_s_us
        proj_c.timeline_end_us = loc_e_us
        proj_c.timeline_start_frame = _us_to_frames(loc_s_us, inner_fps)
        proj_c.timeline_end_frame = _us_to_frames(loc_e_us, inner_fps)
        if abs(wrap_spd - 1.0) > 1e-3:
            proj_c.speed_ratio = max(0.01, xc.speed_ratio / wrap_spd)
        projected_clips.append(proj_c)

    inner_xml_tl = XmlTimeline(
        name=str(new_inner.get("name") or ref.orig_name),
        fps=inner_fps,
        timebase=max(1, int(round(inner_fps))),
        ntsc=False,
        width=int((new_inner.get("canvas_config") or {}).get("width") or 1920),
        height=int((new_inner.get("canvas_config") or {}).get("height") or 1080),
        duration_frames=max((c.timeline_end_frame for c in projected_clips), default=0),
        clips=projected_clips,
    )
    inner_matches, inner_comp_matches = _match_segments_to_xml(
        inner_refs, inner_xml_tl, exclude_names=exclude_names
    )
    if not inner_matches and not inner_comp_matches:
        return None

    _apply_stacked_relink(
        raw=new_inner,
        orig_draft_dir=orig_draft_dir,
        new_draft_dir=new_draft_dir,
        refs=inner_refs,
        matches=inner_matches,
        compound_matches=inner_comp_matches,
        fps=inner_fps,
        unit=inner_unit,
        copy_media=copy_media,
        reset_transform=reset_transform,
        meta_items=meta_items,
        meta_by_local_id=meta_by_local_id,
        warnings=warnings,
        probe_cache=probe_cache,
        relink_dirs=relink_dirs,
        exclude_names=exclude_names,
        copied_cache=copied_cache,
        new_local_ids_out=new_local_ids,
    )

    drafts_list.append(new_draft_entry)
    mat_lookup[new_draft_ref_id] = ("drafts", new_draft_entry)

    # Write subdraft/<new_sub_id>/ files on disk (plaintext JSON, matching Jianying 12.x)
    sub_dir = new_draft_dir / "subdraft" / new_sub_id
    sub_dir.mkdir(parents=True, exist_ok=True)
    write_json_file(sub_dir / "draft_content.json", new_inner, encrypt=False)

    orig_sub_dir = orig_draft_dir / "subdraft" / orig_sub_id if orig_sub_id else None
    sub_cfg: Dict[str, Any] = {
        "audio_path": "",
        "cover_height": 240,
        "cover_path": "draft_cover.jpg",
        "cover_width": 320,
        "create_time": int(time.time()),
        "draft_json_file": "draft_content.json",
        "id": new_sub_id,
        "import_time_ms": int(time.time() * 1000),
        "is_from_multi_timeline": False,
        "is_from_sub_draft": True,
        "material_color_tag": "",
        "name": str(new_inner.get("name") or ref.orig_name),
        "project_id": new_sub_id,
        "rough_cut_duration": int(new_inner.get("duration") or ref.orig_dur_us),
        "rough_cut_start": 0,
        "source": "timeline",
        "type": "video",
    }
    if orig_sub_dir and (orig_sub_dir / "sub_draft_config.json").is_file():
        try:
            loaded_cfg = json.loads((orig_sub_dir / "sub_draft_config.json").read_text(encoding="utf-8-sig"))
            if isinstance(loaded_cfg, dict):
                sub_cfg.update(loaded_cfg)
                sub_cfg["id"] = new_sub_id
                sub_cfg["project_id"] = new_sub_id
        except Exception:
            pass
    write_json_file(sub_dir / "sub_draft_config.json", sub_cfg, encrypt=False)
    if orig_sub_dir and (orig_sub_dir / "draft_cover.jpg").is_file():
        _fast_copy_file(orig_sub_dir / "draft_cover.jpg", sub_dir / "draft_cover.jpg")

    comp_seg = copy.deepcopy(template_seg)
    comp_seg["id"] = str(uuid.uuid4()).upper()
    if "track_attribute" in comp_seg:
        cleared = int(comp_seg.get("track_attribute") or 0) & ~2
        if cleared == 0:
            comp_seg.pop("track_attribute", None)
        else:
            comp_seg["track_attribute"] = cleared
    if mute_segment:
        comp_seg["volume"] = 0.0

    excl = ("drafts",) if keep_transition else ("drafts", "transitions")
    new_extra = _clone_extra_material_refs(orig_extra, materials, mat_lookup, {}, exclude_buckets=excl)
    comp_seg["extra_material_refs"] = [new_draft_ref_id] + new_extra
    if "common_keyframes" in comp_seg:
        comp_seg["common_keyframes"] = _clone_visual_keyframes(comp_seg.get("common_keyframes"))

    cloned_mat = _clone_video_material(ref.mat, videos_list, meta_items, meta_by_local_id, new_local_ids)
    # Clear any stale pre-rendered Resources/combination/*_video.mp4 so Jianying renders the updated compound live
    cloned_mat["path"] = ""
    comp_seg["material_id"] = cloned_mat["id"]
    return comp_seg


def _apply_stacked_relink(
    raw: Dict[str, Any],
    orig_draft_dir: Path,
    new_draft_dir: Path,
    refs: List[_DraftVideoSegRef],
    matches: Dict[int, Tuple[XmlVideoClip, float]],
    compound_matches: Dict[int, List[XmlVideoClip]],
    fps: float,
    unit: str,
    copy_media: bool,
    reset_transform: bool,
    meta_items: List[Dict[str, Any]],
    meta_by_local_id: Dict[str, Dict[str, Any]],
    warnings: List[str],
    *,
    probe_cache: Optional[MediaProbeCache] = None,
    relink_dirs: Sequence[str] = (),
    exclude_names: Sequence[str] = (),
    copied_cache: Optional[Dict[str, str]] = None,
    new_local_ids_out: Optional[List[str]] = None,
) -> Tuple[int, List[str]]:
    """Stack graded video tracks right above each matched original video track.

    - Upper `V* 调色回批` tracks ONLY contain matched graded clips (no unmatched/offline
      placeholders on graded tracks).
    - If every segment on an original track matched, that track's eye is hidden (`attribute |= 2`).
    - If an original track mixes matched and unmatched segments (e.g. logos, excluded overlays,
      or ungraded compound clips), the original track stays visible so unmatched items remain
      100% untouched & editable, while only matched original segments have their video hidden
      (`clip.alpha = 0.0`, preserving all audio/effects/keyframes).
    - Compound clips containing graded footage are re-synthesized as real editable compound clips
      (`materials['drafts']` + `subdraft/<id>/`).
    """
    materials = raw.setdefault("materials", {})
    videos_list: List[Dict[str, Any]] = materials.setdefault("videos", [])
    mat_lookup = _build_material_id_lookup(materials)
    if copied_cache is None:
        copied_cache = {}
    new_local_ids: List[str] = new_local_ids_out if new_local_ids_out is not None else []
    if probe_cache is None:
        probe_cache = MediaProbeCache(enable_probe=False)

    raw_tracks: List[Dict[str, Any]] = raw.get("tracks") or []
    refs_by_track_raw: Dict[int, Dict[int, Tuple[int, _DraftVideoSegRef]]] = {}
    for idx, ref in enumerate(refs):
        refs_by_track_raw.setdefault(ref.track_idx_raw, {})[ref.seg_idx_raw] = (idx, ref)

    # Sort original video tracks in ascending render_index order (V1, V2, ...)
    orig_video_entries: List[Tuple[int, int, Dict[str, Any]]] = []
    non_video_tracks: List[Dict[str, Any]] = []
    for raw_t_idx, tr in enumerate(raw_tracks):
        if str(tr.get("type") or "") == "video":
            segs = tr.get("segments") or []
            r_idx = tr.get("render_index")
            if r_idx is None and segs:
                r_idx = segs[0].get("track_render_index", segs[0].get("render_index", 0))
            orig_video_entries.append((int(r_idx or 0), raw_t_idx, tr))
        else:
            non_video_tracks.append(tr)
    orig_video_entries.sort(key=lambda item: (item[0], item[1]))

    old_max_v_ri = max((item[0] for item in orig_video_entries), default=-1)
    matched_raw_tracks = (
        {refs[idx].track_idx_raw for idx in matches}
        | {refs[idx].track_idx_raw for idx in compound_matches}
    )

    new_video_tracks: List[Dict[str, Any]] = []
    next_ri = 0
    stacked_tracks_count = 0
    external_audio_count = 0

    for order_idx, (_, raw_t_idx, orig_tr) in enumerate(orig_video_entries):
        _apply_track_render_index(orig_tr, next_ri, is_overlay=(order_idx > 0))
        new_video_tracks.append(orig_tr)
        next_ri += 1

        if raw_t_idx not in matched_raw_tracks:
            continue

        orig_segs = orig_tr.get("segments") or []
        seg_map = refs_by_track_raw.get(raw_t_idx, {})
        matched_seg_indices = {
            s_idx
            for s_idx, (r_idx, _) in seg_map.items()
            if r_idx in matches or r_idx in compound_matches
        }
        all_segs_matched = len(orig_segs) > 0 and len(matched_seg_indices) == len(orig_segs)

        for s_idx, (_, ref) in seg_map.items():
            if s_idx not in matched_seg_indices:
                continue
            vol_raw = ref.seg.get("volume")
            seg_vol = 1.0 if vol_raw is None else float(vol_raw)
            seg_mute = bool(ref.seg.get("mute", False))
            if ref.orig_has_audio and (not seg_mute) and seg_vol > 1e-4:
                is_bundled = ref.orig_path.startswith("##_draftpath_placeholder_") or (
                    ref.orig_resolved_path and str(orig_draft_dir) in ref.orig_resolved_path
                )
                if not is_bundled:
                    external_audio_count += 1

        # Clone track metadata before hiding original track/segments so graded segments start clean
        graded_tr = copy.deepcopy(orig_tr)
        graded_tr["id"] = str(uuid.uuid4()).upper()
        graded_tr["is_default_name"] = False
        graded_tr["name"] = f"V{order_idx + 1} 调色回批"
        graded_tr["flag"] = 2
        graded_tr["attribute"] = int(graded_tr.get("attribute") or 0) & ~2

        # Hide original matched video without affecting unmatched clips or audio/effects
        if all_segs_matched:
            _hide_original_video_track(orig_tr)
        else:
            for s_idx in matched_seg_indices:
                if 0 <= s_idx < len(orig_segs) and s_idx in seg_map:
                    _hide_matched_original_segment(orig_segs[s_idx], seg_map[s_idx][1])

        id_remap: Dict[str, str] = {}
        cloned_segs = graded_tr.get("segments") or []
        new_cloned_segs: List[Dict[str, Any]] = []
        for seg_idx, cloned_seg in enumerate(cloned_segs):
            ref_pair = seg_map.get(seg_idx)
            if ref_pair is None:
                continue
            ref_global_idx, ref = ref_pair
            next_is_matched = (seg_idx + 1) in matched_seg_indices

            if ref_global_idx in compound_matches:
                sub_clips = compound_matches[ref_global_idx]
                if ref.is_compound:
                    rebuilt_comp = _relink_compound_clip_editable(
                        template_seg=cloned_seg,
                        ref=ref,
                        sub_clips=sub_clips,
                        materials=materials,
                        videos_list=videos_list,
                        mat_lookup=mat_lookup,
                        orig_draft_dir=orig_draft_dir,
                        new_draft_dir=new_draft_dir,
                        fps=fps,
                        unit=unit,
                        copy_media=copy_media,
                        copied_cache=copied_cache,
                        reset_transform=reset_transform,
                        meta_items=meta_items,
                        meta_by_local_id=meta_by_local_id,
                        new_local_ids=new_local_ids,
                        warnings=warnings,
                        probe_cache=probe_cache,
                        relink_dirs=relink_dirs,
                        exclude_names=exclude_names,
                        mute_segment=True,
                        keep_transition=next_is_matched,
                    )
                    if rebuilt_comp is not None:
                        new_cloned_segs.append(rebuilt_comp)
                        continue
                expanded = _build_expanded_graded_segments(
                    template_seg=cloned_seg,
                    ref=ref,
                    sub_clips=sub_clips,
                    materials=materials,
                    videos_list=videos_list,
                    mat_lookup=mat_lookup,
                    unit=unit,
                    new_draft_dir=new_draft_dir,
                    copy_media=copy_media,
                    copied_cache=copied_cache,
                    reset_transform=reset_transform,
                    meta_items=meta_items,
                    meta_by_local_id=meta_by_local_id,
                    new_local_ids=new_local_ids,
                    warnings=warnings,
                    mute_segment=True,
                )
                new_cloned_segs.extend(expanded)
                continue

            match_pair = matches.get(ref_global_idx)
            if match_pair is None:
                # Unmatched segment stays visible & untouched on orig_tr; do NOT leave offline placeholder on graded_tr
                continue

            xc, _ = match_pair
            if ref.is_compound:
                rebuilt_comp = _relink_compound_clip_editable(
                    template_seg=cloned_seg,
                    ref=ref,
                    sub_clips=[xc],
                    materials=materials,
                    videos_list=videos_list,
                    mat_lookup=mat_lookup,
                    orig_draft_dir=orig_draft_dir,
                    new_draft_dir=new_draft_dir,
                    fps=fps,
                    unit=unit,
                    copy_media=copy_media,
                    copied_cache=copied_cache,
                    reset_transform=reset_transform,
                    meta_items=meta_items,
                    meta_by_local_id=meta_by_local_id,
                    new_local_ids=new_local_ids,
                    warnings=warnings,
                    probe_cache=probe_cache,
                    relink_dirs=relink_dirs,
                    exclude_names=exclude_names,
                    mute_segment=True,
                    keep_transition=next_is_matched,
                )
                if rebuilt_comp is not None:
                    new_cloned_segs.append(rebuilt_comp)
                    continue

            cloned_seg["id"] = str(uuid.uuid4()).upper()
            if "track_attribute" in cloned_seg:
                cleared = int(cloned_seg.get("track_attribute") or 0) & ~2
                if cleared == 0:
                    cloned_seg.pop("track_attribute", None)
                else:
                    cloned_seg["track_attribute"] = cleared
            # Mute upper graded track so original bottom track plays all audio without doubling
            cloned_seg["volume"] = 0.0

            orig_extra = cloned_seg.get("extra_material_refs") or []
            if orig_extra:
                excl_buckets: List[str] = []
                if ref.is_compound:
                    excl_buckets.append("drafts")
                if not next_is_matched:
                    excl_buckets.append("transitions")
                cloned_seg["extra_material_refs"] = _clone_extra_material_refs(
                    orig_extra,
                    materials,
                    mat_lookup,
                    id_remap,
                    exclude_buckets=tuple(excl_buckets),
                )
            if "common_keyframes" in cloned_seg:
                cloned_seg["common_keyframes"] = _clone_visual_keyframes(
                    cloned_seg.get("common_keyframes")
                )

            cloned_mat = _clone_video_material(
                ref.mat, videos_list, meta_items, meta_by_local_id, new_local_ids
            )
            if ref.is_compound:
                cloned_mat["type"] = "video"
            cloned_seg["material_id"] = cloned_mat["id"]
            stored_path = _stage_graded_media_path(xc, new_draft_dir, copy_media, copied_cache)
            _patch_segment_for_graded_clip(
                cloned_seg,
                cloned_mat,
                xc,
                ref.tl_dur_us,
                unit,
                stored_path,
                reset_transform,
                meta_by_local_id,
                warnings,
                ref_tl_start_us=ref.tl_start_us,
                ref_orig_dur_us=ref.orig_dur_us,
                ref_orig_in_frame=ref.orig_in_frame,
                ref_orig_tc_frame=ref.orig_tc_frame,
                fps=fps,
            )
            new_cloned_segs.append(cloned_seg)

        graded_tr["segments"] = new_cloned_segs

        _apply_track_render_index(graded_tr, next_ri, is_overlay=True)
        new_video_tracks.append(graded_tr)
        next_ri += 1
        stacked_tracks_count += 1

    new_max_v_ri = max((next_ri - 1), -1)
    delta = max(0, new_max_v_ri - old_max_v_ri)

    # Shift upper non-video/non-audio tracks (text/effect/filter/sticker) so they stay on top
    if delta > 0:
        for tr in non_video_tracks:
            if str(tr.get("type") or "") == "audio":
                continue
            for seg in tr.get("segments") or []:
                for key in ("render_index", "track_render_index"):
                    val = seg.get(key)
                    if isinstance(val, int) and val <= new_max_v_ri:
                        seg[key] = val + delta

    raw["render_index_track_mode_on"] = True
    raw["tracks"] = new_video_tracks + non_video_tracks

    if external_audio_count > 0:
        warnings.append(
            f"底层原轨中有 {external_audio_count} 个带声音片段仍引用外部原素材路径；本机打开可正常发声，"
            "如需跨机发给他人并保留原声，请一并携带原素材或让达芬奇输出含音频调色片。"
        )
    return stacked_tracks_count, new_local_ids


def relink_graded_xml_to_draft(
    draft_path: Path,
    xml_path: Path,
    output_dir: Optional[Path] = None,
    *,
    new_draft_name: Optional[str] = None,
    timeline_id: Optional[str] = None,
    probe_media: bool = True,
    relink_dirs: Sequence[str] = (),
    reset_transform: bool = False,
    preserve_audio: bool = True,
    copy_media: bool = True,
    relink_mode: str = "stack",
    exclude_names: Sequence[str] = (),
) -> Dict[str, Any]:
    """Clone an existing Jianying draft and apply graded FCP7 XML clips.

    relink_mode:
      - "stack" (default): keep original video tracks with eye off (attribute|=2) so all
        original audio, noise reduction, voice effects, and volume keyframes remain 100%
        intact; insert cloned graded video tracks immediately above each matched track.
      - "replace": replace matched video segments in place.
    """
    if relink_mode not in ("stack", "replace"):
        raise ValueError(f"Unsupported relink_mode: {relink_mode!r} (expected 'stack' or 'replace')")
    loaded = discover_draft_timelines(Path(draft_path), auto_decrypt=True)
    entry = (
        next((t for t in loaded.timelines if t.timeline_id == timeline_id or t.name == timeline_id), None)
        if timeline_id
        else next((t for t in loaded.timelines if t.is_main), loaded.timelines[0])
    )
    if entry is None:
        raise ValueError(f"Timeline '{timeline_id}' not found in {loaded.draft_dir}")

    orig_draft_dir = loaded.draft_dir
    draft_info_was_encrypted = not is_probably_plaintext_json(entry.json_path)
    meta_src_path = orig_draft_dir / "draft_meta_info.json"
    meta_was_encrypted = meta_src_path.is_file() and (not is_probably_plaintext_json(meta_src_path))

    raw = read_json_file(entry.json_path, auto_decrypt=True)
    meta_data = read_json_file(meta_src_path, auto_decrypt=True) if meta_src_path.is_file() else {}
    xml_tl = import_fcp7_xml(Path(xml_path), probe_media=probe_media, relink_dirs=relink_dirs)

    probe_cache = MediaProbeCache(enable_probe=probe_media)
    fps, unit, refs = _collect_draft_video_segments(raw, str(orig_draft_dir), probe_cache, relink_dirs=relink_dirs)
    matches, compound_matches = _match_segments_to_xml(refs, xml_tl, exclude_names=exclude_names)
    preview = _build_preview_dict(
        loaded.draft_name,
        orig_draft_dir,
        Path(xml_path),
        xml_tl,
        refs,
        matches,
        compound_matches,
        preserve_audio=preserve_audio,
    )

    out_parent = Path(output_dir).expanduser().resolve() if output_dir else DEFAULT_EXPORT_ROOT
    out_parent.mkdir(parents=True, exist_ok=True)
    desired_name = (new_draft_name or "").strip() or f"{loaded.draft_name}_调色回批"
    new_draft_dir = _unique_output_dir(out_parent, desired_name)
    final_name = new_draft_dir.name

    # Clone entire original draft directory (never touch the original)
    shutil.copytree(
        orig_draft_dir,
        new_draft_dir,
        ignore=shutil.ignore_patterns("jydecrypt_manifest.json", ".DS_Store"),
        copy_function=_fast_copy_file,
    )

    materials = raw.setdefault("materials", {})
    videos_list: List[Dict[str, Any]] = materials.setdefault("videos", [])
    audios_list: List[Dict[str, Any]] = materials.setdefault("audios", [])

    # Track how many segments share each material_id to clone 1-to-1 when needed
    mat_usage: Dict[str, int] = {}
    for ref in refs:
        mid = str(ref.mat["id"])
        mat_usage[mid] = mat_usage.get(mid, 0) + 1

    meta_materials_root = meta_data.setdefault("draft_materials", [])
    if not meta_materials_root:
        meta_materials_root.append({"type": 0, "value": []})
    meta_items: List[Dict[str, Any]] = meta_materials_root[0].setdefault("value", [])
    meta_by_local_id = {str(it.get("id") or ""): it for it in meta_items if isinstance(it, dict)}

    preserved_audio_segments: List[Dict[str, Any]] = []
    warnings = list(preview["warnings"])
    copied_cache: Dict[str, str] = {}
    new_local_ids: List[str] = []
    stacked_tracks_count = 0

    if relink_mode == "stack":
        stacked_tracks_count, new_local_ids = _apply_stacked_relink(
            raw=raw,
            orig_draft_dir=orig_draft_dir,
            new_draft_dir=new_draft_dir,
            refs=refs,
            matches=matches,
            compound_matches=compound_matches,
            fps=fps,
            unit=unit,
            copy_media=copy_media,
            reset_transform=reset_transform,
            meta_items=meta_items,
            meta_by_local_id=meta_by_local_id,
            warnings=warnings,
            probe_cache=probe_cache,
            relink_dirs=relink_dirs,
            exclude_names=exclude_names,
            copied_cache=copied_cache,
        )
    else:
        mat_lookup = _build_material_id_lookup(materials)
        replace_expansions: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
        for idx, ref in enumerate(refs):
            if idx in compound_matches:
                expanded = _build_expanded_graded_segments(
                    template_seg=ref.seg,
                    ref=ref,
                    sub_clips=compound_matches[idx],
                    materials=materials,
                    videos_list=videos_list,
                    mat_lookup=mat_lookup,
                    unit=unit,
                    new_draft_dir=new_draft_dir,
                    copy_media=copy_media,
                    copied_cache=copied_cache,
                    reset_transform=reset_transform,
                    meta_items=meta_items,
                    meta_by_local_id=meta_by_local_id,
                    new_local_ids=new_local_ids,
                    warnings=warnings,
                    mute_segment=False,
                )
                replace_expansions[(ref.track_idx_raw, ref.seg_idx_raw)] = expanded
                continue

            pair = matches.get(idx)
            if pair is None:
                continue
            xc, _ = pair

            orig_mid = str(ref.mat["id"])
            if mat_usage.get(orig_mid, 1) > 1:
                target_mat = _clone_video_material(
                    ref.mat, videos_list, meta_items, meta_by_local_id, new_local_ids
                )
                ref.seg["material_id"] = target_mat["id"]
            else:
                target_mat = ref.mat

            if ref.is_compound:
                target_mat["type"] = "video"
                drafts_ids = {
                    str(d["id"])
                    for d in (materials.get("drafts") or [])
                    if isinstance(d, dict) and "id" in d
                }
                ref.seg["extra_material_refs"] = [
                    r for r in (ref.seg.get("extra_material_refs") or []) if str(r) not in drafts_ids
                ]

            stored_path = _stage_graded_media_path(xc, new_draft_dir, copy_media, copied_cache)

            # Preserve original embedded audio on a dedicated audio track if graded clip has no audio
            seg_vol = float(ref.seg.get("volume", 1.0))
            seg_mute = bool(ref.seg.get("mute", False))
            if (
                preserve_audio
                and ref.orig_has_audio
                and (not seg_mute)
                and seg_vol > 1e-4
                and xc.media_exists
                and (not xc.media_has_audio)
            ):
                orig_audio_mat_id = str(uuid.uuid4()).upper()
                audios_list.append(
                    {
                        "id": orig_audio_mat_id,
                        "type": "extract_music",
                        "name": f"{ref.orig_name} (原声)",
                        "duration": max(ref.orig_dur_us, int(ref.mat.get("duration") or 0)),
                        "path": ref.orig_path,
                    }
                )
                a_seg: Dict[str, Any] = {
                    "id": str(uuid.uuid4()).upper(),
                    "material_id": orig_audio_mat_id,
                    "source_timerange": {
                        "start": ref.orig_in_us,
                        "duration": ref.orig_dur_us,
                    },
                    "target_timerange": {
                        "start": ref.tl_start_us,
                        "duration": ref.tl_dur_us,
                    },
                    "volume": seg_vol,
                    "mute": False,
                    "extra_material_refs": [],
                }
                preserved_audio_segments.append(a_seg)
                ref.seg["volume"] = 0.0

            _patch_segment_for_graded_clip(
                ref.seg,
                target_mat,
                xc,
                ref.tl_dur_us,
                unit,
                stored_path,
                reset_transform,
                meta_by_local_id,
                warnings,
                ref_tl_start_us=ref.tl_start_us,
                ref_orig_dur_us=ref.orig_dur_us,
                ref_orig_in_frame=ref.orig_in_frame,
                ref_orig_tc_frame=ref.orig_tc_frame,
                fps=fps,
            )

        if replace_expansions:
            tracks_list = raw.get("tracks") or []
            by_track: Dict[int, Dict[int, List[Dict[str, Any]]]] = {}
            for (t_idx, s_idx), exp_segs in replace_expansions.items():
                by_track.setdefault(t_idx, {})[s_idx] = exp_segs
            for t_idx, seg_repls in by_track.items():
                tr = tracks_list[t_idx]
                old_segs = tr.get("segments") or []
                rebuilt: List[Dict[str, Any]] = []
                for s_idx, s in enumerate(old_segs):
                    if s_idx in seg_repls:
                        rebuilt.extend(seg_repls[s_idx])
                    else:
                        rebuilt.append(s)
                tr["segments"] = rebuilt

        if preserved_audio_segments:
            raw.setdefault("tracks", []).append(
                {
                    "id": str(uuid.uuid4()).upper(),
                    "type": "audio",
                    "is_default_name": False,
                    "name": "原片同期声（回批保留）",
                    "segments": preserved_audio_segments,
                }
            )

    _sync_virtual_store(new_draft_dir, new_local_ids)

    new_draft_id = str(uuid.uuid4()).upper()
    now_us = int(time.time() * 1_000_000)
    duration_us = int(raw.get("duration") or 0)
    if unit == "ns":
        duration_us //= 1000

    meta_data["draft_id"] = new_draft_id
    meta_data["draft_name"] = final_name
    meta_data["draft_fold_path"] = str(new_draft_dir)
    meta_data["draft_root_path"] = str(out_parent)
    meta_data["tm_draft_modified"] = now_us

    # Write draft_info.json (+ .bak + template-2.tmp) at root and Timelines/<MAIN_ID>/
    _sync_draft_info_copies(new_draft_dir, entry.timeline_id, raw, encrypt=draft_info_was_encrypted)
    if meta_src_path.is_file():
        write_json_file(new_draft_dir / "draft_meta_info.json", meta_data, encrypt=meta_was_encrypted)

    # Smart auto-registration ONLY when user explicitly chose the Jianying drafts root
    registered_in_home = False
    if (out_parent / "root_meta_info.json").is_file():
        registered_in_home = _register_in_root_meta(
            out_parent,
            new_draft_dir,
            new_draft_id,
            final_name,
            duration_us,
            warnings,
        )

    return {
        "new_draft_dir": str(new_draft_dir),
        "new_draft_name": final_name,
        "new_draft_id": new_draft_id,
        "relink_mode": relink_mode,
        "stacked_tracks_count": stacked_tracks_count,
        "jianying_drafts_root": str(DEFAULT_JIANYING_DRAFTS_ROOT),
        "registered_in_jianying": registered_in_home,
        "total_segments": preview["total_segments"],
        "matched_count": preview["matched_count"],
        "unmatched_count": preview["unmatched_count"],
        "online_count": preview["online_count"],
        "compound_expanded_count": preview["compound_expanded_count"],
        "expanded_subclips_count": preview["expanded_subclips_count"],
        "audio_preserved_count": len(preserved_audio_segments),
        "warnings": warnings,
    }
