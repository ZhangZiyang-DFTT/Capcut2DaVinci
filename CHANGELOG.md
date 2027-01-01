# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.4] - 2027-01-01

### Added
- **Recursive compound-clip flattening** (`Jianying -> Resolve`) so nested Jianying compound clips (`materials.drafts` / `subdraft/`) expand cleanly into real DaVinci Resolve tracks while inheriting wrapper transforms, crops, speed, and opacity fades.
- **Editable compound-clip re-synthesis** (`Resolve -> Jianying` round-trip): when graded clips belong to an original Jianying compound clip, `draft_relinker.py` now clones `materials.drafts` + writes `subdraft/<id>/draft_content.json` and `sub_draft_config.json`, relinks graded tracks recursively inside the compound, and clears stale `Resources/combination/*_video.mp4` caches so double-clicking in Jianying opens a fully editable compound clip.
- **True variable speed ramps in FCP7 XML**: converts Jianying `curve_speed.speed_points` into analytic FCP7 `<variablespeed>1</variablespeed>` + `<graphdict>` keyframes, and evaluates `<graphdict>` back during round-trip XML import.
- **Video fade-in/out & effect-track markers**: maps Jianying `渐显/淡入/渐隐/淡出` `material_animations` to real `Opacity` keyframes (`<value>` + `<keyframe>`), maps `泛白` to white `Dip to Color Dissolve`, and merges unrepresented Jianying `effect` / `filter` / `adjust` / `sticker` ranges into color-coded timeline markers.
- **Exclude clip filter (`--exclude`)** in `preview-relink` / `relink-xml` CLI and Python API to keep specific clips (e.g. chroma-keyed overlays) untouched on original tracks.
- **SMPTE timecode frame-exact fine alignment** & **handle-based head-offset compensation** in graded round-trip relinking (auto-compensates small cut shifts within handle extents and resolves ±1–2 frame retime quantization to 0-frame accuracy).
- **APFS Copy-on-Write (`cp -c`) instant cloning** on macOS when staging graded clips into `Resources/local/` on the same APFS volume.
- **Human-readable Missing Media table** in the SwiftUI GUI replacing raw warning dumps with filterable, copyable media diagnostics.

### Fixed
- **Clean stacked graded tracks**: upper `V* 调色回批` tracks now contain *only* matched graded clips (no unmatched/offline placeholders). Tracks with unmatched items keep their eye on while hiding only matched bottom segments (`clip.alpha = 0.0`, preserving all audio/effects).
- **Stale pre-rendered proxy caches**: clears `video_algorithm` (e.g. optical-flow `ComplementFrame` `.mp4` in `Resources/videoAlg/`), `stable`, `matting`, and `intensifies_path` on graded materials so Jianying always renders the new graded footage instead of old proxy caches.
- **Keyframe coordinate shift on handled clips**: automatically shifts Jianying `common_keyframes` `time_offset` (source-media coordinates) by `new_src_start - orig_src_start` so split-screen and motion animations stay locked after round-trip relinking.
- **Disabled clip filtering**: FCP7 XML importer now skips disabled `<track>` and `<clipitem>` (`<enabled>FALSE</enabled>`) elements exported by DaVinci Resolve.
- **FCP7 XML aspect-ratio & split-screen alignment**: fixed `<center><horiz>` / `<center><vert>` coordinate basis for mismatched clip/timeline aspect ratios (e.g. 16:9 clips on 4:3 timelines) and added split-screen `scale_y` crop tightening.
- **AAF exporter parity**: upgraded to single-slot `NestedScope` multi-track video (zero Resolve import popups), fixed `Motion Control` `SpeedRatio` + inner `SourceClip.length` retiming, fixed standard SMPTE `Video Crop` AUIDs, and upgraded to `Avid Video Dissolve` / `Avid Dip To Color` / `Avid Audio Dissolve`.

## [0.4.0] - 2026-12-28

### Added
- **Stacked-track graded relink (`--mode stack`, default)** for Jianying 12.0+ multi-track editing:
  - Keeps original video tracks hidden (`attribute |= 2`, `track_attribute |= 2`, eye off) so all original audio, noise reduction, voice effects, `audio_fades`, `audio_effects`, and `KFTypeVolume` keyframes stay 100% intact.
  - Inserts cloned muted graded video tracks (`flag = 2`) immediately above each matched track (`V1 < V1_graded < V2 < V2_graded < V3_overlay`), preserving multi-track occlusion and retaining unmatched overlay items (e.g. PNG logos) on the upper track.
  - Shifts upper non-video/non-audio tracks (`text` / `effect` / `filter` / `sticker`) upward to prevent render-layer collisions.
  - Deep-clones visual `extra_material_refs` and `common_keyframes` with fresh UUIDs (dropping audio-only items and `KFTypeVolume`), updates `draft_virtual_store.json`, and warns if original audio tracks still reference external paths.
- Mode selector (`上层叠轨（推荐）` / `原地替换`) in CLI (`--mode stack|replace`) and SwiftUI GUI with native hover tooltips.

## [0.3.1] - 2026-12-21

### Added
- Native macOS hover tooltips (`?` hint icons) across all non-obvious fields in both **剪映 → 达芬奇** and **达芬奇回批 → 剪映** modes.
- Round-trip graded clip relink (**达芬奇回批 → 剪映**) cloning original drafts safely, matching clips by track + timeline frame IoU (supporting different filenames and 0s/1s/2s+ handle Individual Clips), preserving transitions/subtitles/effects/BGM/transforms, auto-preserving original audio when graded clips are silent, and copying graded clips into `Resources/local/` by default.
- FCP7 XML (`xmeml v5`) export with `file:///` URIs, physical disk filenames, `<masterclipid>`, Source TC, and Reel Name metadata.
- AAF (`.aaf`) timeline export powered by `pyaaf2`.
- Standalone or combined subtitle export: UTF-8 BOM **SRT (`.srt`)** and FCPXML 1.9 **Basic Title (`_titles.fcpxml`)**.
- Automatic resolution of Jianying `##_draftpath_placeholder_..._##` bundled media paths, cross-user cache paths, and manual `--relink-dir` media relinking.
- DMG installer build script (`gui/build_dmg.sh`).
- Standard repository files: `LICENSE` (MIT), `CONTRIBUTING.md`, `SECURITY.md`, and `CHANGELOG.md`.
