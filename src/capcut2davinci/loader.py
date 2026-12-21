"""Draft discovery, plaintext loading, and optional jydecrypt invocation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


class EncryptedDraftError(RuntimeError):
    """Raised when a draft JSON is encrypted and auto-decryption is disabled or unavailable."""


@dataclass
class DraftTimelineEntry:
    """A single timeline inside a Jianying / CapCut draft."""

    timeline_id: str
    name: str
    json_path: Path
    is_main: bool = False


@dataclass
class LoadedDraft:
    """Discovered timelines and metadata for a draft directory or file."""

    draft_name: str
    draft_dir: Path
    timelines: List[DraftTimelineEntry]
    meta_info: Optional[Dict[str, Any]] = None


def is_probably_plaintext_json(path: Path) -> bool:
    """Return True if the file starts with JSON object/array delimiters (ignoring BOM/whitespace)."""
    try:
        with path.open("rb") as f:
            chunk = f.read(64)
    except OSError:
        return False
    stripped = chunk.lstrip(b"\xef\xbb\xbf \t\r\n")
    return stripped.startswith((b"{", b"["))


def find_jydecrypt_binary() -> Optional[Path]:
    """Locate the local jydecrypt CLI binary if present."""
    env_bin = os.environ.get("JYDECRYPT_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)

    # Check repo-relative path: <repo>/tools/jydecrypt/bin/jydecrypt
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / "tools" / "jydecrypt" / "bin" / "jydecrypt"
    if candidate.is_file():
        return candidate

    cwd_candidate = Path.cwd() / "tools" / "jydecrypt" / "bin" / "jydecrypt"
    if cwd_candidate.is_file():
        return cwd_candidate

    which_bin = shutil.which("jydecrypt")
    if which_bin:
        return Path(which_bin)
    return None


def read_json_file(path: Path, auto_decrypt: bool = False) -> Dict[str, Any]:
    """Load a draft JSON file, optionally decrypting via tools/jydecrypt/bin/jydecrypt."""
    if not path.is_file():
        raise FileNotFoundError(f"Draft file not found: {path}")

    if is_probably_plaintext_json(path):
        with path.open("r", encoding="utf-8-sig") as f:
            return json.load(f)

    if not auto_decrypt:
        raise EncryptedDraftError(
            f"Encrypted draft file detected: {path}\n"
            "Pass --decrypt to decrypt in memory via jydecrypt, or decrypt it beforehand with:\n"
            f"  ./tools/jydecrypt/bin/jydecrypt --out <dir> {path.parent}"
        )

    jydecrypt = find_jydecrypt_binary()
    if jydecrypt is None:
        raise EncryptedDraftError(
            f"Encrypted draft file detected ({path}), but jydecrypt binary was not found."
        )

    proc = subprocess.run(
        [str(jydecrypt), "--stdout", str(path)],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise EncryptedDraftError(f"jydecrypt failed for {path}: {err}")

    return json.loads(proc.stdout.decode("utf-8"))


def write_json_file(path: Path, data: Dict[str, Any], encrypt: bool = False) -> None:
    """Write a draft JSON file as plaintext or encrypted via local jydecrypt --encrypt."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if not encrypt:
        path.write_bytes(raw_bytes)
        return

    jydecrypt = find_jydecrypt_binary()
    if jydecrypt is None:
        # Fallback to plaintext if jydecrypt isn't available
        path.write_bytes(raw_bytes)
        return

    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(raw_bytes)

    try:
        proc = subprocess.run(
            [str(jydecrypt), "--encrypt", "--out", str(path), str(tmp_path)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise EncryptedDraftError(f"Failed to encode draft file {path}: {err}")
    finally:
        tmp_path.unlink(missing_ok=True)


def _try_read_meta_info(draft_dir: Path, auto_decrypt: bool) -> Optional[Dict[str, Any]]:
    meta_path = draft_dir / "draft_meta_info.json"
    if not meta_path.is_file():
        return None
    if not is_probably_plaintext_json(meta_path) and not auto_decrypt:
        return None
    try:
        return read_json_file(meta_path, auto_decrypt=auto_decrypt)
    except Exception:
        return None


def _pick_root_draft_json(draft_dir: Path, auto_decrypt: bool) -> Optional[Path]:
    """Pick the best available root draft JSON (preferring plaintext if auto_decrypt is off)."""
    candidates = [
        draft_dir / "draft_info.json",
        draft_dir / "draft_content.json",
        draft_dir / "template.json",
        draft_dir / "template.json.bak",
    ]
    existing = [p for p in candidates if p.is_file()]
    if not existing:
        return None

    if not auto_decrypt:
        for p in existing:
            if is_probably_plaintext_json(p):
                return p
    return existing[0]


def discover_draft_timelines(target: Path, auto_decrypt: bool = False) -> LoadedDraft:
    """Discover all timelines inside a draft folder or from a single draft JSON file."""
    target = target.expanduser().resolve()
    if target.is_file():
        parent = target.parent
        meta = _try_read_meta_info(parent, auto_decrypt=auto_decrypt)
        draft_name = (meta or {}).get("draft_name") or parent.name or target.stem
        return LoadedDraft(
            draft_name=str(draft_name),
            draft_dir=parent,
            timelines=[
                DraftTimelineEntry(
                    timeline_id=target.stem,
                    name=str(draft_name),
                    json_path=target,
                    is_main=True,
                )
            ],
            meta_info=meta,
        )

    if not target.is_dir():
        raise FileNotFoundError(f"Draft path does not exist: {target}")

    meta = _try_read_meta_info(target, auto_decrypt=auto_decrypt)
    draft_name = str((meta or {}).get("draft_name") or target.name)

    project_json = target / "Timelines" / "project.json"
    entries: List[DraftTimelineEntry] = []

    if project_json.is_file() and is_probably_plaintext_json(project_json):
        proj = read_json_file(project_json, auto_decrypt=False)
        main_id = proj.get("main_timeline_id", "")
        for item in proj.get("timelines", []):
            if item.get("is_marked_delete", False):
                continue
            tid = str(item.get("id", ""))
            tname = str(item.get("name") or tid or draft_name)
            t_dir = target / "Timelines" / tid
            t_json = _pick_root_draft_json(t_dir, auto_decrypt=auto_decrypt) if t_dir.is_dir() else None
            if t_json is None and tid == main_id:
                t_json = _pick_root_draft_json(target, auto_decrypt=auto_decrypt)
            if t_json is not None:
                entries.append(
                    DraftTimelineEntry(
                        timeline_id=tid,
                        name=tname,
                        json_path=t_json,
                        is_main=(tid == main_id),
                    )
                )

    if not entries:
        root_json = _pick_root_draft_json(target, auto_decrypt=auto_decrypt)
        if root_json is None:
            raise FileNotFoundError(
                f"No draft_info.json or draft_content.json found in: {target}"
            )
        entries.append(
            DraftTimelineEntry(
                timeline_id="main",
                name=draft_name,
                json_path=root_json,
                is_main=True,
            )
        )
    elif not any(e.is_main for e in entries):
        entries[0].is_main = True

    return LoadedDraft(
        draft_name=draft_name,
        draft_dir=target,
        timelines=entries,
        meta_info=meta,
    )


def default_draft_roots() -> List[Path]:
    """Return standard macOS JianyingPro and CapCut draft root directories."""
    home = Path.home()
    return [
        home / "Movies" / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft",
        home / "Movies" / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft",
    ]


def scan_local_drafts(extra_roots: Optional[List[Path]] = None) -> List[Dict[str, Any]]:
    """Scan known Jianying / CapCut draft directories on this machine."""
    roots = list(default_draft_roots())
    if extra_roots:
        roots.extend(extra_roots)

    results: List[Dict[str, Any]] = []
    seen: set = set()
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            resolved = str(child.resolve())
            if resolved in seen:
                continue
            has_draft = (child / "draft_info.json").is_file() or (child / "draft_content.json").is_file()
            if not has_draft:
                continue
            seen.add(resolved)
            info_file = child / "draft_info.json"
            if not info_file.is_file():
                info_file = child / "draft_content.json"
            cover_file = child / "draft_cover.jpg"
            try:
                mtime = info_file.stat().st_mtime
            except OSError:
                mtime = 0.0
            results.append(
                {
                    "name": child.name,
                    "path": resolved,
                    "encrypted": not is_probably_plaintext_json(info_file),
                    "app": "CapCut" if "CapCut" in str(root) else "JianyingPro",
                    "cover_path": str(cover_file.resolve()) if cover_file.is_file() else "",
                    "modified_ts": mtime,
                }
            )
    results.sort(key=lambda r: r.get("modified_ts", 0.0), reverse=True)
    return results
