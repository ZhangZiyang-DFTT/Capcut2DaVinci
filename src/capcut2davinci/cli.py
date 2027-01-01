"""CLI entry point for Capcut2DaVinci."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .exporters import export_aaf, export_fcp7_xml, export_srt, export_summary_json, export_title_fcpxml
from .roundtrip import preview_graded_relink, relink_graded_xml_to_draft
from .exporters.summary_json import timeline_to_dict
from .loader import EncryptedDraftError, discover_draft_timelines, read_json_file, scan_local_drafts
from .parser import parse_draft_to_timeline


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", name).strip()
    return cleaned or "timeline"


def _cmd_list(args: argparse.Namespace) -> int:
    drafts = scan_local_drafts()
    if args.json:
        print(json.dumps(drafts, ensure_ascii=False, indent=2))
        return 0
    if not drafts:
        print("No local JianyingPro / CapCut drafts found.")
        return 0
    for idx, d in enumerate(drafts, start=1):
        enc_tag = "encrypted" if d["encrypted"] else "plaintext"
        print(f"[{idx}] ({d['app']}, {enc_tag}) {d['name']} -> {d['path']}")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    target = Path(args.draft_path)
    try:
        loaded = discover_draft_timelines(target, auto_decrypt=args.decrypt)
    except (FileNotFoundError, EncryptedDraftError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    timelines_out: List[Dict[str, Any]] = []
    for entry in loaded.timelines:
        try:
            raw = read_json_file(entry.json_path, auto_decrypt=args.decrypt)
        except EncryptedDraftError as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 1

        tl = parse_draft_to_timeline(
            raw,
            probe_media=not args.no_probe,
            draft_name_override=entry.name,
            draft_dir=str(loaded.draft_dir),
            relink_dirs=getattr(args, "relink_dir", None) or (),
            relink_existing=bool(getattr(args, "relink_existing", False)),
        )
        tl_dict = timeline_to_dict(tl)
        tl_dict["is_main"] = entry.is_main
        timelines_out.append(tl_dict)

    cover_path = loaded.draft_dir / "draft_cover.jpg"
    payload = {
        "draft_name": loaded.draft_name,
        "draft_dir": str(loaded.draft_dir),
        "cover_path": str(cover_path) if cover_path.is_file() else "",
        "timelines": timelines_out,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _cmd_convert(args: argparse.Namespace) -> int:
    target = Path(args.draft_path)
    try:
        loaded = discover_draft_timelines(target, auto_decrypt=args.decrypt)
    except (FileNotFoundError, EncryptedDraftError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    selected = loaded.timelines
    if args.timeline:
        q = args.timeline.strip()
        selected = [t for t in selected if t.timeline_id == q or t.name == q]
        if not selected:
            print(f"Error: timeline '{args.timeline}' not found in {loaded.draft_dir}", file=sys.stderr)
            return 1
    elif not args.all_timelines:
        selected = [next((t for t in selected if t.is_main), selected[0])]

    out_dir = Path(args.out).expanduser().resolve() if args.out else Path.cwd() / "output"
    out_dir.mkdir(parents=True, exist_ok=True)

    multi = len(selected) > 1
    exported_items: List[Dict[str, Any]] = []

    for entry in selected:
        try:
            raw = read_json_file(entry.json_path, auto_decrypt=args.decrypt)
        except EncryptedDraftError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        seq_name = loaded.draft_name if not multi else f"{loaded.draft_name}_{entry.name}"
        timeline = parse_draft_to_timeline(
            raw,
            probe_media=not args.no_probe,
            draft_name_override=seq_name,
            draft_dir=str(loaded.draft_dir),
            relink_dirs=getattr(args, "relink_dir", None) or (),
            relink_existing=bool(getattr(args, "relink_existing", False)),
        )

        safe_stem = _sanitize_filename(seq_name)
        summary_path = out_dir / f"{safe_stem}_timeline.json"
        export_summary_json(timeline, summary_path)

        fmt = getattr(args, "format", "xml")
        sub_fmt = getattr(args, "subtitle_format", "none")
        if fmt == "none" and sub_fmt == "none" and not args.json_only:
            err_msg = "At least one of --format (xml/aaf/both) or --subtitle-format (srt/title/both) must be enabled."
            if args.json_result:
                print(json.dumps({"error": err_msg}, ensure_ascii=False), file=sys.stderr)
            else:
                print(f"Error: {err_msg}", file=sys.stderr)
            return 1

        xml_path_str = ""
        aaf_path_str = ""
        srt_path_str = ""
        title_fcpxml_path_str = ""
        if not args.json_only:
            if fmt in ("xml", "both"):
                xml_path = out_dir / f"{safe_stem}.xml"
                export_fcp7_xml(timeline, xml_path)
                xml_path_str = str(xml_path)
                if not args.json_result:
                    print(f"XML exported:     {xml_path}")
            if fmt in ("aaf", "both"):
                aaf_path = out_dir / f"{safe_stem}.aaf"
                export_aaf(timeline, aaf_path)
                aaf_path_str = str(aaf_path)
                if not args.json_result:
                    print(f"AAF exported:     {aaf_path}")
            if sub_fmt != "none":
                active_subs = sum(len(st.segments) for st in timeline.subtitle_tracks if not st.mute)
                if active_subs == 0:
                    timeline.warnings.append("该草稿中未检测到字幕或文本片段（已生成空字幕文件）。")
                if sub_fmt in ("srt", "both"):
                    srt_path = out_dir / f"{safe_stem}.srt"
                    export_srt(timeline, srt_path)
                    srt_path_str = str(srt_path)
                    if not args.json_result:
                        print(f"SRT exported:     {srt_path}")
                if sub_fmt in ("title", "both"):
                    title_path = out_dir / f"{safe_stem}_titles.fcpxml"
                    export_title_fcpxml(timeline, title_path)
                    title_fcpxml_path_str = str(title_path)
                    if not args.json_result:
                        print(f"Titles exported:  {title_path}")
        if not args.json_result:
            print(f"Summary exported: {summary_path}")
            for w in timeline.warnings:
                print(f"  [Warning] {w}", file=sys.stderr)

        exported_items.append(
            {
                "timeline_id": timeline.timeline_id,
                "timeline_name": seq_name,
                "xml_path": xml_path_str,
                "aaf_path": aaf_path_str,
                "srt_path": srt_path_str,
                "title_fcpxml_path": title_fcpxml_path_str,
                "summary_path": str(summary_path),
                "warnings": timeline.warnings,
            }
        )

    if args.json_result:
        print(json.dumps({"exported": exported_items}, ensure_ascii=False))

    return 0


def _cmd_preview_relink(args: argparse.Namespace) -> int:
    try:
        payload = preview_graded_relink(
            Path(args.draft_path),
            Path(args.xml),
            timeline_id=args.timeline,
            probe_media=not args.no_probe,
            relink_dirs=args.relink_dir or (),
            preserve_audio=not args.no_preserve_audio,
            exclude_names=args.exclude or (),
        )
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _cmd_relink_xml(args: argparse.Namespace) -> int:
    try:
        payload = relink_graded_xml_to_draft(
            Path(args.draft_path),
            Path(args.xml),
            output_dir=Path(args.out) if args.out else None,
            new_draft_name=args.name,
            timeline_id=args.timeline,
            probe_media=not args.no_probe,
            relink_dirs=args.relink_dir or (),
            reset_transform=bool(args.reset_transform),
            preserve_audio=not args.no_preserve_audio,
            copy_media=not bool(args.no_copy_media),
            relink_mode=args.mode,
            exclude_names=args.exclude or (),
        )
    except Exception as exc:
        if args.json_result:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json_result:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"New draft created: {payload['new_draft_dir']}")
        print(f"Mode:              {payload['relink_mode']}")
        print(f"Matched segments:  {payload['matched_count']}/{payload['total_segments']}")
        if payload.get("stacked_tracks_count", 0) > 0:
            print(f"Stacked tracks:    {payload['stacked_tracks_count']} graded track(s)")
        if payload["audio_preserved_count"] > 0:
            print(f"Audio preserved:   {payload['audio_preserved_count']} segment(s)")
        for w in payload["warnings"]:
            print(f"  [Warning] {w}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="capcut2davinci",
        description="Convert Jianying / CapCut drafts into DaVinci Resolve FCP7 XML timelines.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="Scan local JianyingPro and CapCut draft folders.")
    p_list.add_argument("--json", action="store_true", help="Output draft list as JSON.")
    p_list.set_defaults(func=_cmd_list)

    p_insp = sub.add_parser("inspect", help="Inspect draft timelines as structured JSON without writing files.")
    p_insp.add_argument("draft_path", help="Path to draft directory or JSON file")
    p_insp.add_argument("--decrypt", action="store_true", help="Auto-decrypt encrypted drafts via local jydecrypt")
    p_insp.add_argument("--no-probe", action="store_true", help="Skip ffprobe media inspection")
    p_insp.add_argument("--relink-dir", action="append", default=[], help="Directory to search for relinking media files")
    p_insp.add_argument("--relink-existing", action="store_true", help="Also relink online files if matched in --relink-dir")
    p_insp.set_defaults(func=_cmd_inspect)

    p_conv = sub.add_parser("convert", help="Convert a draft directory or draft JSON file to FCP7 XML.")
    p_conv.add_argument("draft_path", help="Path to draft directory or draft_info.json / draft_content.json")
    p_conv.add_argument("-o", "--out", help="Output directory (default: ./output)")
    p_conv.add_argument(
        "-f",
        "--format",
        choices=["xml", "aaf", "both", "none"],
        default="xml",
        help="Timeline export format: xml (FCP7 xmeml v5), aaf (Avid/Resolve AAF), both, or none (subtitle-only)",
    )
    p_conv.add_argument(
        "--subtitle-format",
        choices=["none", "srt", "title", "both"],
        default="none",
        help="Subtitle export format: none, srt (.srt), title (FCPXML Basic Title .fcpxml), or both",
    )
    p_conv.add_argument("--all-timelines", action="store_true", help="Export all timelines in Timelines/project.json")
    p_conv.add_argument("--timeline", help="Export a specific timeline by ID or name")
    p_conv.add_argument("--decrypt", action="store_true", help="Auto-decrypt encrypted drafts via local jydecrypt")
    p_conv.add_argument("--no-probe", action="store_true", help="Skip ffprobe media inspection")
    p_conv.add_argument("--relink-dir", action="append", default=[], help="Directory to search for relinking media files")
    p_conv.add_argument("--relink-existing", action="store_true", help="Also relink online files if matched in --relink-dir")
    p_conv.add_argument("--json-only", action="store_true", help="Only export *_timeline.json without XML")
    p_conv.add_argument("--json-result", action="store_true", help="Output export result as JSON")
    p_conv.set_defaults(func=_cmd_convert)

    p_prev = sub.add_parser("preview-relink", help="Preview matching between an existing draft and a graded FCP7 XML.")
    p_prev.add_argument("draft_path", help="Path to original Jianying / CapCut draft directory")
    p_prev.add_argument("--xml", required=True, help="Path to DaVinci Resolve graded FCP7 XML")
    p_prev.add_argument("--timeline", help="Specific timeline ID or name")
    p_prev.add_argument("--no-probe", action="store_true", help="Skip ffprobe media inspection")
    p_prev.add_argument("--relink-dir", action="append", default=[], help="Directory to search for moved graded media files")
    p_prev.add_argument("--no-preserve-audio", action="store_true", help="Do not split original audio when graded clip is silent")
    p_prev.add_argument("--exclude", action="append", default=[], help="Exclude clips whose name or path contains this substring (repeatable)")
    p_prev.set_defaults(func=_cmd_preview_relink)

    p_rel = sub.add_parser("relink-xml", help="Clone a Jianying draft and replace video clips from a graded FCP7 XML.")
    p_rel.add_argument("draft_path", help="Path to original Jianying / CapCut draft directory")
    p_rel.add_argument("--xml", required=True, help="Path to DaVinci Resolve graded FCP7 XML")
    p_rel.add_argument("-o", "--out", help="Output parent directory (default: ~/Movies/Capcut2DaVinci Exports)")
    p_rel.add_argument("--name", help="New draft folder name (default: <orig_name>_调色回批)")
    p_rel.add_argument("--timeline", help="Specific timeline ID or name")
    p_rel.add_argument("--no-probe", action="store_true", help="Skip ffprobe media inspection")
    p_rel.add_argument("--relink-dir", action="append", default=[], help="Directory to search for moved graded media files")
    p_rel.add_argument("--exclude", action="append", default=[], help="Exclude clips whose name or path contains this substring (repeatable)")
    p_rel.add_argument(
        "--mode",
        choices=["stack", "replace"],
        default="stack",
        help="Relink mode: stack (default, keep original tracks hidden to preserve all audio/effects & add graded tracks right above) or replace (in-place)",
    )
    p_rel.add_argument("--reset-transform", action="store_true", help="Reset Jianying scale/position/rotation when sizing is baked in Resolve")
    p_rel.add_argument("--no-preserve-audio", action="store_true", help="Do not preserve original embedded audio when graded clip has no audio")
    p_rel.add_argument("--copy-media", action="store_true", help="Copy graded clips into <new_draft>/Resources/local (enabled by default)")
    p_rel.add_argument("--no-copy-media", action="store_true", help="Reference graded clips by absolute path instead of copying into Resources/local")
    p_rel.add_argument("--json-result", action="store_true", help="Output result as JSON")
    p_rel.set_defaults(func=_cmd_relink_xml)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
