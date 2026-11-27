#!/usr/bin/env python3
"""
Validates docs/v1/manifest.json integrity, schema fields, and OFL license presence.
Optionally verifies remote URLs return HTTP 200/302 with --check-urls.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
MANIFEST_FILE = ROOT_DIR / "docs" / "v1" / "manifest.json"
LICENSES_DIR = ROOT_DIR / "licenses"

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_FIELDS = (
    "id",
    "version",
    "releaseTag",
    "assetName",
    "displayName",
    "displayNameEn",
    "cssFamily",
    "category",
    "scripts",
    "languages",
    "archiveSizeBytes",
    "sha256",
    "downloadUrl",
    "licenseName",
    "faces",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate ReadSilo font manifest.")
    parser.add_argument("--check-urls", action="store_true", help="Send HEAD requests to verify downloadUrl reachability.")
    args = parser.parse_args()

    if not MANIFEST_FILE.is_file():
        print(f"ERROR: Missing manifest at {MANIFEST_FILE}", file=sys.stderr)
        return 1

    data = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != 1:
        print("ERROR: schemaVersion must be 1", file=sys.stderr)
        return 1

    fonts = data.get("fonts")
    if not isinstance(fonts, list):
        print("ERROR: 'fonts' must be a list", file=sys.stderr)
        return 1

    seen_ids: set[str] = set()
    errors: list[str] = []

    for idx, item in enumerate(fonts):
        fid = item.get("id", f"<index {idx}>")
        if fid in seen_ids:
            errors.append(f"Duplicate font id: {fid}")
        seen_ids.add(fid)

        for field in REQUIRED_FIELDS:
            val = item.get(field)
            if val is None or val == "" or val == []:
                errors.append(f"[{fid}] Missing or empty required field: {field}")

        if item.get("category") not in ("SERIF", "SANS", "MONO"):
            errors.append(f"[{fid}] Invalid category: {item.get('category')}")

        sha = str(item.get("sha256", ""))
        if not SHA256_RE.match(sha):
            errors.append(f"[{fid}] Invalid sha256 hex: {sha}")

        if int(item.get("archiveSizeBytes", 0)) <= 0:
            errors.append(f"[{fid}] archiveSizeBytes must be > 0")

        url = str(item.get("downloadUrl", ""))
        if not url.startswith("https://"):
            errors.append(f"[{fid}] downloadUrl must use https://")

        lic = LICENSES_DIR / f"{fid}-OFL.txt"
        if not lic.is_file():
            errors.append(f"[{fid}] Missing license notice file: {lic}")

        if args.check_urls and url.startswith("https://"):
            try:
                resp = requests.head(url, allow_redirects=True, timeout=30)
                if resp.status_code >= 400:
                    errors.append(f"[{fid}] downloadUrl returned HTTP {resp.status_code}: {url}")
            except Exception as exc:
                errors.append(f"[{fid}] downloadUrl check failed ({exc}): {url}")

    if errors:
        print("Manifest validation FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"Manifest validation PASSED ({len(fonts)} remote font pack(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())