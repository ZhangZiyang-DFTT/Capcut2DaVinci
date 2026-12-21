# Contributing to Capcut2DaVinci

Thank you for your interest in contributing to **Capcut2DaVinci**!

## Development Setup

1. Ensure you have **macOS 14+**, **Python 3.9+**, **Swift Command Line Tools**, and **FFmpeg / FFprobe** installed (`brew install ffmpeg`).
2. Install Python dependencies:
   ```bash
   pip3 install -e .
   ```
3. Run the unit & integration test suite:
   ```bash
   python3 -m unittest discover -s tests -v
   ```
4. Build the macOS app bundle and DMG installer:
   ```bash
   ./gui/build_app.sh
   ./gui/build_dmg.sh
   ```

## Guidelines

- Keep all user-facing strings clean, concise, and helpful (add native `.help(...)` tooltips for non-obvious GUI options).
- Never commit personal project drafts, media files, local absolute paths, build artifacts, or signing keys.
- Add or update tests in `tests/` whenever changing parser, exporter, or round-trip relink behavior.
- Use clear, conventional commit messages (e.g. `feat:`, `fix:`, `docs:`, `chore:`).
