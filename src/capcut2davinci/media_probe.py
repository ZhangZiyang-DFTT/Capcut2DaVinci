"""Media stream probing via ffprobe with mtime/size caching."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from fractions import Fraction
from typing import Any, Dict, Optional, Tuple

from .models import MediaAsset


def classify_fps(fps: float) -> Tuple[int, bool]:
    """Map floating-point fps to FCP7 XML (timebase, ntsc) pair."""
    if fps <= 0:
        return 30, False

    ntsc_candidates = [
        (23.976023976, 24),
        (29.97002997, 30),
        (47.952047952, 48),
        (59.94005994, 60),
    ]
    for target, tb in ntsc_candidates:
        if abs(fps - target) < 0.02:
            return tb, True

    return max(1, int(round(fps))), False


def timecode_to_frames(
    tc_str: Optional[str],
    timebase: int,
    drop_frame: Optional[bool] = None,
) -> Optional[Tuple[int, bool]]:
    """Parse HH:MM:SS:FF or HH:MM:SS;FF into (frame_count, is_drop_frame)."""
    if not tc_str:
        return None
    raw = tc_str.strip()
    is_df = (";" in raw) if drop_frame is None else drop_frame
    parts = raw.replace(";", ":").split(":")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return None
    hh, mm, ss, ff = (int(p) for p in parts)
    tb = max(1, int(timebase))
    total_frames = ((hh * 3600 + mm * 60 + ss) * tb) + ff
    if is_df and tb in (30, 60):
        drop = 2 if tb == 30 else 4
        total_mins = (hh * 60) + mm
        total_frames -= drop * (total_mins - (total_mins // 10))
    return max(0, total_frames), is_df


def _seconds_to_ndf_timecode(seconds: float, timebase: int) -> str:
    tb = max(1, int(timebase))
    total_frames = max(0, int(round(seconds * tb)))
    ff = total_frames % tb
    total_sec = total_frames // tb
    ss = total_sec % 60
    total_min = total_sec // 60
    mm = total_min % 60
    hh = total_min // 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def _extract_tag(tags: Optional[Dict[str, Any]], *keys: str) -> Optional[str]:
    if not tags:
        return None
    lowered = {str(k).lower(): v for k, v in tags.items() if v is not None}
    for key in keys:
        val = lowered.get(key.lower())
        if val is not None:
            s = str(val).strip()
            if s:
                return s
    return None


def _parse_rate_str(rate_str: Optional[str]) -> float:
    if not rate_str or rate_str == "0/0":
        return 0.0
    try:
        return float(Fraction(rate_str))
    except Exception:
        return 0.0


class MediaProbeCache:
    """In-memory ffprobe cache keyed by (path, mtime_ns, size)."""

    def __init__(self, enable_probe: bool = True) -> None:
        self.enable_probe = enable_probe and (shutil.which("ffprobe") is not None)
        self._cache: Dict[Tuple[str, int, int], Dict[str, Any]] = {}

    def probe_file(self, path: str) -> Optional[Dict[str, Any]]:
        if not self.enable_probe or not path or not os.path.isfile(path):
            return None
        try:
            st = os.stat(path)
        except OSError:
            return None

        key = (path, st.st_mtime_ns, st.st_size)
        if key in self._cache:
            return self._cache[key]

        try:
            proc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "quiet",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    path,
                ],
                capture_output=True,
                check=False,
                timeout=15,
            )
            if proc.returncode != 0:
                return None
            data = json.loads(proc.stdout.decode("utf-8"))
        except Exception:
            return None

        self._cache[key] = data
        return data


def enrich_media_asset(
    asset: MediaAsset,
    probe_cache: MediaProbeCache,
    timeline_fps: float,
) -> None:
    """Populate MediaAsset fields using ffprobe stream metadata (fallback to draft metadata)."""
    asset.exists = bool(asset.path and os.path.isfile(asset.path))
    info = probe_cache.probe_file(asset.path) if asset.exists else None

    if info is not None:
        asset.probed = True
        streams = info.get("streams", [])
        fmt = info.get("format", {})

        video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
        tmcd_stream = next(
            (
                s
                for s in streams
                if s.get("codec_type") == "data"
                and (
                    s.get("codec_tag_string") == "tmcd"
                    or "time code" in str((s.get("tags") or {}).get("handler_name", "")).lower()
                    or "timecode" in str((s.get("tags") or {})).lower()
                )
            ),
            None,
        )

        asset.has_video = video_stream is not None or asset.media_type == "photo"
        asset.has_audio = audio_stream is not None

        if video_stream is not None:
            asset.width = int(video_stream.get("width") or asset.width or 0)
            asset.height = int(video_stream.get("height") or asset.height or 0)
            fps = _parse_rate_str(video_stream.get("r_frame_rate")) or _parse_rate_str(
                video_stream.get("avg_frame_rate")
            )
            if fps > 0:
                asset.fps = fps
                _, asset.ntsc = classify_fps(fps)
            nb_frames = video_stream.get("nb_frames")
            if nb_frames and str(nb_frames).isdigit():
                asset.duration_frames = int(nb_frames)

        if audio_stream is not None:
            sr = audio_stream.get("sample_rate")
            if sr and str(sr).isdigit():
                asset.audio_sample_rate = int(sr)
            ch = audio_stream.get("channels")
            if ch and int(ch) > 0:
                asset.audio_channels = int(ch)
            bps = audio_stream.get("bits_per_sample") or audio_stream.get("bits_per_raw_sample")
            if bps and str(bps).isdigit() and int(bps) > 0:
                asset.audio_depth = int(bps)

        fmt_tags = fmt.get("tags") or {}
        v_tags = (video_stream or {}).get("tags") or {}
        a_tags = (audio_stream or {}).get("tags") or {}
        tmcd_tags = (tmcd_stream or {}).get("tags") or {}

        tc = (
            _extract_tag(tmcd_tags, "timecode")
            or _extract_tag(v_tags, "timecode")
            or _extract_tag(fmt_tags, "timecode")
            or _extract_tag(a_tags, "timecode")
        )
        if not tc:
            bwf_ref = _extract_tag(fmt_tags, "time_reference") or _extract_tag(a_tags, "time_reference")
            if bwf_ref and bwf_ref.isdigit():
                sr_val = asset.audio_sample_rate or 48000
                tb_for_bwf, _ = classify_fps(asset.fps if asset.fps > 0 else timeline_fps)
                tc = _seconds_to_ndf_timecode(int(bwf_ref) / sr_val, tb_for_bwf)
        if tc:
            asset.timecode = tc

        reel = (
            _extract_tag(tmcd_tags, "reel_name", "reel")
            or _extract_tag(v_tags, "reel_name", "com.apple.proapps.reel", "reel")
            or _extract_tag(fmt_tags, "reel_name", "com.apple.proapps.reel", "com.apple.quicktime.reel", "reel")
            or _extract_tag(a_tags, "reel_name", "reel")
        )
        if reel:
            asset.reel_name = reel

        dur_str = (video_stream or audio_stream or fmt).get("duration") or fmt.get("duration")
        if dur_str is not None:
            try:
                dur_sec = float(dur_str)
                if dur_sec > 0:
                    asset.duration_us = int(round(dur_sec * 1_000_000))
            except ValueError:
                pass

    # Fill defaults for unprobed / offline / still media
    if asset.fps <= 0:
        asset.fps = timeline_fps
        _, asset.ntsc = classify_fps(timeline_fps)

    if asset.media_type == "photo":
        asset.has_video = True
        asset.has_audio = False
        # Still images need ample nominal file duration in FCP7 XML
        if asset.duration_frames <= 0:
            tb, _ = classify_fps(asset.fps)
            asset.duration_frames = max(tb * 3600, round(asset.duration_us * asset.fps / 1_000_000))
    elif asset.duration_frames <= 0 and asset.duration_us > 0:
        asset.duration_frames = max(1, round(asset.duration_us * asset.fps / 1_000_000))
