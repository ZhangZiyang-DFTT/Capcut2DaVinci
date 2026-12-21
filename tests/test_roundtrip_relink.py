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
            <in>24</in><out>96</out>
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


if __name__ == "__main__":
    unittest.main()
