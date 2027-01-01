"""Unit and integration tests for Capcut2DaVinci."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from capcut2davinci.cli import main as cli_main
from capcut2davinci.exporters.aaf_export import export_aaf
from capcut2davinci.exporters.fcp7_xml import export_fcp7_xml
from capcut2davinci.loader import EncryptedDraftError, discover_draft_timelines, read_json_file
from capcut2davinci.parser import parse_draft_to_timeline


class TestRealSampleDraft(unittest.TestCase):
    SAMPLE_DIR = REPO_ROOT / "samples" / "12月17日"

    def test_sample_december_17_end_to_end(self) -> None:
        if not self.SAMPLE_DIR.is_dir():
            self.skipTest("Sample directory not present")

        loaded = discover_draft_timelines(self.SAMPLE_DIR, auto_decrypt=False)
        self.assertEqual(loaded.draft_name, "12月17日")
        main_tl = next(t for t in loaded.timelines if t.is_main)
        raw = read_json_file(main_tl.json_path, auto_decrypt=False)

        tl = parse_draft_to_timeline(
            raw,
            probe_media=True,
            draft_name_override=loaded.draft_name,
            draft_dir=str(loaded.draft_dir),
        )
        self.assertEqual(tl.width, 2926)
        self.assertEqual(tl.height, 1582)
        self.assertEqual(tl.fps, 24.0)
        self.assertFalse(tl.ntsc)
        self.assertEqual(len(tl.media), 5)  # 9 material IDs deduplicated to 5 unique files

        video_tracks = [t for t in tl.tracks if t.track_type == "video"]
        self.assertEqual(len(video_tracks), 2)
        self.assertEqual(len(video_tracks[0].segments), 7)
        self.assertEqual(len(video_tracks[1].segments), 2)

        # Ensure 1us jitter on seg 4 and seg 5 did NOT trigger fake speed change
        for seg in video_tracks[0].segments:
            self.assertTrue(seg.speed.is_normal(), f"Unexpected speed on {seg.segment_id}")

        with tempfile.TemporaryDirectory() as tmp:
            out_xml = Path(tmp) / "12月17日.xml"
            export_fcp7_xml(tl, out_xml)
            tree = ET.parse(out_xml)
            root = tree.getroot()
            self.assertEqual(root.tag, "xmeml")
            self.assertEqual(root.attrib.get("version"), "5")

            seq = root.find("sequence")
            self.assertIsNotNone(seq)
            self.assertEqual(seq.findtext("duration"), "574")
            self.assertEqual(seq.findtext("rate/timebase"), "24")
            self.assertEqual(seq.findtext("rate/ntsc"), "FALSE")

            v_tracks = seq.findall("media/video/track")
            self.assertEqual(len(v_tracks), 2)
            v1_clips = v_tracks[0].findall("clipitem")
            v2_clips = v_tracks[1].findall("clipitem")
            self.assertEqual(len(v1_clips), 7)
            self.assertEqual(len(v2_clips), 2)

            # Verify continuity on V1 (0 -> 201 -> 260 -> 332 -> 464 -> 480 -> 538 -> 574)
            expected_v1 = [(0, 201), (201, 260), (260, 332), (332, 464), (464, 480), (480, 538), (538, 574)]
            actual_v1 = [(int(c.findtext("start")), int(c.findtext("end"))) for c in v1_clips]
            self.assertEqual(actual_v1, expected_v1)

            # Verify unique full <file> definitions (pathurl present) == 5 and Resolve-native file:/// URLs
            full_files = [f for f in root.findall(".//file") if f.find("pathurl") is not None]
            self.assertEqual(len(full_files), 5)
            for ff_elem in full_files:
                self.assertTrue((ff_elem.findtext("pathurl") or "").startswith("file:///"))
                self.assertIsNotNone(ff_elem.find("timecode"))

            self.assertIsNotNone(v1_clips[0].findtext("masterclipid"))
            # If the grading proxy files exist on disk, verify embedded timecode & reel metadata
            f1 = full_files[0]
            first_asset = next(iter(tl.media.values()))
            if first_asset.probed:
                self.assertEqual(f1.findtext("name"), Path(first_asset.path).name)
                self.assertEqual(f1.findtext("timecode/string"), first_asset.timecode)
                self.assertEqual(f1.findtext("timecode/reel/name"), first_asset.reel_name)

            # Verify Basic Motion scale filter on V1 clip 2 (~120.6092) and V2 clip 1 (123.0)
            v1_c2_scale = v1_clips[1].findtext("filter/effect[effectid='basic']/parameter[parameterid='scale']/value")
            self.assertIsNotNone(v1_c2_scale)
            self.assertAlmostEqual(float(v1_c2_scale), 120.6092, places=3)

            v2_c1_scale = v2_clips[0].findtext("filter/effect[effectid='basic']/parameter[parameterid='scale']/value")
            self.assertIsNotNone(v2_c1_scale)
            self.assertAlmostEqual(float(v2_c1_scale), 123.0, places=3)


class TestSyntheticFeatures(unittest.TestCase):
    def test_audio_transitions_transforms_speed_and_markers(self) -> None:
        # 29.97fps NTSC draft in nanoseconds to also test unit detection & NTSC
        ns = 1_000_000_000
        raw = {
            "id": "SYNTH-01",
            "name": "Synthetic Test",
            "fps": 29.97,
            "duration": 10 * ns,
            "canvas_config": {"width": 1920, "height": 1080},
            "materials": {
                "videos": [
                    {
                        "id": "vmat-1",
                        "type": "video",
                        "path": "/tmp/nonexistent_a.mov",
                        "material_name": "ClipA.mov",
                        "duration": 15 * ns,
                        "width": 1920,
                        "height": 1080,
                        "has_audio": True,
                    },
                    {
                        "id": "vmat-2",
                        "type": "video",
                        "path": "/tmp/nonexistent_b.mov",
                        "material_name": "ClipB.mov",
                        "duration": 15 * ns,
                        "width": 1920,
                        "height": 1080,
                        "has_audio": True,
                    },
                ],
                "audios": [
                    {
                        "id": "amat-1",
                        "type": "audio",
                        "path": "/tmp/bgm.mp3",
                        "material_name": "BGM.mp3",
                        "duration": 30 * ns,
                    }
                ],
                "transitions": [
                    {
                        "id": "trans-1",
                        "name": "叠化",
                        "duration": 1 * ns,
                        "is_overlap": True,
                        "effect_id": "eff-dissolve",
                        "resource_id": "res-dissolve",
                    },
                    {
                        "id": "trans-2",
                        "name": "炫酷运镜",
                        "duration": 1 * ns,
                        "is_overlap": True,
                        "effect_id": "eff-custom",
                        "resource_id": "res-custom",
                    },
                ],
                "speeds": [
                    {"id": "sp-1", "type": "speed", "speed": 1.0},
                    {"id": "sp-2", "type": "speed", "speed": 2.0},
                ],
                "audio_fades": [
                    {
                        "id": "fade-1",
                        "type": "audio_fade",
                        "fade_in_duration": 1 * ns,
                        "fade_out_duration": 2 * ns,
                    }
                ],
            },
            "tracks": [
                {
                    "id": "vt-1",
                    "type": "video",
                    "render_index": 0,
                    "segments": [
                        {
                            "id": "vseg-1",
                            "material_id": "vmat-1",
                            "source_timerange": {"start": 1 * ns, "duration": 4 * ns},
                            "target_timerange": {"start": 0, "duration": 4 * ns},
                            "clip": {
                                "scale": {"x": 1.5, "y": 1.5},
                                "transform": {"x": 0.2, "y": 0.4},
                                "rotation": 15.0,
                                "alpha": 0.8,
                            },
                            "volume": 0.9,
                            "extra_material_refs": ["sp-1", "trans-1"],
                            "common_keyframes": [
                                {
                                    "keyframe_property": "KFTypePositionX",
                                    "keyframe_list": [
                                        {"time_offset": 0, "values": [0.0]},
                                        {"time_offset": 2 * ns, "values": [0.5]},
                                    ],
                                }
                            ],
                        },
                        {
                            "id": "vseg-2",
                            "material_id": "vmat-2",
                            "source_timerange": {"start": 2 * ns, "duration": 6 * ns},
                            "target_timerange": {"start": 4 * ns, "duration": 3 * ns},
                            "speed": 2.0,
                            "mute": True,
                            "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
                            "extra_material_refs": ["sp-2", "trans-2"],
                        },
                        {
                            "id": "vseg-3",
                            "material_id": "vmat-1",
                            "source_timerange": {"start": 3 * ns, "duration": 3 * ns},
                            "target_timerange": {"start": 7 * ns, "duration": 3 * ns},
                            "reverse": True,
                            "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
                            "extra_material_refs": [],
                        },
                    ],
                },
                {
                    "id": "at-1",
                    "type": "audio",
                    "render_index": 0,
                    "segments": [
                        {
                            "id": "aseg-1",
                            "material_id": "amat-1",
                            "source_timerange": {"start": 0, "duration": 10 * ns},
                            "target_timerange": {"start": 0, "duration": 10 * ns},
                            "volume": 0.6,
                            "extra_material_refs": ["fade-1"],
                        }
                    ],
                },
                {"id": "st-1", "type": "sticker", "segments": []},
            ],
        }

        tl = parse_draft_to_timeline(raw, probe_media=False)
        self.assertEqual(tl.time_unit, "ns")
        self.assertTrue(tl.ntsc)
        self.assertEqual(len(tl.tracks), 2)  # video + audio (sticker warned and skipped)
        self.assertTrue(any("stickerx1" in w for w in tl.warnings))

        with tempfile.TemporaryDirectory() as tmp:
            out_xml = Path(tmp) / "synth.xml"
            export_fcp7_xml(tl, out_xml)
            root = ET.parse(out_xml).getroot()
            seq = root.find("sequence")

            self.assertEqual(seq.findtext("rate/timebase"), "30")
            self.assertEqual(seq.findtext("rate/ntsc"), "TRUE")

            v_track = seq.find("media/video/track")
            transitions = v_track.findall("transitionitem")
            self.assertEqual(len(transitions), 2)
            self.assertEqual(transitions[0].findtext("effect/effectid"), "Cross Dissolve")
            self.assertEqual(transitions[1].findtext("effect/effectid"), "Cross Dissolve")

            # Fallback marker for unmapped transition '炫酷运镜'
            markers = seq.findall("marker")
            self.assertTrue(any("炫酷运镜" in (m.findtext("name") or "") for m in markers))

            vclips = v_track.findall("clipitem")
            # Adjacent clips around transitions use -1 boundary markers
            self.assertEqual(vclips[0].findtext("end"), "-1")
            self.assertEqual(vclips[1].findtext("start"), "-1")
            self.assertEqual(vclips[1].findtext("end"), "-1")
            self.assertEqual(vclips[2].findtext("start"), "-1")

            # Transform & inverted Y center on clip 1
            center_vert = vclips[0].findtext(
                "filter/effect[effectid='basic']/parameter[parameterid='center']/keyframe/value/vert"
            )
            self.assertAlmostEqual(float(center_vert), -0.2, places=4)
            opacity_val = vclips[0].findtext("filter/effect[effectid='opacity']/parameter[parameterid='opacity']/value")
            self.assertAlmostEqual(float(opacity_val), 80.0, places=2)

            # Speed & Reverse on clip 2 and clip 3
            sp2 = vclips[1].findtext("filter/effect[effectid='timeremap']/parameter[parameterid='speed']/value")
            self.assertAlmostEqual(float(sp2), 200.0, places=2)
            rev3 = vclips[2].findtext("filter/effect[effectid='timeremap']/parameter[parameterid='reverse']/value")
            self.assertEqual(rev3, "TRUE")

            # Audio tracks: A1+A2 (embedded video stereo L/R) + A3+A4 (BGM stereo L/R)
            atracks = seq.findall("media/audio/track")
            self.assertEqual(len(atracks), 4)
            emb_l_clips = atracks[0].findall("clipitem")
            emb_r_clips = atracks[1].findall("clipitem")
            self.assertEqual(len(emb_l_clips), 3)
            self.assertEqual(len(emb_r_clips), 3)
            self.assertEqual(emb_l_clips[1].findtext("enabled"), "FALSE")  # vseg-2 mute=True
            self.assertEqual(len(atracks[0].findall("transitionitem")), 2)
            self.assertEqual(emb_l_clips[0].findtext("sourcetrack/trackindex"), "1")
            self.assertEqual(emb_r_clips[0].findtext("sourcetrack/trackindex"), "2")

            # Verify <link> pairing between video clip 1 and embedded audio L + R clips
            v1_links = [l.findtext("linkclipref") for l in vclips[0].findall("link")]
            self.assertIn(vclips[0].attrib["id"], v1_links)
            self.assertIn(emb_l_clips[0].attrib["id"], v1_links)
            self.assertIn(emb_r_clips[0].attrib["id"], v1_links)

            # Verify BGM audio fade keyframes (on A3 Left channel)
            bgm_kfs = atracks[2].findall(
                "clipitem/filter/effect[effectid='audiolevels']/parameter[parameterid='level']/keyframe"
            )
            self.assertEqual(len(bgm_kfs), 4)
            self.assertAlmostEqual(float(bgm_kfs[0].findtext("value")), 0.0, places=3)
            self.assertAlmostEqual(float(bgm_kfs[1].findtext("value")), 0.6, places=3)
            self.assertAlmostEqual(float(bgm_kfs[3].findtext("value")), 0.0, places=3)

    def test_real_audio_media_with_ffmpeg_and_ffprobe(self) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg/ffprobe not available")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            av_mov = tmp_path / "av_clip.mov"
            bgm_wav = tmp_path / "bgm.wav"

            # Generate real 3s video + 48kHz stereo PCM audio MOV with embedded timecode & reel
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=blue:s=1280x720:r=24:d=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
                    "-ac", "2", "-c:v", "mpeg4", "-c:a", "pcm_s16le",
                    "-timecode", "01:02:03:04",
                    "-movflags", "use_metadata_tags",
                    "-metadata", "reel_name=REEL_A01",
                    str(av_mov),
                ],
                check=True,
            )
            # Generate real 4s mono WAV BGM
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=4",
                    "-ac", "1", "-c:a", "pcm_s16le",
                    str(bgm_wav),
                ],
                check=True,
            )

            raw = {
                "id": "REAL-AUDIO-TEST",
                "name": "Real Audio Test",
                "fps": 24.0,
                "duration": 4_000_000,
                "canvas_config": {"width": 1280, "height": 720},
                "materials": {
                    "videos": [
                        {
                            "id": "v1",
                            "type": "video",
                            "path": str(av_mov),
                            "material_name": "av_clip.mov",
                            "duration": 3_000_000,
                            "width": 1280,
                            "height": 720,
                            "has_audio": False,  # Deliberately false to verify ffprobe overrides it!
                        }
                    ],
                    "audios": [
                        {
                            "id": "a1",
                            "type": "audio",
                            "path": str(bgm_wav),
                            "material_name": "bgm.wav",
                            "duration": 4_000_000,
                        }
                    ],
                    "audio_fades": [
                        {"id": "f1", "fade_in_duration": 500_000, "fade_out_duration": 500_000}
                    ],
                },
                "tracks": [
                    {
                        "id": "tv1",
                        "type": "video",
                        "segments": [
                            {
                                "id": "sv1",
                                "material_id": "v1",
                                "source_timerange": {"start": 0, "duration": 2_000_000},
                                "target_timerange": {"start": 0, "duration": 2_000_000},
                                "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
                                "volume": 0.8,
                            }
                        ],
                    },
                    {
                        "id": "ta1",
                        "type": "audio",
                        "segments": [
                            {
                                "id": "sa1",
                                "material_id": "a1",
                                "source_timerange": {"start": 0, "duration": 4_000_000},
                                "target_timerange": {"start": 0, "duration": 4_000_000},
                                "volume": 0.5,
                                "extra_material_refs": ["f1"],
                            }
                        ],
                    },
                ],
            }

            tl = parse_draft_to_timeline(raw, probe_media=True)
            av_asset = next(a for a in tl.media.values() if a.name == "av_clip.mov")
            bgm_asset = next(a for a in tl.media.values() if a.name == "bgm.wav")
            self.assertTrue(av_asset.probed)
            self.assertTrue(av_asset.has_audio)
            self.assertEqual(av_asset.audio_channels, 2)
            self.assertEqual(av_asset.audio_sample_rate, 48000)
            self.assertEqual(bgm_asset.audio_channels, 1)

            out_xml = tmp_path / "real_audio.xml"
            export_fcp7_xml(tl, out_xml)
            root = ET.parse(out_xml).getroot()
            v_file = root.find("sequence/media/video/track/clipitem/file")
            self.assertIsNotNone(v_file)
            self.assertEqual(v_file.findtext("name"), "av_clip.mov")
            self.assertEqual(v_file.findtext("timecode/string"), "01:02:03:04")
            self.assertEqual(v_file.findtext("timecode/frame"), str((1 * 3600 + 2 * 60 + 3) * 24 + 4))
            self.assertEqual(v_file.findtext("timecode/reel/name"), "REEL_A01")
            atracks = root.findall("sequence/media/audio/track")
            # 2 tracks (L/R stereo) for av_clip.mov embedded audio + 1 track (mono) for bgm.wav
            self.assertEqual(len(atracks), 3)
            self.assertEqual(atracks[0].findtext("clipitem/sourcetrack/trackindex"), "1")
            self.assertEqual(atracks[1].findtext("clipitem/sourcetrack/trackindex"), "2")
            self.assertEqual(atracks[2].findtext("clipitem/sourcetrack/trackindex"), "1")

            # Also export AAF and verify real audio + video slots + TapeMob reel & TC
            out_aaf = tmp_path / "real_audio.aaf"
            export_aaf(tl, out_aaf)
            import aaf2
            with aaf2.open(str(out_aaf), "r") as af:
                comps = list(af.content.toplevel())
                self.assertEqual(len(comps), 1)
                pic_slots = [s for s in comps[0].slots if s.media_kind == "Picture"]
                snd_slots = [s for s in comps[0].slots if s.media_kind == "Sound"]
                self.assertEqual(len(pic_slots), 1)
                # 2 stereo embedded audio slots + 1 mono BGM slot = 3 sound slots
                self.assertEqual(len(snd_slots), 3)
                reel_mobs = [m for m in af.content.sourcemobs() if m.name == "REEL_A01"]
                self.assertEqual(len(reel_mobs), 1)
                tc_slot = next(s for s in reel_mobs[0].slots if s.media_kind == "Timecode")
                self.assertEqual(tc_slot.segment.start, (1 * 3600 + 2 * 60 + 3) * 24 + 4)

    def test_aaf_sample_and_transitions(self) -> None:
        import aaf2
        sample_dir = REPO_ROOT / "samples" / "12月17日"
        if not sample_dir.is_dir():
            self.skipTest("Sample directory not present")

        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-m", "capcut2davinci.cli", "convert", str(sample_dir), "-f", "both", "-o", tmp, "--json-result"],
                cwd=str(REPO_ROOT),
                env={"PYTHONPATH": str(SRC_DIR), "PATH": "/opt/homebrew/bin:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                check=True,
            )
            res = json.loads(proc.stdout)
            aaf_path = Path(res["exported"][0]["aaf_path"])
            xml_path = Path(res["exported"][0]["xml_path"])
            self.assertTrue(aaf_path.is_file())
            self.assertTrue(xml_path.is_file())

            with aaf2.open(str(aaf_path), "r") as af:
                comps = list(af.content.toplevel())
                self.assertEqual(len(comps), 1)
                pic_slots = [s for s in comps[0].slots if s.media_kind == "Picture"]
                self.assertEqual(len(pic_slots), 1)
                self.assertEqual(pic_slots[0].segment.__class__.__name__, "NestedScope")
                sub_v_slots = list(pic_slots[0].segment.slots)
                self.assertEqual(len(sub_v_slots), 2)
                self.assertEqual(sub_v_slots[0].length, 574)
                self.assertEqual(sub_v_slots[1].length, 574)
                # Verify 5 MasterMobs with external NetworkLocators
                self.assertEqual(len(list(af.content.mastermobs())), 5)

        # Synthetic AAF with video transition + speed + markers
        raw = {
            "id": "AAF-SYNTH",
            "name": "AAF Synth",
            "fps": 24.0,
            "duration": 6_000_000,
            "canvas_config": {"width": 1920, "height": 1080},
            "materials": {
                "videos": [
                    {"id": "m1", "type": "video", "path": "/tmp/a.mov", "material_name": "a.mov", "duration": 10_000_000, "width": 1920, "height": 1080, "has_audio": False},
                    {"id": "m2", "type": "video", "path": "/tmp/b.mov", "material_name": "b.mov", "duration": 10_000_000, "width": 1920, "height": 1080, "has_audio": False},
                ],
                "transitions": [
                    {"id": "t1", "name": "叠化", "duration": 1_000_000, "is_overlap": True},
                ],
            },
            "tracks": [
                {
                    "id": "vt1",
                    "type": "video",
                    "segments": [
                        {
                            "id": "s1",
                            "material_id": "m1",
                            "source_timerange": {"start": 1_000_000, "duration": 3_000_000},
                            "target_timerange": {"start": 0, "duration": 3_000_000},
                            "clip": {"scale": {"x": 1.2, "y": 1.2}, "transform": {"x": 0.1, "y": -0.2}, "rotation": 10.0, "alpha": 0.9},
                            "extra_material_refs": ["t1"],
                        },
                        {
                            "id": "s2",
                            "material_id": "m2",
                            "source_timerange": {"start": 2_000_000, "duration": 3_000_000},
                            "target_timerange": {"start": 3_000_000, "duration": 3_000_000},
                            "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
                        },
                    ],
                }
            ],
        }
        tl = parse_draft_to_timeline(raw, probe_media=False)
        with tempfile.TemporaryDirectory() as tmp:
            out_aaf = Path(tmp) / "synth.aaf"
            export_aaf(tl, out_aaf)
            with aaf2.open(str(out_aaf), "r") as af:
                comp = list(af.content.toplevel())[0]
                pic_slot = [s for s in comp.slots if s.media_kind == "Picture"][0]
                comps = list(pic_slot.segment.components)
                self.assertEqual([type(c).__name__ for c in comps], ["OperationGroup", "Transition", "SourceClip"])
                self.assertEqual(comps[1].length, 24)  # 1.0s at 24fps
                # Sequence logical length = len(c0) + len(c2) - len(transition) = (72+12) + (72+12) - 24 = 144 frames (6s)
                total_len = sum(c.length for c in comps if type(c).__name__ != "Transition") - sum(c.length for c in comps if type(c).__name__ == "Transition")
                self.assertEqual(total_len, 144)

    def test_multi_timeline_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            draft_dir = Path(tmp) / "MyDraft"
            tl_main = draft_dir / "Timelines" / "TL-MAIN"
            tl_alt = draft_dir / "Timelines" / "TL-ALT"
            tl_main.mkdir(parents=True)
            tl_alt.mkdir(parents=True)

            (draft_dir / "draft_meta_info.json").write_text(
                json.dumps({"draft_name": "ProjectX"}), encoding="utf-8"
            )
            (draft_dir / "Timelines" / "project.json").write_text(
                json.dumps(
                    {
                        "main_timeline_id": "TL-MAIN",
                        "timelines": [
                            {"id": "TL-MAIN", "name": "主时间线"},
                            {"id": "TL-ALT", "name": "备选剪辑"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            base_draft = {
                "id": "TL-MAIN",
                "fps": 24.0,
                "duration": 2_000_000,
                "canvas_config": {"width": 1920, "height": 1080},
                "materials": {"videos": []},
                "tracks": [],
            }
            (tl_main / "draft_info.json").write_text(json.dumps(base_draft), encoding="utf-8")
            alt_draft = dict(base_draft, id="TL-ALT")
            (tl_alt / "draft_info.json").write_text(json.dumps(alt_draft), encoding="utf-8")

            out_dir = Path(tmp) / "out"
            rc = cli_main(["convert", str(draft_dir), "-o", str(out_dir), "--all-timelines", "--no-probe"])
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "ProjectX_主时间线.xml").is_file())
            self.assertTrue((out_dir / "ProjectX_备选剪辑.xml").is_file())
            self.assertTrue((out_dir / "ProjectX_主时间线_timeline.json").is_file())

    def test_cli_inspect_and_json_result(self) -> None:
        sample_dir = REPO_ROOT / "samples" / "12月17日"
        if not sample_dir.is_dir():
            self.skipTest("Sample directory not present")

        with tempfile.TemporaryDirectory() as tmp:
            proc_insp = subprocess.run(
                [sys.executable, "-m", "capcut2davinci.cli", "inspect", str(sample_dir), "--no-probe"],
                cwd=str(REPO_ROOT),
                env={"PYTHONPATH": str(SRC_DIR), "PATH": "/usr/bin:/bin"},
                capture_output=True,
                text=True,
                check=True,
            )
            insp = json.loads(proc_insp.stdout)
            self.assertEqual(insp["draft_name"], "12月17日")
            self.assertEqual(len(insp["timelines"]), 1)
            self.assertEqual(insp["timelines"][0]["duration_frames"], 574)

            proc_conv = subprocess.run(
                [sys.executable, "-m", "capcut2davinci.cli", "convert", str(sample_dir), "-o", tmp, "--no-probe", "--json-result"],
                cwd=str(REPO_ROOT),
                env={"PYTHONPATH": str(SRC_DIR), "PATH": "/usr/bin:/bin"},
                capture_output=True,
                text=True,
                check=True,
            )
            res = json.loads(proc_conv.stdout)
            self.assertEqual(len(res["exported"]), 1)
            self.assertTrue(Path(res["exported"][0]["xml_path"]).is_file())

    def test_subtitles_srt_and_title_fcpxml_modes(self) -> None:
        raw = {
            "id": "SUB-TEST",
            "name": "Subtitle Demo",
            "fps": 24.0,
            "duration": 6_000_000,
            "canvas_config": {"width": 1920, "height": 1080},
            "materials": {
                "videos": [],
                "texts": [
                    {
                        "id": "tx1",
                        "type": "subtitle",
                        "content": json.dumps(
                            {
                                "text": "第一句台词",
                                "styles": [
                                    {
                                        "size": 10.0,
                                        "bold": True,
                                        "fill": {"content": {"solid": {"color": [1.0, 0.8, 0.0]}}},
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        "font_title": "PingFang SC",
                        "border_color": "#112233",
                        "border_width": 0.5,
                    },
                    {
                        "id": "tx2",
                        "type": "text",
                        "content": json.dumps({"text": "屏幕角落标题"}),
                        "font_title": "Helvetica",
                        "font_size": 12.0,
                        "text_color": "#ffffff",
                    },
                ],
            },
            "tracks": [
                {
                    "id": "tt1",
                    "type": "text",
                    "segments": [
                        {
                            "id": "ts1",
                            "material_id": "tx1",
                            "target_timerange": {"start": 500_000, "duration": 2_000_000},
                            "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": -0.7}},
                        }
                    ],
                },
                {
                    "id": "tt2",
                    "type": "text",
                    "segments": [
                        {
                            "id": "ts2",
                            "material_id": "tx2",
                            "target_timerange": {"start": 1_000_000, "duration": 3_000_000},
                            "clip": {"scale": {"x": 1.2, "y": 1.2}, "transform": {"x": 0.4, "y": 0.6}},
                        }
                    ],
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            draft_dir = Path(tmp) / "SubDraft"
            draft_dir.mkdir(parents=True)
            (draft_dir / "draft_info.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

            # 1) Standalone SRT only (-f none --subtitle-format srt)
            out_srt_only = Path(tmp) / "out_srt"
            rc1 = cli_main(["convert", str(draft_dir), "-o", str(out_srt_only), "-f", "none", "--subtitle-format", "srt", "--no-probe"])
            self.assertEqual(rc1, 0)
            self.assertFalse((out_srt_only / "SubDraft.xml").exists())
            self.assertFalse((out_srt_only / "SubDraft_titles.fcpxml").exists())
            srt_file = out_srt_only / "SubDraft.srt"
            self.assertTrue(srt_file.is_file())
            srt_bytes = srt_file.read_bytes()
            self.assertTrue(srt_bytes.startswith(b"\xef\xbb\xbf"))
            srt_text = srt_bytes.decode("utf-8-sig")
            self.assertIn("00:00:00,500 --> 00:00:02,500\n第一句台词", srt_text)
            self.assertIn("00:00:01,000 --> 00:00:04,000\n屏幕角落标题", srt_text)

            # 2) Standalone Title FCPXML only (-f none --subtitle-format title)
            out_title_only = Path(tmp) / "out_title"
            rc2 = cli_main(["convert", str(draft_dir), "-o", str(out_title_only), "-f", "none", "--subtitle-format", "title", "--no-probe"])
            self.assertEqual(rc2, 0)
            self.assertFalse((out_title_only / "SubDraft.srt").exists())
            title_file = out_title_only / "SubDraft_titles.fcpxml"
            self.assertTrue(title_file.is_file())
            fcpxml_root = ET.parse(title_file).getroot()
            self.assertEqual(fcpxml_root.tag, "fcpxml")
            self.assertIsNotNone(fcpxml_root.find("resources/effect[@name='Basic Title']"))
            titles = fcpxml_root.findall(".//gap/title")
            self.assertEqual(len(titles), 2)
            self.assertEqual(titles[0].attrib.get("lane"), "1")
            self.assertEqual(titles[1].attrib.get("lane"), "2")
            self.assertEqual(titles[0].findtext("text/text-style"), "第一句台词")
            self.assertEqual(titles[0].find("text-style-def/text-style").attrib.get("fontColor"), "1.0000 0.8000 0.0000 1.0000")
            self.assertEqual(titles[0].find("adjust-transform").attrib.get("position"), "0.0000 -35.0000")

            # 3) Both SRT + Title alongside XML (-f xml --subtitle-format both)
            out_both = Path(tmp) / "out_both"
            proc = subprocess.run(
                [sys.executable, "-m", "capcut2davinci.cli", "convert", str(draft_dir), "-f", "xml", "--subtitle-format", "both", "-o", str(out_both), "--no-probe", "--json-result"],
                cwd=str(REPO_ROOT),
                env={"PYTHONPATH": str(SRC_DIR), "PATH": "/usr/bin:/bin"},
                capture_output=True,
                text=True,
                check=True,
            )
            res = json.loads(proc.stdout)["exported"][0]
            self.assertTrue(Path(res["xml_path"]).is_file())
            self.assertTrue(Path(res["srt_path"]).is_file())
            self.assertTrue(Path(res["title_fcpxml_path"]).is_file())

    def test_placeholder_and_relink_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_dir = root / "PackagedDraft"
            tl_dir = draft_dir / "Timelines" / "TL-1"
            local_res = draft_dir / "Resources" / "local"
            ext_media = root / "OriginalCamera"
            tl_dir.mkdir(parents=True)
            local_res.mkdir(parents=True)
            ext_media.mkdir(parents=True)

            bundled_clip = local_res / "hash1234.mp4"
            relink_clip = ext_media / "A001_C002.mov"
            bundled_clip.write_bytes(b"")
            relink_clip.write_bytes(b"")

            raw = {
                "id": "TL-1",
                "fps": 24.0,
                "duration": 2_000_000,
                "canvas_config": {"width": 1920, "height": 1080},
                "materials": {
                    "videos": [
                        {
                            "id": "m_local",
                            "type": "video",
                            "path": "##_draftpath_placeholder_ABCD-1234_##/Resources/local/hash1234.mp4",
                            "material_name": "BundledClip.mp4",
                            "duration": 2_000_000,
                            "width": 1920,
                            "height": 1080,
                        },
                        {
                            "id": "m_off",
                            "type": "video",
                            "path": "/Volumes/MissingDrive/Shoots/A001_C002.mp4",
                            "material_name": "A001_C002.mp4",
                            "duration": 2_000_000,
                            "width": 1920,
                            "height": 1080,
                        },
                    ]
                },
                "tracks": [],
            }

            # 1) Without relink_dirs: placeholder inside parent draft root resolves automatically, missing drive stays offline
            tl = parse_draft_to_timeline(raw, probe_media=False, draft_dir=str(tl_dir))
            assets_by_name = {a.name: a for a in tl.media.values()}
            self.assertTrue(assets_by_name["BundledClip.mp4"].exists)
            self.assertEqual(Path(assets_by_name["BundledClip.mp4"].path).resolve(), bundled_clip.resolve())
            self.assertFalse(assets_by_name["A001_C002.mp4"].exists)

            # 2) With relink_dirs: offline clip relinks by stem ignoring extension (.mp4 -> .mov)
            tl_relinked = parse_draft_to_timeline(
                raw,
                probe_media=False,
                draft_dir=str(tl_dir),
                relink_dirs=[str(ext_media)],
            )
            relinked_by_name = {a.name: a for a in tl_relinked.media.values()}
            self.assertTrue(relinked_by_name["A001_C002.mp4"].exists)
            self.assertEqual(Path(relinked_by_name["A001_C002.mp4"].path).resolve(), relink_clip.resolve())

    def test_still_photo_3h_duration_does_not_misdetect_nanoseconds(self) -> None:
        raw = {
            "id": "PHOTO-US-TEST",
            "name": "Photo3h",
            "fps": 24.0,
            "duration": 10_000_000,
            "canvas_config": {"width": 1440, "height": 1080},
            "materials": {
                "videos": [
                    {
                        "id": "m-photo",
                        "type": "photo",
                        "path": "/tmp/black.png",
                        "material_name": "黑场",
                        "duration": 10_800_000_000,  # 3 hours in us (Jianying default for photos)
                        "width": 1440,
                        "height": 1080,
                    }
                ]
            },
            "tracks": [
                {
                    "id": "t1",
                    "type": "video",
                    "segments": [
                        {
                            "id": "s1",
                            "material_id": "m-photo",
                            "source_timerange": {"start": 0, "duration": 10_000_000},
                            "target_timerange": {"start": 0, "duration": 10_000_000},
                        }
                    ],
                }
            ],
        }
        tl = parse_draft_to_timeline(raw, probe_media=False)
        self.assertEqual(tl.time_unit, "us")
        self.assertEqual(tl.duration_us, 10_000_000)
        self.assertEqual(tl.tracks[0].segments[0].target_duration_us, 10_000_000)

    def test_compound_clip_recursive_flattening(self) -> None:
        raw = {
            "id": "COMPOUND-TEST",
            "name": "CompoundTest",
            "fps": 24.0,
            "duration": 10_000_000,
            "canvas_config": {"width": 1920, "height": 1080},
            "materials": {
                "videos": [
                    {
                        "id": "m-comp-v",
                        "type": "video",
                        "path": "",
                        "material_name": "复合片段3",
                        "duration": 4_000_000,
                        "width": 1920,
                        "height": 1080,
                    }
                ],
                "audios": [
                    {
                        "id": "m-comp-a",
                        "type": "extract_music",
                        "path": "",
                        "name": "复合片段5",
                        "duration": 6_000_000,
                    }
                ],
                "drafts": [
                    {
                        "id": "draft-v-id",
                        "name": "复合片段3",
                        "draft": {
                            "id": "SUB-V",
                            "fps": 24.0,
                            "duration": 4_000_000,
                            "canvas_config": {"width": 1920, "height": 1080},
                            "materials": {
                                "videos": [
                                    {
                                        "id": "sub-v1",
                                        "type": "video",
                                        "path": "/media/real_shot.mp4",
                                        "material_name": "real_shot.mp4",
                                        "duration": 10_000_000,
                                        "width": 1920,
                                        "height": 1080,
                                    }
                                ],
                                "speeds": [
                                    {"id": "sub-spd", "type": "speed", "speed": 2.0}
                                ],
                            },
                            "tracks": [
                                {
                                    "id": "sub-tv1",
                                    "type": "video",
                                    "segments": [
                                        {
                                            "id": "sub-sv1",
                                            "material_id": "sub-v1",
                                            "source_timerange": {"start": 0, "duration": 4_000_000},
                                            "target_timerange": {"start": 0, "duration": 2_000_000},
                                            "speed": 2.0,
                                            "extra_material_refs": ["sub-spd"],
                                        },
                                        {
                                            "id": "sub-sv2",
                                            "material_id": "sub-v1",
                                            "source_timerange": {"start": 5_000_000, "duration": 4_000_000},
                                            "target_timerange": {"start": 2_000_000, "duration": 2_000_000},
                                            "speed": 2.0,
                                            "extra_material_refs": ["sub-spd"],
                                        },
                                    ],
                                }
                            ],
                        },
                    },
                    {
                        "id": "draft-a-id",
                        "name": "复合片段5",
                        "draft": {
                            "id": "SUB-A",
                            "fps": 24.0,
                            "duration": 6_000_000,
                            "canvas_config": {"width": 1920, "height": 1080},
                            "materials": {
                                "audios": [
                                    {
                                        "id": "sub-a1",
                                        "type": "extract_music",
                                        "path": "/media/voice_1.mov",
                                        "name": "voice_1.mov",
                                        "duration": 6_000_000,
                                    },
                                    {
                                        "id": "sub-a2",
                                        "type": "music",
                                        "path": "/media/bgm_2.flac",
                                        "name": "bgm_2.flac",
                                        "duration": 6_000_000,
                                    },
                                ]
                            },
                            "tracks": [
                                {
                                    "id": "sub-ta1",
                                    "type": "audio",
                                    "segments": [
                                        {
                                            "id": "sub-sa1",
                                            "material_id": "sub-a1",
                                            "source_timerange": {"start": 0, "duration": 4_000_000},
                                            "target_timerange": {"start": 0, "duration": 4_000_000},
                                            "volume": 0.8,
                                        }
                                    ],
                                },
                                {
                                    "id": "sub-ta2",
                                    "type": "audio",
                                    "segments": [
                                        {
                                            "id": "sub-sa2",
                                            "material_id": "sub-a2",
                                            "source_timerange": {"start": 1_000_000, "duration": 3_000_000},
                                            "target_timerange": {"start": 1_000_000, "duration": 3_000_000},
                                            "volume": 0.5,
                                        }
                                    ],
                                },
                            ],
                        },
                    },
                ],
            },
            "tracks": [
                {
                    "id": "main-v",
                    "type": "video",
                    "segments": [
                        {
                            "id": "seg-comp-v",
                            "material_id": "m-comp-v",
                            "source_timerange": {"start": 0, "duration": 4_000_000},
                            "target_timerange": {"start": 1_000_000, "duration": 4_000_000},
                            "extra_material_refs": ["draft-v-id"],
                        }
                    ],
                },
                {
                    "id": "main-a",
                    "type": "audio",
                    "segments": [
                        {
                            "id": "seg-comp-a",
                            "material_id": "m-comp-a",
                            "source_timerange": {"start": 1_000_000, "duration": 3_000_000},
                            "target_timerange": {"start": 2_000_000, "duration": 3_000_000},
                            "volume": 0.5,
                            "extra_material_refs": ["draft-a-id"],
                        }
                    ],
                },
            ],
        }

        tl = parse_draft_to_timeline(raw, probe_media=False)
        v_tracks = [t for t in tl.tracks if t.track_type == "video"]
        a_tracks = [t for t in tl.tracks if t.track_type == "audio"]
        # Video compound expanded into 2 real segments at 1s..3s and 3s..5s with speed 2.0
        self.assertEqual(len(v_tracks), 1)
        self.assertEqual(len(v_tracks[0].segments), 2)
        self.assertEqual(v_tracks[0].segments[0].target_start_us, 1_000_000)
        self.assertEqual(v_tracks[0].segments[0].target_duration_us, 2_000_000)
        self.assertAlmostEqual(v_tracks[0].segments[0].speed.speed, 2.0, places=3)
        self.assertEqual(v_tracks[0].segments[1].target_start_us, 3_000_000)
        self.assertEqual(v_tracks[0].segments[1].source_start_us, 5_000_000)
        # Audio compound expanded across 2 audio tracks, clipped to wrapper [1s..4s] and volume multiplied
        self.assertEqual(len(a_tracks), 2)
        self.assertEqual(a_tracks[0].segments[0].target_start_us, 2_000_000)
        self.assertEqual(a_tracks[0].segments[0].target_duration_us, 3_000_000)
        self.assertEqual(a_tracks[0].segments[0].source_start_us, 1_000_000)
        self.assertAlmostEqual(a_tracks[0].segments[0].volume, 0.4, places=3)
        self.assertEqual(a_tracks[1].segments[0].target_start_us, 2_000_000)
        self.assertEqual(a_tracks[1].segments[0].target_duration_us, 3_000_000)
        # Wrapper empty-path compound materials should be pruned (no offline warnings for them)
        self.assertFalse(any("复合片段" in w and "not found" in w for w in tl.warnings))

    def test_aaf_crop_keyframes_timewarp_and_offline_reels(self) -> None:
        import aaf2

        raw = {
            "id": "AAF-FULL-TEST",
            "name": "AAFFull",
            "fps": 24.0,
            "duration": 6_000_000,
            "canvas_config": {"width": 1440, "height": 1080},
            "materials": {
                "videos": [
                    {
                        "id": "m-crop",
                        "type": "video",
                        "path": "/nonexistent/clip_crop.mov",
                        "material_name": "clip_crop.mov",
                        "duration": 20_000_000,
                        "width": 1920,
                        "height": 1080,
                        "crop": {
                            "upper_left_x": 0.25,
                            "upper_right_x": 0.75,
                            "upper_left_y": 0.0,
                            "lower_left_y": 1.0,
                        },
                    },
                    {
                        "id": "m-black",
                        "type": "photo",
                        "path": "/nonexistent/black.png",
                        "material_name": "黑场",
                        "duration": 10_800_000_000,
                        "width": 1920,
                        "height": 1080,
                    },
                ],
                "speeds": [{"id": "sp-2x", "type": "speed", "speed": 2.0}],
            },
            "tracks": [
                {
                    "id": "vt1",
                    "type": "video",
                    "segments": [
                        {
                            "id": "s-crop-kf",
                            "material_id": "m-crop",
                            "source_timerange": {"start": 10_000_000, "duration": 4_000_000},
                            "target_timerange": {"start": 0, "duration": 2_000_000},
                            "speed": 2.0,
                            "extra_material_refs": ["sp-2x"],
                            "clip": {"scale": {"x": 0.75, "y": 0.75}, "transform": {"x": 0.0, "y": 0.0}},
                            "common_keyframes": [
                                {
                                    "property_type": "KFTypeScaleX",
                                    "keyframe_list": [
                                        {"time_offset": 10_000_000, "values": [0.75]},
                                        {"time_offset": 14_000_000, "values": [1.0]},
                                    ],
                                }
                            ],
                        },
                        {
                            "id": "s-black",
                            "material_id": "m-black",
                            "source_timerange": {"start": 0, "duration": 1_000_000},
                            "target_timerange": {"start": 2_000_000, "duration": 1_000_000},
                        },
                    ],
                }
            ],
        }
        tl = parse_draft_to_timeline(raw, probe_media=False)
        with tempfile.TemporaryDirectory() as tmp:
            out_aaf = Path(tmp) / "full.aaf"
            export_aaf(tl, out_aaf)
            with aaf2.open(str(out_aaf), "r") as af:
                # Offline clips must have unique OFFLINE_* / OFFLINE_MATTE_* tape names
                tape_names = [m.name for m in af.content.sourcemobs() if str(m.descriptor.__class__.__name__) == "ImportDescriptor"]
                self.assertTrue(any(n.startswith("OFFLINE_MATTE_") for n in tape_names))
                self.assertTrue(any(n.startswith("OFFLINE_") and "MATTE" not in n for n in tape_names))

                comp = list(af.content.toplevel())[0]
                vslot = next(s for s in comp.slots if s.media_kind == "Picture")
                op_names = []
                scale_kf_times = []
                tw_inner_len = None
                tw_outer_len = None
                tw_speed_ratio = None

                def walk(node):
                    nonlocal tw_inner_len, tw_outer_len, tw_speed_ratio
                    if hasattr(node, "operation"):
                        op_name = node.operation.name
                        op_names.append(op_name)
                        if op_name == "Motion Control":
                            tw_outer_len = node.length
                            tw_inner_len = node.segments[0].length
                            for p in node.parameters:
                                if p.name == "SpeedRatio":
                                    tw_speed_ratio = float(p.value)
                        if op_name == "Video Scale":
                            for p in node.parameters:
                                if p.name == "ScaleX" and "PointList" in p:
                                    scale_kf_times.extend(float(pt.time) for pt in p["PointList"])
                        for seg in node.segments:
                            walk(seg)

                walk(vslot.segment.components[0])
                self.assertIn("Video Crop", op_names)
                self.assertIn("Video Scale", op_names)
                self.assertIn("Motion Control", op_names)
                # SMPTE/Resolve AAF Motion Control: outer=48f (2s), inner=96f (4s source span), SpeedRatio = 48/96 = 0.5 (2.0x playback)
                self.assertEqual(tw_outer_len, 48)
                self.assertEqual(tw_inner_len, 96)
                self.assertAlmostEqual(tw_speed_ratio, 0.5, places=3)
                # Keyframes at source_start (10s) and source_end (14s) normalize to [0.0, 1.0]
                self.assertEqual(len(scale_kf_times), 2)
                self.assertAlmostEqual(scale_kf_times[0], 0.0, places=3)
                self.assertAlmostEqual(scale_kf_times[1], 1.0, places=3)

    def test_effects_markers_fade_anims_splitscreen_and_curve_speed(self) -> None:
        from capcut2davinci.importers.fcp7_xml_import import import_fcp7_xml

        raw = {
            "id": "V043-FEATURES",
            "name": "V043Test",
            "fps": 24.0,
            "duration": 6_000_000,
            "canvas_config": {"width": 1440, "height": 1080},
            "materials": {
                "videos": [
                    {
                        "id": "v1",
                        "type": "video",
                        "path": "/media/right_panel.mov",
                        "material_name": "right_panel.mov",
                        "duration": 10_000_000,
                        "width": 1920,
                        "height": 1080,
                        "crop": {
                            "upper_left_x": 0.2917,
                            "upper_right_x": 0.6869,
                            "upper_left_y": 0.0596,
                            "lower_left_y": 0.9951,
                        },
                    },
                    {
                        "id": "v2",
                        "type": "video",
                        "path": "/media/fade_curve.mov",
                        "material_name": "fade_curve.mov",
                        "duration": 10_000_000,
                        "width": 1920,
                        "height": 1080,
                    },
                ],
                "speeds": [
                    {
                        "id": "sp-curve",
                        "type": "speed",
                        "speed": 0.7044,
                        "curve_speed": {
                            "name": "自定义",
                            "speed_points": [
                                {"x": 0.0, "y": 1.0},
                                {"x": 0.5, "y": 1.0},
                                {"x": 0.83, "y": 0.385},
                                {"x": 1.0, "y": 0.385},
                            ],
                        },
                    }
                ],
                "material_animations": [
                    {
                        "id": "anim-1",
                        "type": "sticker_animation",
                        "animations": [
                            {"type": "in", "name": "渐显", "duration": 500_000},
                            {"type": "in", "name": "向上露出", "duration": 1_000_000},
                        ],
                    }
                ],
                "video_effects": [
                    {"id": "ef-1", "name": "动感模糊", "type": "video_effect"},
                    {"id": "ef-2", "name": "抽帧拖影", "type": "video_effect"},
                ],
                "transitions": [
                    {"id": "tr-w", "name": "泛白", "duration": 500_000},
                ],
            },
            "tracks": [
                {
                    "id": "vt1",
                    "type": "video",
                    "segments": [
                        {
                            "id": "s1",
                            "material_id": "v1",
                            "source_timerange": {"start": 1_000_000, "duration": 2_000_000},
                            "target_timerange": {"start": 0, "duration": 2_000_000},
                            "clip": {"scale": {"x": 0.6036, "y": 0.6080}, "transform": {"x": 0.7217, "y": 0.0}},
                            "extra_material_refs": ["tr-w"],
                        },
                        {
                            "id": "s2",
                            "material_id": "v2",
                            "source_timerange": {"start": 2_000_000, "duration": 2_166_667},
                            "target_timerange": {"start": 2_000_000, "duration": 3_083_333},
                            "speed": 0.7044,
                            "extra_material_refs": ["sp-curve", "anim-1"],
                        },
                    ],
                },
                {
                    "id": "et1",
                    "type": "effect",
                    "segments": [
                        {"id": "es1", "material_id": "ef-1", "target_timerange": {"start": 1_000_000, "duration": 2_000_000}}
                    ],
                },
                {
                    "id": "et2",
                    "type": "effect",
                    "segments": [
                        {"id": "es2", "material_id": "ef-2", "target_timerange": {"start": 1_000_000, "duration": 2_000_000}}
                    ],
                },
            ],
        }

        tl = parse_draft_to_timeline(raw, probe_media=False)
        # Simultaneous effects merged into one marker; unmapped animation marked
        marker_names = [m.name for m in tl.markers]
        self.assertTrue(any("动感模糊" in n and "抽帧拖影" in n for n in marker_names))
        self.assertTrue(any("向上露出" in n for n in marker_names))
        # 渐显 converted to 2 alpha keyframes (0.0 -> 1.0)
        s2_kfs = tl.tracks[0].segments[1].keyframes.alpha
        self.assertEqual(len(s2_kfs), 2)
        self.assertAlmostEqual(s2_kfs[0].value, 0.0, places=3)
        self.assertAlmostEqual(s2_kfs[1].value, 1.0, places=3)

        with tempfile.TemporaryDirectory() as tmp:
            out_xml = Path(tmp) / "v043.xml"
            export_fcp7_xml(tl, out_xml)
            root = ET.parse(out_xml).getroot()
            vclips = root.findall("sequence/media/video/track/clipitem")
            # Clip 1: 16:9 in 4:3 cropped right panel uses fitted_h vert (~ -0.0237, NOT -0.0176) and scale_y alignment
            vert1 = float(vclips[0].findtext("filter/effect[effectid='basic']/parameter[parameterid='center']/value/vert"))
            self.assertAlmostEqual(vert1, -0.02369, places=3)
            scale1 = float(vclips[0].findtext("filter/effect[effectid='basic']/parameter[parameterid='scale']/value"))
            self.assertGreater(scale1, 86.4)
            # Transition '泛白' -> white Dip to Color Dissolve
            dip_r = root.findtext("sequence/media/video/track/transitionitem/effect/parameter[parameterid='dipcolor']/value/red")
            self.assertEqual(dip_r, "255")
            # Clip 2: variablespeed=1 + graphdict keyframes + opacity fade-in keyframes
            vs = vclips[1].findtext("filter/effect[effectid='timeremap']/parameter[parameterid='variablespeed']/value")
            self.assertEqual(vs, "1")
            g_kfs = vclips[1].findall("filter/effect[effectid='timeremap']/parameter[parameterid='graphdict']/keyframe")
            self.assertGreaterEqual(len(g_kfs), 5)
            op_kfs = vclips[1].findall("filter/effect[effectid='opacity']/parameter[parameterid='opacity']/keyframe")
            self.assertEqual(len(op_kfs), 2)
            # Round-trip XML importer recovers exact source span for variable speed clip
            rt = import_fcp7_xml(out_xml, probe_media=False)
            self.assertEqual(rt.clips[1].source_in_frame, 48)
            self.assertEqual(rt.clips[1].source_out_frame, 100)

    def test_encrypted_error_without_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            enc = Path(tmp) / "draft_info.json"
            enc.write_text("FfJfoScBEcdWNHnRlsL3IhD7Ty8xm9wE", encoding="utf-8")
            with self.assertRaises(EncryptedDraftError):
                read_json_file(enc, auto_decrypt=False)


if __name__ == "__main__":
    unittest.main()
