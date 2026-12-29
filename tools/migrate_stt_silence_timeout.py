#!/usr/bin/env python3
"""Non-destructive migration helper for legacy OpenVoiceUI STT silence_timeout_ms profiles.

Why:
  Legacy profiles inherited ``stt.silence_timeout_ms = 3500`` from older
  ``profiles/default.json`` templates, overriding ``WebSpeechSTT.silenceDelayMs``
  (1400ms) and adding ~2.1s of dead wait on every WebSpeech voice turn.

Since then the default is 3500 ms again, in every engine: 1.4 s cut people off in the middle of a sentence.
Use this only for an installation that asks for the short pause.

Safety guarantees:
  * Dry-run by default (pass ``--apply`` to write changes).
  * Only updates profiles whose ``stt.silence_timeout_ms`` equals ``--from-ms`` (default 3500),
    preserving any profile's explicit custom timeout (e.g. 2000 or 5000).
  * Creates a timestamped backup copy (``<file>.bak-<stamp>``) BEFORE modifying any file;
    never deletes files.
  * Supports ``--rollback <stamp>`` to restore every backup from that run.

Usage:
  python3 tools/migrate_stt_silence_timeout.py --root /path/to/clients
  python3 tools/migrate_stt_silence_timeout.py --root /path/to/clients --apply
  python3 tools/migrate_stt_silence_timeout.py --root /path/to/clients --rollback 20261221T080000Z
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_LEGACY_MS = 3500
DEFAULT_TARGET_MS = 1400
DEFAULT_PROFILE_NAMES = ("default.json", "comms-brain.json")


def find_profile_files(root: Path, profile_names: Tuple[str, ...] = DEFAULT_PROFILE_NAMES) -> List[Path]:
    """Find tenant OpenVoiceUI profile JSON files under ``root``.

    Supports both:
      * ``<root>/<tenant>/openvoiceui/profiles/<name>`` (fleet layout)
      * ``<root>/<name>`` (single profiles directory layout)
    """
    found: List[Path] = []
    if not root.exists():
        return found
    for name in profile_names:
        direct = root / name
        if direct.is_file():
            found.append(direct)
    for p in sorted(root.glob("*/openvoiceui/profiles/*.json")):
        if p.name in profile_names and p.is_file():
            found.append(p)
    # Deduplicate preserving order
    seen = set()
    unique: List[Path] = []
    for p in found:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(p)
    return unique


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    payload = json.dumps(data, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        # Never rm — leave tmp untouched or rename .failed; here just propagate
        raise


def migrate_profiles(
    root: Path,
    *,
    from_ms: int = DEFAULT_LEGACY_MS,
    to_ms: int = DEFAULT_TARGET_MS,
    apply: bool = False,
    stamp: Optional[str] = None,
    profile_names: Tuple[str, ...] = DEFAULT_PROFILE_NAMES,
) -> Dict[str, Any]:
    """Inspect (and when ``apply=True``, migrate) matching profile JSON files."""
    if to_ms < 500 or to_ms > 10000:
        raise ValueError(f"to_ms must be between 500 and 10000 (got {to_ms})")
    stamp = stamp or datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    files = find_profile_files(root, profile_names=profile_names)
    summary: Dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "stamp": stamp,
        "from_ms": from_ms,
        "to_ms": to_ms,
        "scanned": len(files),
        "matched": 0,
        "updated": 0,
        "skipped_custom": 0,
        "skipped_invalid": 0,
        "items": [],
    }
    for path in files:
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:
            summary["skipped_invalid"] += 1
            summary["items"].append({"path": str(path), "action": "invalid", "error": str(exc)})
            continue

        stt = data.get("stt") if isinstance(data, dict) else None
        if not isinstance(stt, dict):
            summary["skipped_custom"] += 1
            summary["items"].append({"path": str(path), "action": "skip-no-stt"})
            continue

        cur = stt.get("silence_timeout_ms")
        provider = stt.get("provider")
        if cur != from_ms:
            summary["skipped_custom"] += 1
            summary["items"].append({
                "path": str(path),
                "provider": provider,
                "current_ms": cur,
                "action": "skip-custom",
            })
            continue

        summary["matched"] += 1
        item: Dict[str, Any] = {
            "path": str(path),
            "provider": provider,
            "current_ms": cur,
            "new_ms": to_ms,
            "action": "would-update" if not apply else "updated",
        }
        if apply:
            backup = path.with_name(f"{path.name}.bak-{stamp}")
            shutil.copy2(path, backup)
            data["stt"]["silence_timeout_ms"] = to_ms
            _atomic_write_json(path, data)
            item["backup"] = str(backup)
            summary["updated"] += 1
        summary["items"].append(item)
    return summary


def rollback_profiles(
    root: Path,
    stamp: str,
    *,
    profile_names: Tuple[str, ...] = DEFAULT_PROFILE_NAMES,
) -> Dict[str, Any]:
    """Restore every ``<profile>.bak-<stamp>`` backup found under ``root`` (non-destructive)."""
    backups: List[Path] = []
    for name in profile_names:
        direct = root / f"{name}.bak-{stamp}"
        if direct.is_file():
            backups.append(direct)
    for p in sorted(root.glob(f"*/openvoiceui/profiles/*.json.bak-{stamp}")):
        if p.is_file():
            backups.append(p)
    restored = []
    for bak in backups:
        orig_name = bak.name.rsplit(f".bak-{stamp}", 1)[0]
        target = bak.with_name(orig_name)
        data = json.loads(bak.read_text(encoding="utf-8"))
        _atomic_write_json(target, data)
        restored.append({"backup": str(bak), "restored": str(target)})
    return {"stamp": stamp, "restored_count": len(restored), "restored": restored}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate legacy OpenVoiceUI stt.silence_timeout_ms=3500 profiles safely."
    )
    parser.add_argument("--root", type=Path, required=True, help="Root directory (<clients-root> or profiles dir)")
    parser.add_argument("--from-ms", type=int, default=DEFAULT_LEGACY_MS, help="Only migrate profiles pinned to this ms")
    parser.add_argument("--to-ms", type=int, default=DEFAULT_TARGET_MS, help="Target silence_timeout_ms (500..10000)")
    parser.add_argument("--apply", action="store_true", help="Write changes (default is dry-run)")
    parser.add_argument("--rollback", type=str, default=None, help="Restore backups from a previous --apply stamp")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary")
    args = parser.parse_args(argv)

    if args.rollback:
        res = rollback_profiles(args.root, args.rollback)
        if args.as_json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Rollback stamp={res['stamp']}: restored {res['restored_count']} profile(s)")
            for r in res["restored"]:
                print(f"  restored {r['restored']} <- {r['backup']}")
        return 0

    res = migrate_profiles(args.root, from_ms=args.from_ms, to_ms=args.to_ms, apply=args.apply)
    if args.as_json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"[{res['mode']}] scanned={res['scanned']} matched={res['matched']} "
            f"updated={res['updated']} skipped_custom={res['skipped_custom']} "
            f"invalid={res['skipped_invalid']} (from={res['from_ms']}ms -> to={res['to_ms']}ms)"
        )
        for item in res["items"]:
            print(f"  {item['action']:12s} {item.get('provider') or '-':10s} {item['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
