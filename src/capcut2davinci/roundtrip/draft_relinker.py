"""Clone an existing Jianying/CapCut draft and replace video clips using a graded FCP7 XML."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..importers.fcp7_xml_import import XmlTimeline, XmlVideoClip, import_fcp7_xml
from ..loader import (
    discover_draft_timelines,
    is_probably_plaintext_json,
    read_json_file,
    write_json_file,
)
from ..media_probe import MediaProbeCache, enrich_media_asset
from ..models import MediaAsset
from ..parser import _resolve_draft_media_path, detect_time_unit, to_us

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
) -> Tuple[float, str, List[_DraftVideoSegRef]]:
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
            resolved = _resolve_draft_media_path(orig_path, draft_dir, str(mat.get("material_name") or ""), None, False)
            has_audio = bool(mat.get("has_audio", False))
            if not has_audio and resolved and os.path.isfile(resolved):
                probe_asset = MediaAsset(
                    media_key=resolved,
                    path=resolved,
                    name=os.path.basename(resolved),
                    media_type="video",
                )
                enrich_media_asset(probe_asset, probe_cache, timeline_fps=fps)
                has_audio = probe_asset.has_audio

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
                )
            )
    return fps, unit, refs


def _match_segments_to_xml(
    refs: List[_DraftVideoSegRef],
    xml_tl: XmlTimeline,
) -> Dict[int, Tuple[XmlVideoClip, float]]:
    """Match draft video segments to XML video clips by track + timeline frame interval IoU."""
    matches: Dict[int, Tuple[XmlVideoClip, float]] = {}
    used_xml_ids: set = set()

    # Pass 1: same track index with IoU >= 0.85
    for idx, ref in enumerate(refs):
        best_clip: Optional[XmlVideoClip] = None
        best_iou = 0.0
        for xc in xml_tl.clips:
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
        if idx in matches:
            continue
        best_clip = None
        best_iou = 0.0
        for xc in xml_tl.clips:
            if xc.clip_id in used_xml_ids:
                continue
            iou = _interval_iou(ref.tl_start_frame, ref.tl_end_frame, xc.timeline_start_frame, xc.timeline_end_frame)
            if iou > best_iou:
                best_iou = iou
                best_clip = xc
        if best_clip is not None and best_iou >= 0.90:
            matches[idx] = (best_clip, best_iou)
            used_xml_ids.add(best_clip.clip_id)

    return matches


def _build_preview_dict(
    draft_name: str,
    draft_dir: Path,
    xml_path: Path,
    xml_tl: XmlTimeline,
    refs: List[_DraftVideoSegRef],
    matches: Dict[int, Tuple[XmlVideoClip, float]],
    preserve_audio: bool,
) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    matched_count = 0
    online_count = 0
    audio_preserve_count = 0

    for idx, ref in enumerate(refs):
        pair = matches.get(idx)
        if pair is None:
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

    return {
        "draft_name": draft_name,
        "draft_dir": str(draft_dir),
        "xml_path": str(xml_path),
        "xml_name": xml_tl.name,
        "total_segments": len(refs),
        "matched_count": matched_count,
        "unmatched_count": len(refs) - matched_count,
        "online_count": online_count,
        "audio_preserve_count": audio_preserve_count,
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
    _, _, refs = _collect_draft_video_segments(raw, str(loaded.draft_dir), probe_cache)
    matches = _match_segments_to_xml(refs, xml_tl)
    return _build_preview_dict(
        loaded.draft_name,
        loaded.draft_dir,
        Path(xml_path),
        xml_tl,
        refs,
        matches,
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
) -> Dict[str, Any]:
    """Clone an existing Jianying draft and replace matched video clips from a graded FCP7 XML."""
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
    fps, unit, refs = _collect_draft_video_segments(raw, str(orig_draft_dir), probe_cache)
    matches = _match_segments_to_xml(refs, xml_tl)
    preview = _build_preview_dict(
        loaded.draft_name,
        orig_draft_dir,
        Path(xml_path),
        xml_tl,
        refs,
        matches,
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

    for idx, ref in enumerate(refs):
        pair = matches.get(idx)
        if pair is None:
            continue
        xc, _ = pair

        orig_mid = str(ref.mat["id"])
        if mat_usage.get(orig_mid, 1) > 1:
            new_mat = copy.deepcopy(ref.mat)
            new_mid = str(uuid.uuid4()).upper()
            new_local_id = str(uuid.uuid4()).lower()
            new_mat["id"] = new_mid
            new_mat["local_material_id"] = new_local_id
            new_mat["unique_id"] = uuid.uuid4().hex
            videos_list.append(new_mat)
            ref.seg["material_id"] = new_mid
            target_mat = new_mat
            orig_meta = meta_by_local_id.get(str(ref.mat.get("local_material_id") or ""))
            if orig_meta is not None:
                cloned_meta = copy.deepcopy(orig_meta)
                cloned_meta["id"] = new_local_id
                meta_items.append(cloned_meta)
                meta_by_local_id[new_local_id] = cloned_meta
        else:
            target_mat = ref.mat

        # Determine final media path stored in the draft
        stored_path = xc.media_path
        if copy_media and xc.media_exists and xc.media_path:
            if xc.media_path in copied_cache:
                stored_path = copied_cache[xc.media_path]
            else:
                local_res_dir = new_draft_dir / "Resources" / "local"
                local_res_dir.mkdir(parents=True, exist_ok=True)
                dest_filename = f"{uuid.uuid4().hex[:8]}_{os.path.basename(xc.media_path)}"
                dest_file = local_res_dir / dest_filename
                shutil.copy2(xc.media_path, dest_file)
                stored_path = f"{DRAFT_PLACEHOLDER_PREFIX}/Resources/local/{dest_filename}"
                copied_cache[xc.media_path] = stored_path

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

        # Patch video material metadata
        new_dur_raw = xc.media_duration_us * 1000 if unit == "ns" else xc.media_duration_us
        target_mat["path"] = stored_path
        target_mat["material_name"] = xc.media_name
        if xc.media_width > 0:
            target_mat["width"] = xc.media_width
        if xc.media_height > 0:
            target_mat["height"] = xc.media_height
        if new_dur_raw > 0:
            target_mat["duration"] = new_dur_raw
        target_mat["has_audio"] = bool(xc.media_has_audio)

        # Patch segment source_timerange for graded Individual Clips (with or without handles)
        new_src_start_us = max(0, xc.source_in_us)
        is_normal_speed = abs(xc.speed_ratio - 1.0) < 1e-2 and not xc.reverse
        new_src_dur_us = ref.tl_dur_us if is_normal_speed else max(1, xc.source_out_us - xc.source_in_us)
        if xc.media_duration_us > 0 and new_src_start_us + new_src_dur_us > xc.media_duration_us:
            if xc.media_duration_us >= new_src_dur_us:
                new_src_start_us = max(0, xc.media_duration_us - new_src_dur_us)
            else:
                new_src_start_us = 0
                new_src_dur_us = xc.media_duration_us

        ref.seg["source_timerange"] = {
            "start": new_src_start_us * 1000 if unit == "ns" else new_src_start_us,
            "duration": new_src_dur_us * 1000 if unit == "ns" else new_src_dur_us,
        }

        if reset_transform:
            clip_cfg = ref.seg.setdefault("clip", {})
            clip_cfg["scale"] = {"x": 1.0, "y": 1.0}
            clip_cfg["transform"] = {"x": 0.0, "y": 0.0}
            clip_cfg["rotation"] = 0.0
            kfs = ref.seg.get("common_keyframes") or []
            if isinstance(kfs, list):
                ref.seg["common_keyframes"] = [
                    kf
                    for kf in kfs
                    if str(kf.get("keyframe_property") or kf.get("property_type") or "")
                    not in ("KFTypePositionX", "KFTypePositionY", "KFTypeScaleX", "KFTypeScaleY", "UNIFORM_SCALE", "KFTypeRotation")
                ]

        # Sync draft_meta_info entry if present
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
        "jianying_drafts_root": str(DEFAULT_JIANYING_DRAFTS_ROOT),
        "registered_in_jianying": registered_in_home,
        "total_segments": preview["total_segments"],
        "matched_count": preview["matched_count"],
        "unmatched_count": preview["unmatched_count"],
        "online_count": preview["online_count"],
        "audio_preserved_count": len(preserved_audio_segments),
        "warnings": warnings,
    }
