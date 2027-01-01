"""Unit and integration tests for graded FCP7 XML round-trip relinking into Jianying drafts."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from capcut2davinci.cli import main as cli_main
from capcut2davinci.roundtrip import preview_graded_relink, relink_graded_xml_to_draft


class TestRoundTripGradedRelink(unittest.TestCase):
    def _make_sample_draft(self, root: Path, *, with_shared_material: bool = False) -> Path:
        draft_dir = root / "OrigDraft"
        tl_id = "TL-MAIN-001"
        tl_dir = draft_dir / "Timelines" / tl_id
        tl_dir.mkdir(parents=True)

        m2_id = "mat-v1" if with_shared_material else "mat-v2"
        videos = [
            {
                "id": "mat-v1",
                "local_material_id": "loc-1",
                "type": "video",
                "path": "/Volumes/Old/raw_a.mov",
                "material_name": "raw_a.mov",
                "duration": 20_000_000,
                "width": 1920,
                "height": 1080,
                "has_audio": True,
            }
        ]
        if not with_shared_material:
            videos.append(
                {
                    "id": "mat-v2",
                    "local_material_id": "loc-2",
                    "type": "video",
                    "path": "/Volumes/Old/raw_b.mov",
                    "material_name": "raw_b.mov",
                    "duration": 15_000_000,
                    "width": 1920,
                    "height": 1080,
                    "has_audio": False,
                }
            )

        draft_info = {
            "id": tl_id,
            "fps": 24.0,
            "duration": 6_000_000,
            "canvas_config": {"width": 1920, "height": 1080},
            "materials": {
                "videos": videos,
                "audios": [],
                "texts": [
                    {
                        "id": "tx-1",
                        "type": "subtitle",
                        "content": json.dumps({"text": "保留字幕"}),
                    }
                ],
            },
            "tracks": [
                {
                    "id": "tv1",
                    "type": "video",
                    "render_index": 0,
                    "segments": [
                        {
                            "id": "seg-1",
                            "material_id": "mat-v1",
                            "source_timerange": {"start": 4_000_000, "duration": 3_000_000},
                            "target_timerange": {"start": 0, "duration": 3_000_000},
                            "volume": 0.9,
                            "mute": False,
                            "clip": {
                                "scale": {"x": 1.25, "y": 1.25},
                                "transform": {"x": 0.1, "y": -0.05},
                                "rotation": 5.0,
                            },
                            "common_keyframes": [
                                {"keyframe_property": "KFTypePositionX", "keyframe_list": []}
                            ],
                        },
                        {
                            "id": "seg-2",
                            "material_id": m2_id,
                            "source_timerange": {"start": 2_000_000, "duration": 3_000_000},
                            "target_timerange": {"start": 3_000_000, "duration": 3_000_000},
                            "volume": 1.0,
                            "mute": False,
                            "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
                        },
                    ],
                },
                {
                    "id": "tt1",
                    "type": "text",
                    "segments": [
                        {
                            "id": "tseg-1",
                            "material_id": "tx-1",
                            "target_timerange": {"start": 500_000, "duration": 2_000_000},
                        }
                    ],
                },
            ],
        }
        draft_meta = {
            "draft_id": "ORIG-DRAFT-ID",
            "draft_name": "OrigDraft",
            "draft_fold_path": str(draft_dir),
            "draft_root_path": str(root),
            "tm_draft_modified": 1,
            "draft_materials": [
                {
                    "type": 0,
                    "value": [
                        {"id": "loc-1", "file_Path": "/Volumes/Old/raw_a.mov", "extra_info": "raw_a.mov", "width": 1920, "height": 1080, "duration": 20_000_000}
                    ],
                }
            ],
        }
        project_json = {
            "main_timeline_id": tl_id,
            "timelines": [{"id": tl_id, "name": "时间线01"}],
        }

        for p in (
            draft_dir / "draft_info.json",
            draft_dir / "draft_info.json.bak",
            draft_dir / "template-2.tmp",
            tl_dir / "draft_info.json",
            tl_dir / "draft_info.json.bak",
            tl_dir / "template-2.tmp",
        ):
            p.write_text(json.dumps(draft_info, ensure_ascii=False), encoding="utf-8")
        (draft_dir / "draft_meta_info.json").write_text(json.dumps(draft_meta, ensure_ascii=False), encoding="utf-8")
        (draft_dir / "Timelines" / "project.json").write_text(json.dumps(project_json, ensure_ascii=False), encoding="utf-8")
        return draft_dir

    def test_relink_individual_clips_handles_shared_material_and_audio_guard(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_dir = self._make_sample_draft(root, with_shared_material=True)
            graded_dir = root / "Graded"
            graded_dir.mkdir()

            # Shot 1: 0-handle 3s video-only Individual Clip (no audio!)
            g1 = graded_dir / "001_shot1_graded.mov"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=red:s=2048x1080:r=24:d=3",
                    "-c:v", "mpeg4", str(g1),
                ],
                check=True,
            )
            # Shot 2: 24-frame head/tail handles (5s total) with audio
            g2 = graded_dir / "002_shot2_graded.mov"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=green:s=2048x1080:r=24:d=5",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5",
                    "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(g2),
                ],
                check=True,
            )

            xml_path = root / "graded_roundtrip.xml"
            xml_path.write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="5">
  <sequence id="seq-1">
    <name>OrigDraft_Graded</name>
    <duration>144</duration>
    <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
    <media>
      <video>
        <format><samplecharacteristics><width>1920</width><height>1080</height></samplecharacteristics></format>
        <track>
          <clipitem id="c1">
            <name>001_shot1_graded.mov</name>
            <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
            <start>0</start><end>-1</end>
            <in>0</in><out>72</out>
            <file id="f1">
              <name>001_shot1_graded.mov</name>
              <pathurl>file://{g1.as_posix()}</pathurl>
              <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
              <duration>72</duration>
            </file>
          </clipitem>
          <transitionitem>
            <start>60</start><end>84</end>
            <alignment>center</alignment>
          </transitionitem>
          <clipitem id="c2">
            <name>002_shot2_graded.mov</name>
            <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
            <start>-1</start><end>144</end>
            <in>12</in><out>84</out>
            <file id="f2">
              <name>002_shot2_graded.mov</name>
              <pathurl>file://{g2.as_posix()}</pathurl>
              <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
              <duration>120</duration>
            </file>
          </clipitem>
        </track>
      </video>
    </media>
  </sequence>
</xmeml>""",
                encoding="utf-8",
            )

            preview = preview_graded_relink(draft_dir, xml_path, probe_media=True)
            self.assertEqual(preview["total_segments"], 2)
            self.assertEqual(preview["matched_count"], 2)
            self.assertEqual(preview["online_count"], 2)
            self.assertEqual(preview["audio_preserve_count"], 1)  # shot 1 has no audio in graded clip

            out_root = root / "Exports"
            res = relink_graded_xml_to_draft(
                draft_dir,
                xml_path,
                output_dir=out_root,
                new_draft_name="OrigDraft_调色回批",
                probe_media=True,
                reset_transform=False,
                preserve_audio=True,
                copy_media=False,
                relink_mode="replace",
            )
            new_dir = Path(res["new_draft_dir"])
            self.assertTrue(new_dir.is_dir())
            self.assertEqual(res["matched_count"], 2)
            self.assertEqual(res["audio_preserved_count"], 1)

            # Verify root & Timelines copies are identical
            root_info = json.loads((new_dir / "draft_info.json").read_text(encoding="utf-8"))
            bak_info = json.loads((new_dir / "draft_info.json.bak").read_text(encoding="utf-8"))
            tmp_info = json.loads((new_dir / "template-2.tmp").read_text(encoding="utf-8"))
            tl_info = json.loads((new_dir / "Timelines/TL-MAIN-001/draft_info.json").read_text(encoding="utf-8"))
            self.assertEqual(root_info, bak_info)
            self.assertEqual(root_info, tmp_info)
            self.assertEqual(root_info, tl_info)

            # Original draft was NOT touched
            orig_info = json.loads((draft_dir / "draft_info.json").read_text(encoding="utf-8"))
            self.assertEqual(orig_info["materials"]["videos"][0]["path"], "/Volumes/Old/raw_a.mov")

            # Verify 1-to-1 material split, handles source_timerange, preserved transform & subtitle
            v_segs = root_info["tracks"][0]["segments"]
            self.assertNotEqual(v_segs[0]["material_id"], v_segs[1]["material_id"])
            mats_by_id = {m["id"]: m for m in root_info["materials"]["videos"]}
            self.assertEqual(Path(mats_by_id[v_segs[0]["material_id"]]["path"]).resolve(), g1.resolve())
            self.assertEqual(Path(mats_by_id[v_segs[1]["material_id"]]["path"]).resolve(), g2.resolve())
            self.assertEqual(v_segs[0]["source_timerange"]["start"], 0)
            self.assertEqual(v_segs[1]["source_timerange"]["start"], 1_000_000)  # 24 frames @ 24fps
            self.assertEqual(v_segs[0]["clip"]["scale"]["x"], 1.25)  # transform preserved
            self.assertEqual(v_segs[0]["volume"], 0.0)  # muted because original audio moved to audio track
            self.assertEqual(len(root_info["materials"]["texts"]), 1)  # subtitle preserved
            audio_tracks = [t for t in root_info["tracks"] if t["type"] == "audio"]
            self.assertEqual(len(audio_tracks), 1)
            self.assertEqual(audio_tracks[0]["segments"][0]["volume"], 0.9)

            # Verify default CLI behavior copies graded media into Resources/local with placeholder path
            res_reset_dir = root / "ExportsReset"
            rc = cli_main(
                [
                    "relink-xml",
                    str(draft_dir),
                    "--xml", str(xml_path),
                    "-o", str(res_reset_dir),
                    "--name", "ResetTest",
                    "--mode", "replace",
                    "--reset-transform",
                    "--no-preserve-audio",
                ]
            )
            self.assertEqual(rc, 0)
            reset_info = json.loads((res_reset_dir / "ResetTest" / "draft_info.json").read_text(encoding="utf-8"))
            self.assertEqual(reset_info["tracks"][0]["segments"][0]["clip"]["scale"]["x"], 1.0)
            self.assertEqual(len([t for t in reset_info["tracks"] if t["type"] == "audio"]), 0)
            reset_mats = {m["id"]: m for m in reset_info["materials"]["videos"]}
            seg0_mat_id = reset_info["tracks"][0]["segments"][0]["material_id"]
            copied_path = reset_mats[seg0_mat_id]["path"]
            self.assertTrue(copied_path.startswith("##_draftpath_placeholder_"))
            self.assertIn("/Resources/local/", copied_path)
            local_files = list((res_reset_dir / "ResetTest" / "Resources" / "local").glob("*_001_shot1_graded.mov"))
            self.assertEqual(len(local_files), 1)

    def test_stacked_track_relink_multitrack_occlusion_and_audio_effects(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_dir = root / "MultiTrackDraft"
            tl_id = "TL-MT-001"
            tl_dir = draft_dir / "Timelines" / tl_id
            tl_dir.mkdir(parents=True)

            draft_info = {
                "id": tl_id,
                "fps": 24.0,
                "duration": 6_000_000,
                "canvas_config": {"width": 1920, "height": 1080},
                "render_index_track_mode_on": True,
                "materials": {
                    "videos": [
                        {"id": "m-v1-a", "local_material_id": "loc-v1-a", "type": "video", "path": "/Old/v1_a.mov", "material_name": "v1_a.mov", "duration": 10_000_000, "width": 1920, "height": 1080, "has_audio": True},
                        {"id": "m-v1-b", "local_material_id": "loc-v1-b", "type": "video", "path": "/Old/v1_b.mov", "material_name": "v1_b.mov", "duration": 10_000_000, "width": 1920, "height": 1080, "has_audio": True},
                        {"id": "m-v2-a", "local_material_id": "loc-v2-a", "type": "video", "path": "/Old/v2_a.mov", "material_name": "v2_a.mov", "duration": 10_000_000, "width": 1920, "height": 1080, "has_audio": False},
                        {"id": "m-logo", "local_material_id": "loc-logo", "type": "photo", "path": "/Old/logo.png", "material_name": "logo.png", "duration": 5_000_000, "width": 400, "height": 200, "has_audio": False},
                        {"id": "m-v3-ov", "local_material_id": "loc-v3-ov", "type": "photo", "path": "/Old/frame.png", "material_name": "frame.png", "duration": 6_000_000, "width": 1920, "height": 1080, "has_audio": False},
                    ],
                    "speeds": [{"id": "spd-1", "type": "speed", "speed": 1.0}],
                    "audio_fades": [{"id": "fade-1", "type": "audio_fade", "fade_in_duration": 200_000}],
                    "audio_effects": [{"id": "ae-1", "type": "audio_effect", "name": "VocalClean"}],
                    "texts": [{"id": "tx-1", "type": "subtitle", "content": json.dumps({"text": "字幕层"})}],
                    "video_effects": [{"id": "fx-1", "type": "video_effect", "name": "Grain"}],
                },
                "tracks": [
                    {
                        "id": "tr-v1",
                        "type": "video",
                        "is_default_name": True,
                        "segments": [
                            {
                                "id": "seg-v1-a",
                                "material_id": "m-v1-a",
                                "source_timerange": {"start": 1_000_000, "duration": 3_000_000},
                                "target_timerange": {"start": 0, "duration": 3_000_000},
                                "volume": 0.85,
                                "extra_material_refs": ["spd-1", "fade-1", "ae-1"],
                                "common_keyframes": [
                                    {"id": "kf-pos", "keyframe_property": "KFTypePositionX", "keyframe_list": [{"id": "p1", "time_offset": 0, "values": [0.1]}]},
                                    {"id": "kf-vol", "keyframe_property": "KFTypeVolume", "keyframe_list": [{"id": "v1", "time_offset": 0, "values": [0.85]}]},
                                ],
                            },
                            {
                                "id": "seg-v1-b",
                                "material_id": "m-v1-b",
                                "source_timerange": {"start": 2_000_000, "duration": 3_000_000},
                                "target_timerange": {"start": 3_000_000, "duration": 3_000_000},
                                "volume": 1.0,
                            },
                        ],
                    },
                    {
                        "id": "tr-v2",
                        "type": "video",
                        "flag": 2,
                        "is_default_name": True,
                        "segments": [
                            {
                                "id": "seg-v2-a",
                                "material_id": "m-v2-a",
                                "render_index": 1,
                                "track_render_index": 1,
                                "source_timerange": {"start": 0, "duration": 2_000_000},
                                "target_timerange": {"start": 500_000, "duration": 2_000_000},
                                "volume": 0.0,
                            },
                            {
                                "id": "seg-v2-logo",
                                "material_id": "m-logo",
                                "render_index": 1,
                                "track_render_index": 1,
                                "source_timerange": {"start": 0, "duration": 1_500_000},
                                "target_timerange": {"start": 3_500_000, "duration": 1_500_000},
                                "volume": 0.0,
                            },
                        ],
                    },
                    {
                        "id": "tr-v3-unmatched",
                        "type": "video",
                        "flag": 2,
                        "is_default_name": True,
                        "segments": [
                            {
                                "id": "seg-v3-ov",
                                "material_id": "m-v3-ov",
                                "render_index": 2,
                                "track_render_index": 2,
                                "source_timerange": {"start": 0, "duration": 6_000_000},
                                "target_timerange": {"start": 0, "duration": 6_000_000},
                            }
                        ],
                    },
                    {
                        "id": "tr-fx",
                        "type": "effect",
                        "segments": [
                            {"id": "seg-fx", "material_id": "fx-1", "render_index": 3, "track_render_index": 3, "target_timerange": {"start": 0, "duration": 6_000_000}}
                        ],
                    },
                    {
                        "id": "tr-txt",
                        "type": "text",
                        "segments": [
                            {"id": "seg-txt", "material_id": "tx-1", "render_index": 4, "track_render_index": 4, "target_timerange": {"start": 0, "duration": 2_000_000}}
                        ],
                    },
                ],
            }
            draft_meta = {
                "draft_id": "MT-ORIG-ID",
                "draft_name": "MultiTrackDraft",
                "draft_fold_path": str(draft_dir),
                "draft_root_path": str(root),
                "draft_materials": [{"type": 0, "value": []}],
            }
            vs_json = {"draft_materials": [], "draft_virtual_store": [{"type": 0, "value": []}, {"type": 1, "value": []}, {"type": 2, "value": []}]}
            proj_json = {"main_timeline_id": tl_id, "timelines": [{"id": tl_id, "name": "时间线01"}]}

            for p in (
                draft_dir / "draft_info.json",
                draft_dir / "draft_info.json.bak",
                draft_dir / "template-2.tmp",
                tl_dir / "draft_info.json",
                tl_dir / "draft_info.json.bak",
                tl_dir / "template-2.tmp",
            ):
                p.write_text(json.dumps(draft_info, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "draft_meta_info.json").write_text(json.dumps(draft_meta, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "draft_virtual_store.json").write_text(json.dumps(vs_json, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "Timelines" / "project.json").write_text(json.dumps(proj_json, ensure_ascii=False), encoding="utf-8")

            graded_dir = root / "Graded"
            graded_dir.mkdir()
            g_v1a = graded_dir / "g_v1a.mov"
            g_v1b = graded_dir / "g_v1b.mov"
            g_v2a = graded_dir / "g_v2a.mov"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=1920x1080:r=24:d=3", "-c:v", "mpeg4", str(g_v1a)], check=True)
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=1920x1080:r=24:d=7", "-c:v", "mpeg4", str(g_v1b)], check=True)
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=green:s=1920x1080:r=24:d=2", "-c:v", "mpeg4", str(g_v2a)], check=True)

            xml_path = root / "mt_graded.xml"
            xml_path.write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="5">
  <sequence id="seq-mt">
    <name>MT</name>
    <duration>144</duration>
    <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
    <media>
      <video>
        <format><samplecharacteristics><width>1920</width><height>1080</height></samplecharacteristics></format>
        <track>
          <clipitem id="c1a">
            <name>g_v1a.mov</name><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
            <start>0</start><end>72</end><in>0</in><out>72</out>
            <file id="f1"><name>g_v1a.mov</name><pathurl>file://{g_v1a.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration></file>
          </clipitem>
          <clipitem id="c1b">
            <name>g_v1b.mov</name><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
            <start>72</start><end>144</end><in>48</in><out>120</out>
            <file id="f2"><name>g_v1b.mov</name><pathurl>file://{g_v1b.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>168</duration></file>
          </clipitem>
        </track>
        <track>
          <clipitem id="c2a">
            <name>g_v2a.mov</name><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
            <start>12</start><end>60</end><in>0</in><out>48</out>
            <file id="f3"><name>g_v2a.mov</name><pathurl>file://{g_v2a.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>48</duration></file>
          </clipitem>
        </track>
      </video>
    </media>
  </sequence>
</xmeml>""",
                encoding="utf-8",
            )

            out_root = root / "OutStacked"
            res = relink_graded_xml_to_draft(
                draft_dir,
                xml_path,
                output_dir=out_root,
                new_draft_name="MultiTrack_Stacked",
                probe_media=True,
                copy_media=True,
                relink_mode="stack",
            )
            self.assertEqual(res["relink_mode"], "stack")
            self.assertEqual(res["matched_count"], 3)
            self.assertEqual(res["stacked_tracks_count"], 2)  # V1 & V2 cloned; V3 left untouched

            new_dir = Path(res["new_draft_dir"])
            out_info = json.loads((new_dir / "draft_info.json").read_text(encoding="utf-8"))
            tracks = out_info["tracks"]
            # Expect: V1(hidden), V1_graded, V2(hidden), V2_graded, V3(untouched), effect, text
            self.assertEqual([t["type"] for t in tracks], ["video", "video", "video", "video", "video", "effect", "text"])

            t_v1, t_v1g, t_v2, t_v2g, t_v3, t_fx, t_txt = tracks
            # Original V1 fully matched -> whole track hidden (attribute |= 2);
            # Original V2 partially matched (has unmatched PNG logo) -> track stays visible, only matched seg hidden via alpha=0.0;
            # Original V3 untouched & visible
            self.assertEqual(t_v1.get("attribute"), 2)
            self.assertEqual(t_v1["segments"][0].get("track_attribute"), 2)
            self.assertEqual(t_v2.get("attribute", 0), 0)
            self.assertEqual(t_v2["segments"][0]["clip"]["alpha"], 0.0)
            self.assertEqual(t_v2["segments"][0].get("visible"), False)  # no audio -> also disabled
            self.assertEqual(t_v2["segments"][1]["material_id"], "m-logo")
            self.assertNotEqual(t_v2["segments"][1].get("visible"), False)
            self.assertEqual(t_v3.get("attribute", 0), 0)

            # Strict interleaved render_index order: 0 < 1 < 2 < 3 < 4 < fx < txt
            self.assertEqual(t_v1g["flag"], 2)
            self.assertEqual(t_v1g["segments"][0]["render_index"], 1)
            self.assertEqual(t_v2["segments"][0]["render_index"], 2)
            self.assertEqual(t_v2g["segments"][0]["render_index"], 3)
            self.assertEqual(t_v3["segments"][0]["render_index"], 4)
            self.assertGreater(t_fx["segments"][0]["render_index"], 4)
            self.assertGreater(t_txt["segments"][0]["render_index"], 4)

            # Original V1 keeps full audio & advanced audio effects + KFTypeVolume intact
            orig_s1 = t_v1["segments"][0]
            self.assertEqual(orig_s1["volume"], 0.85)
            self.assertEqual(orig_s1["extra_material_refs"], ["spd-1", "fade-1", "ae-1"])
            self.assertEqual([k["keyframe_property"] for k in orig_s1["common_keyframes"]], ["KFTypePositionX", "KFTypeVolume"])

            # Upper graded V1 is visible, muted, drops audio_fades/audio_effects/KFTypeVolume, clones visual KF with new UUID
            g_s1 = t_v1g["segments"][0]
            self.assertEqual(g_s1["volume"], 0.0)
            self.assertIsNone(g_s1.get("track_attribute"))
            self.assertEqual(len(g_s1["extra_material_refs"]), 1)  # only cloned speed
            self.assertNotEqual(g_s1["extra_material_refs"][0], "spd-1")
            self.assertEqual([k["keyframe_property"] for k in g_s1["common_keyframes"]], ["KFTypePositionX"])
            self.assertNotEqual(g_s1["common_keyframes"][0]["id"], "kf-pos")

            # V1 second shot has 2s (48f) handle -> source_timerange.start == 2_000_000 us
            self.assertEqual(t_v1g["segments"][1]["source_timerange"]["start"], 2_000_000)

            # V2 graded track ONLY contains matched graded clip (no unmatched/offline PNG logo placeholder!)
            self.assertEqual(len(t_v2g["segments"]), 1)
            self.assertEqual(t_v2g["segments"][0]["volume"], 0.0)

            # Unique track IDs and segment IDs across the whole timeline
            all_tr_ids = [t["id"] for t in tracks]
            all_seg_ids = [s["id"] for t in tracks for s in t["segments"]]
            self.assertEqual(len(all_tr_ids), len(set(all_tr_ids)))
            self.assertEqual(len(all_seg_ids), len(set(all_seg_ids)))

            # Virtual store updated with 3 new local_material_ids
            vs_out = json.loads((new_dir / "draft_virtual_store.json").read_text(encoding="utf-8"))
            vs_ids = [x["child_id"] for x in vs_out["draft_virtual_store"][1]["value"]]
            self.assertEqual(len(vs_ids), 3)

            # Graded files staged in Resources/local/
            mats = {m["id"]: m for m in out_info["materials"]["videos"]}
            self.assertTrue(mats[g_s1["material_id"]]["path"].startswith("##_draftpath_placeholder_"))
            self.assertIn("/Resources/local/", mats[g_s1["material_id"]]["path"])

    def test_compound_clip_1_to_many_stacked_relink(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_dir = root / "CompoundDraft"
            tl_id = "TL-COMP-001"
            tl_dir = draft_dir / "Timelines" / tl_id
            tl_dir.mkdir(parents=True)

            draft_info = {
                "id": tl_id,
                "fps": 24.0,
                "duration": 6_000_000,
                "canvas_config": {"width": 1920, "height": 1080},
                "materials": {
                    "videos": [
                        {"id": "m-normal", "local_material_id": "loc-n", "type": "video", "path": "/Old/n.mov", "material_name": "n.mov", "duration": 6_000_000, "width": 1920, "height": 1080, "has_audio": False},
                        {"id": "m-comp", "local_material_id": "loc-c", "type": "combination", "path": "/Old/combo.mp4", "material_name": "复合片段3", "duration": 4_000_000, "width": 1920, "height": 1080, "has_audio": True},
                    ],
                    "drafts": [
                        {"id": "draft-comp-3", "name": "复合片段3", "draft": {"id": "SUB", "tracks": []}},
                    ],
                },
                "tracks": [
                    {
                        "id": "tr-v1",
                        "type": "video",
                        "is_default_name": True,
                        "segments": [
                            {
                                "id": "seg-n",
                                "material_id": "m-normal",
                                "source_timerange": {"start": 0, "duration": 2_000_000},
                                "target_timerange": {"start": 0, "duration": 2_000_000},
                                "volume": 1.0,
                            },
                            {
                                "id": "seg-comp",
                                "material_id": "m-comp",
                                "source_timerange": {"start": 0, "duration": 4_000_000},
                                "target_timerange": {"start": 2_000_000, "duration": 4_000_000},
                                "volume": 0.9,
                                "extra_material_refs": ["draft-comp-3"],
                            },
                        ],
                    }
                ],
            }
            draft_meta = {
                "draft_id": "COMP-ORIG-ID",
                "draft_name": "CompoundDraft",
                "draft_fold_path": str(draft_dir),
                "draft_root_path": str(root),
                "draft_materials": [{"type": 0, "value": []}],
            }
            vs_json = {"draft_materials": [], "draft_virtual_store": [{"type": 0, "value": []}, {"type": 1, "value": []}, {"type": 2, "value": []}]}
            proj_json = {"main_timeline_id": tl_id, "timelines": [{"id": tl_id, "name": "时间线01"}]}

            for p in (
                draft_dir / "draft_info.json",
                draft_dir / "draft_info.json.bak",
                draft_dir / "template-2.tmp",
                tl_dir / "draft_info.json",
                tl_dir / "draft_info.json.bak",
                tl_dir / "template-2.tmp",
            ):
                p.write_text(json.dumps(draft_info, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "draft_meta_info.json").write_text(json.dumps(draft_meta, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "draft_virtual_store.json").write_text(json.dumps(vs_json, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "Timelines" / "project.json").write_text(json.dumps(proj_json, ensure_ascii=False), encoding="utf-8")

            graded_dir = root / "Graded"
            graded_dir.mkdir()
            g_n = graded_dir / "001_n_graded.mov"
            g_c1 = graded_dir / "002_comp_sub1_graded.mov"
            g_c2 = graded_dir / "003_comp_sub2_graded.mov"
            for clip_path, color in ((g_n, "red"), (g_c1, "green"), (g_c2, "blue")):
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c={color}:s=1920x1080:r=24:d=3",
                        "-c:v", "mpeg4", str(clip_path),
                    ],
                    check=True,
                )

            xml_path = root / "graded_compound.xml"
            xml_path.write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<xmeml version="5">
  <sequence>
    <name>GradedCompound</name>
    <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
    <media>
      <video>
        <format><samplecharacteristics><width>1920</width><height>1080</height></samplecharacteristics></format>
        <track>
          <clipitem id="c1">
            <name>001_n_graded.mov</name>
            <start>0</start><end>48</end><in>0</in><out>48</out>
            <file id="f1"><name>001_n_graded.mov</name><pathurl>file://localhost{g_n}</pathurl>
              <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration>
            </file>
          </clipitem>
          <clipitem id="c2">
            <name>002_comp_sub1_graded.mov</name>
            <start>48</start><end>96</end><in>12</in><out>60</out>
            <file id="f2"><name>002_comp_sub1_graded.mov</name><pathurl>file://localhost{g_c1}</pathurl>
              <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration>
            </file>
          </clipitem>
          <clipitem id="c3">
            <name>003_comp_sub2_graded.mov</name>
            <start>96</start><end>144</end><in>0</in><out>48</out>
            <file id="f3"><name>003_comp_sub2_graded.mov</name><pathurl>file://localhost{g_c2}</pathurl>
              <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration>
            </file>
          </clipitem>
        </track>
      </video>
    </media>
  </sequence>
</xmeml>""",
                encoding="utf-8",
            )

            preview = preview_graded_relink(draft_dir, xml_path)
            self.assertEqual(preview["matched_count"], 2)
            self.assertEqual(preview["compound_expanded_count"], 1)
            self.assertEqual(preview["expanded_subclips_count"], 2)

            out_root = root / "Exports"
            res = relink_graded_xml_to_draft(draft_dir, xml_path, output_dir=out_root, relink_mode="stack")
            self.assertEqual(res["compound_expanded_count"], 1)
            self.assertEqual(res["expanded_subclips_count"], 2)

            out_info = json.loads((Path(res["new_draft_dir"]) / "draft_info.json").read_text(encoding="utf-8"))
            t_v1, t_v1g = out_info["tracks"]
            # Bottom track untouched & hidden; still has original 2 segments (including compound clip)
            self.assertEqual(t_v1["attribute"], 2)
            self.assertEqual(len(t_v1["segments"]), 2)
            self.assertEqual(t_v1["segments"][1]["extra_material_refs"], ["draft-comp-3"])

            # Upper graded track expanded 1 compound slot -> 2 graded sub-clips (total 3 segments)
            self.assertEqual(len(t_v1g["segments"]), 3)
            g_sub1, g_sub2 = t_v1g["segments"][1], t_v1g["segments"][2]
            self.assertNotIn("draft-comp-3", g_sub1.get("extra_material_refs") or [])
            self.assertNotIn("draft-comp-3", g_sub2.get("extra_material_refs") or [])
            self.assertEqual(g_sub1["target_timerange"], {"start": 2_000_000, "duration": 2_000_000})
            self.assertEqual(g_sub1["source_timerange"]["start"], 500_000)  # 12 frames @ 24fps
            self.assertEqual(g_sub2["target_timerange"], {"start": 4_000_000, "duration": 2_000_000})
            self.assertEqual(g_sub1["volume"], 0.0)
            self.assertEqual(g_sub2["volume"], 0.0)
            mats = {m["id"]: m for m in out_info["materials"]["videos"]}
            self.assertEqual(mats[g_sub1["material_id"]]["type"], "video")
            self.assertEqual(mats[g_sub2["material_id"]]["type"], "video")

    def test_exclude_disabled_keyframe_shift_and_handle_offset_compensation(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_dir = root / "EdgeDraft"
            tl_id = "TL-EDGE-001"
            tl_dir = draft_dir / "Timelines" / tl_id
            tl_dir.mkdir(parents=True)

            # Segment 0: keyframed clip originally starting at src=4.0s (96f), KF at 4.0s & 5.0s
            # Segment 1: excluded overlay clip (闪红.mov)
            # Segment 2: clip whose cut shifted -12f in Resolve (still covered by 24f handles)
            draft_info = {
                "id": tl_id,
                "fps": 24.0,
                "duration": 9_000_000,
                "canvas_config": {"width": 1440, "height": 1080},
                "materials": {
                    "videos": [
                        {"id": "m0", "local_material_id": "l0", "type": "video", "path": "/Old/a.mov", "material_name": "a.mov", "duration": 20_000_000, "width": 1920, "height": 1080, "has_audio": False},
                        {"id": "m1", "local_material_id": "l1", "type": "video", "path": "/Old/闪红.mov", "material_name": "闪红.mov", "duration": 10_000_000, "width": 1920, "height": 1080, "has_audio": False},
                        {"id": "m2", "local_material_id": "l2", "type": "video", "path": "/Old/053.mov", "material_name": "053.mov", "duration": 20_000_000, "width": 1920, "height": 1080, "has_audio": False},
                    ],
                },
                "tracks": [
                    {
                        "id": "tr-v1",
                        "type": "video",
                        "segments": [
                            {
                                "id": "s0",
                                "material_id": "m0",
                                "source_timerange": {"start": 4_000_000, "duration": 2_000_000},
                                "target_timerange": {"start": 0, "duration": 2_000_000},
                                "volume": 1.0,
                                "common_keyframes": [
                                    {
                                        "id": "kf-x",
                                        "property_type": "KFTypePositionX",
                                        "keyframe_list": [
                                            {"id": "p0", "time_offset": 4_000_000, "values": [0.5]},
                                            {"id": "p1", "time_offset": 5_000_000, "values": [0.0]},
                                        ],
                                    }
                                ],
                            },
                            {
                                "id": "s1",
                                "material_id": "m1",
                                "source_timerange": {"start": 0, "duration": 2_000_000},
                                "target_timerange": {"start": 2_000_000, "duration": 2_000_000},
                                "volume": 1.0,
                            },
                            {
                                "id": "s2",
                                "material_id": "m2",
                                "source_timerange": {"start": 3_000_000, "duration": 2_000_000},
                                "target_timerange": {"start": 4_000_000, "duration": 2_000_000},
                                "volume": 1.0,
                            },
                        ],
                    }
                ],
            }
            draft_meta = {
                "draft_id": "EDGE-ID",
                "draft_name": "EdgeDraft",
                "draft_fold_path": str(draft_dir),
                "draft_root_path": str(root),
                "draft_materials": [{"type": 0, "value": []}],
            }
            proj_json = {"main_timeline_id": tl_id, "timelines": [{"id": tl_id, "name": "时间线01"}]}
            for p in (
                draft_dir / "draft_info.json",
                draft_dir / "draft_info.json.bak",
                draft_dir / "template-2.tmp",
                tl_dir / "draft_info.json",
                tl_dir / "draft_info.json.bak",
                tl_dir / "template-2.tmp",
            ):
                p.write_text(json.dumps(draft_info, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "draft_meta_info.json").write_text(json.dumps(draft_meta, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "Timelines" / "project.json").write_text(json.dumps(proj_json, ensure_ascii=False), encoding="utf-8")

            graded_dir = root / "Graded"
            graded_dir.mkdir()
            g0 = graded_dir / "V1-0001_a.mov"
            g1 = graded_dir / "V1-0002_闪红.mov"
            g2 = graded_dir / "V1-0003_A003C0053.mov"
            for cp, col in ((g0, "red"), (g1, "yellow"), (g2, "blue")):
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={col}:s=1920x1080:r=24:d=4", "-c:v", "mpeg4", str(cp)],
                    check=True,
                )

            xml_path = root / "edge.xml"
            # Note: c0 has 24f handle (in=24, out=72); c1 is 闪红 (excluded); c_dis is disabled; c2 shifted -12f (start=84..132 vs JY 96..144) with 24f handle!
            xml_path.write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<xmeml version="5">
  <sequence>
    <name>EdgeSeq</name>
    <rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
    <media><video><format><samplecharacteristics><width>1440</width><height>1080</height></samplecharacteristics></format>
      <track>
        <clipitem id="c0">
          <name>a.MOV</name><enabled>TRUE</enabled>
          <start>0</start><end>48</end><in>24</in><out>72</out>
          <file id="f0"><name>V1-0001_a.mov</name><pathurl>file://{g0.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>96</duration></file>
        </clipitem>
        <clipitem id="c1">
          <name>闪红.mov</name><enabled>TRUE</enabled>
          <start>48</start><end>96</end><in>24</in><out>72</out>
          <file id="f1"><name>V1-0002_闪红.mov</name><pathurl>file://{g1.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>96</duration></file>
        </clipitem>
        <clipitem id="c_dis">
          <name>disabled_clip.mov</name><enabled>FALSE</enabled>
          <start>96</start><end>144</end><in>0</in><out>48</out>
          <file id="fdis"><name>disabled.mov</name><pathurl>file://{g1.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>96</duration></file>
        </clipitem>
        <clipitem id="c2">
          <name>A003C0053.MOV</name><enabled>TRUE</enabled>
          <start>84</start><end>132</end><in>24</in><out>72</out>
          <file id="f2"><name>V1-0003_A003C0053.mov</name><pathurl>file://{g2.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>96</duration></file>
        </clipitem>
      </track>
    </video></media>
  </sequence>
</xmeml>""",
                encoding="utf-8",
            )

            out_root = root / "Out"
            res = relink_graded_xml_to_draft(
                draft_dir,
                xml_path,
                output_dir=out_root,
                exclude_names=("闪红",),
                relink_mode="stack",
            )
            self.assertEqual(res["matched_count"], 2)  # c0 + c2; 闪红 excluded; c_dis ignored
            out_info = json.loads((Path(res["new_draft_dir"]) / "draft_info.json").read_text(encoding="utf-8"))
            mats = {m["id"]: m for m in out_info["materials"]["videos"]}
            t_v1, t_v1g = out_info["tracks"]
            # V1 had excluded 闪红 -> bottom V1 stays visible, matched s0 & s2 hidden via alpha=0, 闪红 untouched on V1
            self.assertEqual(t_v1.get("attribute", 0), 0)
            self.assertEqual(t_v1["segments"][0]["clip"]["alpha"], 0.0)
            self.assertEqual(mats[t_v1["segments"][1]["material_id"]]["path"], "/Old/闪红.mov")
            self.assertNotIn("alpha", t_v1["segments"][1].get("clip") or {})
            self.assertEqual(t_v1["segments"][2]["clip"]["alpha"], 0.0)
            # Upper graded track ONLY contains the 2 matched graded clips (zero excluded/offline items!)
            self.assertEqual(len(t_v1g["segments"]), 2)
            s0, s2 = t_v1g["segments"]
            # s0: source_timerange.start moved 4_000_000 -> 1_000_000 (-3_000_000), KFs shifted identically!
            self.assertEqual(s0["source_timerange"]["start"], 1_000_000)
            kf_pts = s0["common_keyframes"][0]["keyframe_list"]
            self.assertEqual([p["time_offset"] for p in kf_pts], [1_000_000, 2_000_000])
            # s2: shifted -12f in Resolve (84 vs 96) -> source_timerange.start compensated +12f (24 + 12 = 36f = 1_500_000 us)!
            self.assertEqual(s2["source_timerange"]["start"], 1_500_000)
            self.assertIn("V1-0003_A003C0053.mov", mats[s2["material_id"]]["material_name"])

    def test_editable_compound_clip_resynthesis_and_clear_video_algorithm_cache(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_dir = root / "EditableCompDraft"
            tl_id = "TL-ECOMP-001"
            tl_dir = draft_dir / "Timelines" / tl_id
            tl_dir.mkdir(parents=True)
            orig_sub_id = "SUB-ORIG-1234"
            orig_sub_dir = draft_dir / "subdraft" / orig_sub_id
            orig_sub_dir.mkdir(parents=True)

            inner_draft = {
                "id": orig_sub_id,
                "name": "复合片段A",
                "fps": 24.0,
                "duration": 4_000_000,
                "canvas_config": {"width": 1920, "height": 1080},
                "materials": {
                    "videos": [
                        {"id": "im-1", "local_material_id": "il-1", "type": "video", "path": "/Old/inner1.mov", "material_name": "inner1.mov", "duration": 6_000_000, "width": 1920, "height": 1080, "has_audio": True},
                        {"id": "im-2", "local_material_id": "il-2", "type": "video", "path": "/Old/inner2.mov", "material_name": "inner2.mov", "duration": 6_000_000, "width": 1920, "height": 1080, "has_audio": False},
                        {"id": "im-logo", "local_material_id": "il-3", "type": "photo", "path": "/Old/inner_logo.png", "material_name": "inner_logo.png", "duration": 2_000_000, "width": 400, "height": 200, "has_audio": False},
                    ]
                },
                "tracks": [
                    {
                        "id": "itr-v1",
                        "type": "video",
                        "segments": [
                            {"id": "iseg-1", "material_id": "im-1", "source_timerange": {"start": 0, "duration": 2_000_000}, "target_timerange": {"start": 0, "duration": 2_000_000}, "volume": 1.0},
                            {"id": "iseg-2", "material_id": "im-2", "source_timerange": {"start": 0, "duration": 1_000_000}, "target_timerange": {"start": 2_000_000, "duration": 1_000_000}, "volume": 1.0},
                            {"id": "iseg-logo", "material_id": "im-logo", "source_timerange": {"start": 0, "duration": 1_000_000}, "target_timerange": {"start": 3_000_000, "duration": 1_000_000}, "volume": 0.0},
                        ],
                    }
                ],
            }
            (orig_sub_dir / "draft_content.json").write_text(json.dumps(inner_draft, ensure_ascii=False), encoding="utf-8")
            (orig_sub_dir / "sub_draft_config.json").write_text(json.dumps({"id": orig_sub_id, "project_id": orig_sub_id, "name": "复合片段A"}, ensure_ascii=False), encoding="utf-8")

            draft_info = {
                "id": tl_id,
                "fps": 24.0,
                "duration": 6_000_000,
                "canvas_config": {"width": 1920, "height": 1080},
                "materials": {
                    "videos": [
                        {
                            "id": "m-optflow",
                            "local_material_id": "loc-of",
                            "type": "video",
                            "path": "/Old/slowmo.mov",
                            "material_name": "slowmo.mov",
                            "duration": 6_000_000,
                            "width": 1920,
                            "height": 1080,
                            "has_audio": False,
                            "video_algorithm": {
                                "algorithms": [{"type": "ComplementFrame"}],
                                "path": "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/Resources/videoAlg/old_proxy_cache.mp4",
                                "complement_frame_config": {"mode": "optical_flow"},
                            },
                        },
                        {
                            "id": "m-comp",
                            "local_material_id": "loc-c",
                            "type": "video",
                            "path": "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/Resources/combination/old_combo_video.mp4",
                            "material_name": "复合片段A",
                            "duration": 4_000_000,
                            "width": 1920,
                            "height": 1080,
                            "has_audio": True,
                        },
                    ],
                    "drafts": [
                        {
                            "id": "draft-ref-A",
                            "type": "combination",
                            "combination_id": "COMB-ORIG-1",
                            "draft_file_path": f"##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/subdraft/{orig_sub_id}/draft_content.json",
                            "draft_cover_path": f"##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/subdraft/{orig_sub_id}/draft_cover.jpg",
                            "draft_config_path": f"##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/subdraft/{orig_sub_id}/sub_draft_config.json",
                            "draft": inner_draft,
                        }
                    ],
                },
                "tracks": [
                    {
                        "id": "tr-v1",
                        "type": "video",
                        "segments": [
                            {"id": "seg-of", "material_id": "m-optflow", "source_timerange": {"start": 0, "duration": 2_000_000}, "target_timerange": {"start": 0, "duration": 2_000_000}, "volume": 0.0},
                            {"id": "seg-comp", "material_id": "m-comp", "source_timerange": {"start": 0, "duration": 4_000_000}, "target_timerange": {"start": 2_000_000, "duration": 4_000_000}, "volume": 1.0, "extra_material_refs": ["draft-ref-A"]},
                        ],
                    }
                ],
            }
            draft_meta = {"draft_id": "EC-ID", "draft_name": "EditableCompDraft", "draft_fold_path": str(draft_dir), "draft_root_path": str(root), "draft_materials": [{"type": 0, "value": []}]}
            proj_json = {"main_timeline_id": tl_id, "timelines": [{"id": tl_id, "name": "时间线01"}]}
            for p in (draft_dir / "draft_info.json", draft_dir / "draft_info.json.bak", draft_dir / "template-2.tmp", tl_dir / "draft_info.json", tl_dir / "draft_info.json.bak", tl_dir / "template-2.tmp"):
                p.write_text(json.dumps(draft_info, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "draft_meta_info.json").write_text(json.dumps(draft_meta, ensure_ascii=False), encoding="utf-8")
            (draft_dir / "Timelines" / "project.json").write_text(json.dumps(proj_json, ensure_ascii=False), encoding="utf-8")

            graded_dir = root / "Graded"
            graded_dir.mkdir()
            g_of = graded_dir / "g_slowmo.mov"
            g_i1 = graded_dir / "g_inner1.mov"
            g_i2 = graded_dir / "g_inner2.mov"
            for cp, col in ((g_of, "red"), (g_i1, "green"), (g_i2, "blue")):
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={col}:s=1920x1080:r=24:d=3", "-c:v", "mpeg4", str(cp)], check=True)

            xml_path = root / "ecomp.xml"
            xml_path.write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<xmeml version="5"><sequence><name>EComp</name><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>
<media><video><format><samplecharacteristics><width>1920</width><height>1080</height></samplecharacteristics></format>
<track>
  <clipitem id="c0"><name>g_slowmo.mov</name><start>0</start><end>48</end><in>0</in><out>48</out>
    <file id="f0"><name>g_slowmo.mov</name><pathurl>file://{g_of.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration></file>
  </clipitem>
  <clipitem id="c1"><name>g_inner1.mov</name><start>48</start><end>96</end><in>12</in><out>60</out>
    <file id="f1"><name>g_inner1.mov</name><pathurl>file://{g_i1.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration></file>
  </clipitem>
  <clipitem id="c2"><name>g_inner2.mov</name><start>96</start><end>120</end><in>0</in><out>24</out>
    <file id="f2"><name>g_inner2.mov</name><pathurl>file://{g_i2.as_posix()}</pathurl><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><duration>72</duration></file>
  </clipitem>
</track></video></media></sequence></xmeml>""",
                encoding="utf-8",
            )

            out_root = root / "Out"
            res = relink_graded_xml_to_draft(draft_dir, xml_path, output_dir=out_root, relink_mode="stack")
            new_dir = Path(res["new_draft_dir"])
            out_info = json.loads((new_dir / "draft_info.json").read_text(encoding="utf-8"))
            mats = {m["id"]: m for m in out_info["materials"]["videos"]}
            drafts_by_id = {d["id"]: d for d in out_info["materials"]["drafts"]}

            t_v1, t_v1g = out_info["tracks"]
            # 1) Stale optical-flow video_algorithm cache cleared on graded slowmo clip
            g_of_mat = mats[t_v1g["segments"][0]["material_id"]]
            self.assertEqual(g_of_mat["video_algorithm"]["path"], "")
            self.assertTrue(any("ComplementFrame" in w for w in res["warnings"]))

            # 2) Compound clip was RE-SYNTHESIZED as an editable compound clip (NOT flattened into 2 loose clips!)
            self.assertEqual(len(t_v1g["segments"]), 2)
            comp_seg = t_v1g["segments"][1]
            new_dref = next(r for r in comp_seg["extra_material_refs"] if r in drafts_by_id)
            self.assertNotEqual(new_dref, "draft-ref-A")
            # Stale combination pre-render mp4 cache cleared
            self.assertEqual(mats[comp_seg["material_id"]]["path"], "")

            # 3) Verify inner compound draft JSON + subdraft/<NEW_SUB>/ files on disk
            new_dentry = drafts_by_id[new_dref]
            new_sub_id = new_dentry["draft"]["id"]
            self.assertNotEqual(new_sub_id, orig_sub_id)
            sub_json_path = new_dir / "subdraft" / new_sub_id / "draft_content.json"
            self.assertTrue(sub_json_path.is_file())
            self.assertTrue((new_dir / "subdraft" / new_sub_id / "sub_draft_config.json").is_file())
            sub_data = json.loads(sub_json_path.read_text(encoding="utf-8"))
            # Inside the editable compound clip: inner V1 stays visible (has ungraded logo), inner V1 调色回批 has ONLY the 2 graded clips!
            inner_v1, inner_v1g = sub_data["tracks"]
            self.assertEqual(inner_v1.get("attribute", 0), 0)
            self.assertEqual(len(inner_v1g["segments"]), 2)
            self.assertEqual(inner_v1g["segments"][0]["source_timerange"]["start"], 500_000)  # 12f handle!


if __name__ == "__main__":
    unittest.main()
