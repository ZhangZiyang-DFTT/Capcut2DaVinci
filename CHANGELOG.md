# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
