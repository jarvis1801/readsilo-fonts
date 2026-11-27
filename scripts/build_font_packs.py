#!/usr/bin/env python3
"""
Builds ReadSilo WOFF2 font packs from upstream repositories (Google Fonts / GitHub Releases),
generates release .zip archives + bundled files, collects OFL licenses, and updates docs/v1/manifest.json.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from fontTools.ttLib import TTFont
from fontTools.ttLib.woff2 import compress as woff2_compress

ROOT_DIR = Path(__file__).resolve().parent.parent
SOURCES_FILE = ROOT_DIR / "sources.json"
MANIFEST_FILE = ROOT_DIR / "docs" / "v1" / "manifest.json"
LICENSES_DIR = ROOT_DIR / "licenses"
NOTICES_FILE = ROOT_DIR / "THIRD_PARTY_NOTICES.md"
CACHE_DIR = ROOT_DIR / ".cache"
DIST_DIR = ROOT_DIR / "dist"

HTTP_TIMEOUT_SEC = 120


def github_headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "User-Agent": "readsilo-fonts-builder/1.0",
        "Accept": accept,
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def download_file(url: str, dest: Path, headers: dict[str, str] | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    with requests.get(
        url,
        headers=headers or {"User-Agent": "readsilo-fonts-builder/1.0"},
        stream=True,
        timeout=HTTP_TIMEOUT_SEC,
        allow_redirects=True,
    ) as resp:
        resp.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    fh.write(chunk)
    tmp.replace(dest)
    return dest


def fetch_json(url: str) -> Any:
    resp = requests.get(url, headers=github_headers(), timeout=HTTP_TIMEOUT_SEC)
    resp.raise_for_status()
    return resp.json()


def sha256_hex(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_candidate_static_filename(name: str) -> bool:
    lower = name.lower()
    excluded = ("thin", "extralight", "ultralight", "light", "extrabold", "ultrabold", "black", "heavy", "condensed")
    if any(tok in lower for tok in excluded) and "[" not in lower:
        return False
    return True


def fetch_google_fonts_source(font_entry: dict[str, Any], work_dir: Path) -> tuple[list[Path], Path | None]:
    gf_path = font_entry["source"]["path"].strip("/")
    api_url = f"https://api.github.com/repos/google/fonts/contents/{gf_path}"
    items = fetch_json(api_url)
    if not isinstance(items, list):
        raise RuntimeError(f"Unexpected GitHub API response for {api_url}")

    license_path: Path | None = None
    font_files: list[Path] = []
    static_dir_url: str | None = None

    top_fonts = [
        item for item in items
        if item.get("type") == "file" and str(item.get("name", "")).lower().endswith((".ttf", ".otf"))
    ]
    has_variable_top = any("[" in str(item.get("name", "")) for item in top_fonts)

    for item in items:
        name = str(item.get("name", ""))
        lower = name.lower()
        item_type = item.get("type")
        dl_url = item.get("download_url")

        if item_type == "file" and lower in ("ofl.txt", "license.txt", "license"):
            if dl_url:
                license_path = download_file(dl_url, work_dir / "OFL.txt")
        elif item_type == "dir" and lower == "static":
            static_dir_url = item.get("url")
        elif item_type == "file" and lower.endswith((".ttf", ".otf")) and dl_url:
            if has_variable_top and "[" not in name:
                continue
            if not has_variable_top and len(top_fonts) > 4 and not is_candidate_static_filename(name):
                continue
            font_files.append(download_file(dl_url, work_dir / "raw" / name))

    if not font_files and static_dir_url:
        static_items = fetch_json(static_dir_url)
        if isinstance(static_items, list):
            for item in static_items:
                name = str(item.get("name", ""))
                dl_url = item.get("download_url")
                if item.get("type") == "file" and name.lower().endswith((".ttf", ".otf")) and dl_url:
                    if is_candidate_static_filename(name):
                        font_files.append(download_file(dl_url, work_dir / "raw" / name))

    if not font_files:
        raise RuntimeError(f"No font files found in google/fonts/{gf_path}")

    return font_files, license_path


def fetch_repo_license(repo: str, license_repo_path: str | None, dest: Path) -> Path | None:
    candidates = [license_repo_path] if license_repo_path else []
    candidates.extend(["OFL.txt", "LICENSE", "LICENSE.txt", "LICENSE.md"])
    seen: set[str] = set()
    for rel in candidates:
        if not rel or rel in seen:
            continue
        seen.add(rel)
        url = f"https://raw.githubusercontent.com/{repo}/HEAD/{rel.lstrip('/')}"
        try:
            return download_file(url, dest)
        except Exception:
            continue
    return None


def fetch_github_release_source(font_entry: dict[str, Any], work_dir: Path) -> tuple[list[Path], Path | None]:
    src = font_entry["source"]
    repo = src["repo"]
    tag = src.get("tag", "latest")
    if tag == "latest":
        rel_url = f"https://api.github.com/repos/{repo}/releases/latest"
    else:
        rel_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"

    release_data = fetch_json(rel_url)
    assets = release_data.get("assets", [])
    font_files: list[Path] = []

    asset_patterns = src.get("assetPatterns", [])
    if asset_patterns:
        for pattern in asset_patterns:
            matched = [a for a in assets if fnmatch.fnmatch(a["name"], pattern)]
            if not matched:
                raise RuntimeError(f"No asset matching '{pattern}' in {repo} ({tag})")
            for asset in matched:
                out = download_file(asset["browser_download_url"], work_dir / "raw" / asset["name"])
                font_files.append(out)

    zip_pattern = src.get("zipAssetPattern")
    if zip_pattern:
        matched_zips = [a for a in assets if fnmatch.fnmatch(a["name"], zip_pattern)]
        if not matched_zips:
            raise RuntimeError(f"No zip asset matching '{zip_pattern}' in {repo} ({tag})")
        zip_asset = matched_zips[0]
        zip_path = download_file(zip_asset["browser_download_url"], work_dir / "raw" / zip_asset["name"])
        member_patterns = src.get("zipMemberPatterns", ["*.woff2", "*.ttf", "*.otf"])
        extract_dir = work_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir() or info.filename.startswith("__MACOSX"):
                    continue
                if any(fnmatch.fnmatch(info.filename, pat) or fnmatch.fnmatch(Path(info.filename).name, pat) for pat in member_patterns):
                    target = (extract_dir / Path(info.filename).name).resolve()
                    if extract_dir.resolve() not in target.parents:
                        raise RuntimeError(f"Unsafe zip member path: {info.filename}")
                    with zf.open(info, "r") as src_f, target.open("wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    font_files.append(target)

    if not font_files:
        raise RuntimeError(f"No font files collected from release of {repo}")

    license_path = fetch_repo_license(repo, src.get("licenseRepoPath"), work_dir / "OFL.txt")
    return font_files, license_path


def inspect_font_metadata(font_path: Path) -> dict[str, Any]:
    if font_path.suffix.lower() == ".woff2":
        # WOFF2 can also be opened directly by TTFont when brotli is installed
        tt = TTFont(str(font_path))
    else:
        tt = TTFont(str(font_path))

    try:
        is_variable = "fvar" in tt
        min_w = 400
        max_w = 400
        if is_variable:
            for axis in tt["fvar"].axes:
                if axis.axisTag == "wght":
                    min_w = int(round(axis.minValue))
                    max_w = int(round(axis.maxValue))
                    break

        os2 = tt["OS/2"] if "OS/2" in tt else None
        head = tt["head"] if "head" in tt else None
        weight_class = int(os2.usWeightClass) if os2 is not None else 400
        is_italic = False
        if os2 is not None and (os2.fsSelection & 0x01):
            is_italic = True
        elif head is not None and (head.macStyle & 0x02):
            is_italic = True
        elif "italic" in font_path.stem.lower():
            is_italic = True

        version_str = ""
        if "name" in tt:
            for rec in tt["name"].names:
                if rec.nameID == 5:
                    try:
                        version_str = rec.toUnicode()
                        break
                    except Exception:
                        pass

        return {
            "path": font_path,
            "is_variable": is_variable,
            "min_weight": min_w,
            "max_weight": max_w,
            "weight_class": weight_class,
            "is_italic": is_italic,
            "upstream_version": version_str,
        }
    finally:
        tt.close()


def select_faces(font_paths: list[Path]) -> tuple[bool, list[dict[str, Any]]]:
    infos = [inspect_font_metadata(p) for p in font_paths]
    var_infos = [i for i in infos if i["is_variable"]]

    if var_infos:
        selected: list[dict[str, Any]] = []
        normal_var = next((i for i in var_infos if not i["is_italic"]), None)
        italic_var = next((i for i in var_infos if i["is_italic"]), None)
        if normal_var:
            selected.append({
                "src": normal_var["path"],
                "out_name": "variable.woff2",
                "css_weight": f"{normal_var['min_weight']} {normal_var['max_weight']}",
                "css_style": "normal",
                "weight_values": [normal_var["min_weight"], normal_var["max_weight"]],
            })
        if italic_var:
            selected.append({
                "src": italic_var["path"],
                "out_name": "variable-italic.woff2",
                "css_weight": f"{italic_var['min_weight']} {italic_var['max_weight']}",
                "css_style": "italic",
                "weight_values": [italic_var["min_weight"], italic_var["max_weight"]],
            })
        if selected:
            return True, selected

    # Static fallback: pick Regular (400), Bold (700 -> fallback 600/500), plus Italic variants
    normals = [i for i in infos if not i["is_italic"]]
    italics = [i for i in infos if i["is_italic"]]

    def pick_closest(pool: list[dict[str, Any]], targets: list[int]) -> dict[str, Any] | None:
        for t in targets:
            for item in pool:
                if item["weight_class"] == t:
                    return item
        return None

    selected_static: list[dict[str, Any]] = []
    regular = pick_closest(normals, [400, 350, 450, 300, 500])
    if regular is None and normals:
        regular = sorted(normals, key=lambda x: abs(x["weight_class"] - 400))[0]

    bold = pick_closest(normals, [700, 650, 600, 500])
    if bold is not None and regular is not None and bold["path"] == regular["path"]:
        bold = None

    if regular:
        selected_static.append({
            "src": regular["path"],
            "out_name": "regular.woff2",
            "css_weight": "400",
            "css_style": "normal",
            "weight_values": [regular["weight_class"]],
        })
    if bold:
        selected_static.append({
            "src": bold["path"],
            "out_name": "bold.woff2",
            "css_weight": "700",
            "css_style": "normal",
            "weight_values": [bold["weight_class"]],
        })

    italic_reg = pick_closest(italics, [400, 350, 450, 500])
    italic_bold = pick_closest(italics, [700, 650, 600, 500])
    if italic_bold is not None and italic_reg is not None and italic_bold["path"] == italic_reg["path"]:
        italic_bold = None

    if italic_reg:
        selected_static.append({
            "src": italic_reg["path"],
            "out_name": "italic.woff2",
            "css_weight": "400",
            "css_style": "italic",
            "weight_values": [italic_reg["weight_class"]],
        })
    if italic_bold:
        selected_static.append({
            "src": italic_bold["path"],
            "out_name": "bold-italic.woff2",
            "css_weight": "700",
            "css_style": "italic",
            "weight_values": [italic_bold["weight_class"]],
        })

    if not selected_static:
        raise RuntimeError("Could not select any valid static or variable font faces.")

    return False, selected_static


def convert_to_woff2(src_path: Path, dst_path: Path) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if src_path.suffix.lower() == ".woff2":
        shutil.copy2(src_path, dst_path)
    else:
        woff2_compress(str(src_path), str(dst_path))


def process_font(font_entry: dict[str, Any], github_repo: str) -> dict[str, Any]:
    font_id = font_entry["id"]
    version = font_entry["version"]
    delivery = font_entry.get("delivery", "ON_DEMAND")
    print(f"\n==> Processing [{font_id}] v{version} ({delivery})")

    work_dir = CACHE_DIR / f"{font_id}_v{version}"
    work_dir.mkdir(parents=True, exist_ok=True)

    source_type = font_entry["source"]["type"]
    if source_type == "google_fonts":
        raw_fonts, license_path = fetch_google_fonts_source(font_entry, work_dir)
    elif source_type == "github_release":
        raw_fonts, license_path = fetch_github_release_source(font_entry, work_dir)
    else:
        raise ValueError(f"Unsupported source type: {source_type}")

    if license_path and license_path.is_file():
        LICENSES_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(license_path, LICENSES_DIR / f"{font_id}-OFL.txt")
    else:
        print(f"  [WARN] No OFL.txt/LICENSE downloaded for {font_id}")

    is_variable, chosen_faces = select_faces(raw_fonts)

    stage_dir = work_dir / "stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    faces_meta: list[dict[str, Any]] = []
    all_weights: list[int] = []
    for face in chosen_faces:
        out_woff2 = stage_dir / face["out_name"]
        convert_to_woff2(face["src"], out_woff2)
        size_kb = out_woff2.stat().st_size / 1024.0
        print(f"  + {face['out_name']} ({size_kb:.1f} KB, weight={face['css_weight']}, style={face['css_style']})")
        faces_meta.append({
            "file": face["out_name"],
            "weight": face["css_weight"],
            "style": face["css_style"],
        })
        all_weights.extend(face["weight_values"])

    if license_path and license_path.is_file():
        shutil.copy2(license_path, stage_dir / "OFL.txt")

    pack_metadata = {
        "id": font_id,
        "version": version,
        "displayName": font_entry["displayName"],
        "displayNameEn": font_entry["displayNameEn"],
        "cssFamily": font_entry["cssFamily"],
        "category": font_entry["category"],
        "scripts": font_entry["scripts"],
        "languages": font_entry["languages"],
        "isVariable": is_variable,
        "sizeAdjustPercent": font_entry.get("sizeAdjustPercent", 100),
        "licenseName": font_entry.get("licenseName", "SIL OFL 1.1"),
        "faces": faces_meta,
    }
    (stage_dir / "pack.json").write_text(
        json.dumps(pack_metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if delivery == "BUNDLED":
        bundled_dir = DIST_DIR / "bundled" / font_id
        if bundled_dir.exists():
            shutil.rmtree(bundled_dir)
        shutil.copytree(stage_dir, bundled_dir)
        total_bytes = sum(f.stat().st_size for f in bundled_dir.glob("*.woff2"))
        print(f"  => Bundled into {bundled_dir} ({total_bytes / 1024.0:.1f} KB woff2)")
        return {
            "delivery": "BUNDLED",
            "pack": pack_metadata,
            "woff2Bytes": total_bytes,
        }

    # ON_DEMAND: create immutable GitHub Release ZIP (store .woff2 uncompressed since Brotli is already optimal)
    slug = font_entry.get("releaseSlug", font_id.replace("_", "-"))
    release_tag = f"{slug}-v{version}"
    zip_name = f"{release_tag}.zip"
    release_dir = DIST_DIR / "releases" / release_tag
    release_dir.mkdir(parents=True, exist_ok=True)
    zip_path = release_dir / zip_name

    with zipfile.ZipFile(zip_path, "w") as zf:
        for file_path in sorted(stage_dir.iterdir()):
            if not file_path.is_file():
                continue
            comp_type = zipfile.ZIP_STORED if file_path.suffix.lower() == ".woff2" else zipfile.ZIP_DEFLATED
            zf.write(file_path, arcname=file_path.name, compress_type=comp_type)

    archive_bytes = zip_path.stat().st_size
    archive_sha = sha256_hex(zip_path)
    download_url = f"https://github.com/{github_repo}/releases/download/{release_tag}/{zip_name}"
    license_url = f"https://raw.githubusercontent.com/{github_repo}/main/licenses/{font_id}-OFL.txt"

    print(f"  => Archive {zip_path.name}: {archive_bytes / (1024 * 1024):.2f} MB (sha256={archive_sha[:12]}...)")

    manifest_item = {
        "id": font_id,
        "version": version,
        "releaseTag": release_tag,
        "assetName": zip_name,
        "displayName": font_entry["displayName"],
        "displayNameEn": font_entry["displayNameEn"],
        "cssFamily": font_entry["cssFamily"],
        "category": font_entry["category"],
        "scripts": font_entry["scripts"],
        "languages": font_entry["languages"],
        "isVariable": is_variable,
        "isRecommended": bool(font_entry.get("isRecommended", False)),
        "sizeAdjustPercent": font_entry.get("sizeAdjustPercent", 100),
        "archiveSizeBytes": archive_bytes,
        "sha256": archive_sha,
        "downloadUrl": download_url,
        "licenseName": font_entry.get("licenseName", "SIL OFL 1.1"),
        "licenseUrl": license_url,
        "description": font_entry.get("description", ""),
        "sampleText": font_entry.get("sampleText", ""),
        "faces": faces_meta,
    }
    return {
        "delivery": "ON_DEMAND",
        "manifest_item": manifest_item,
        "releaseTag": release_tag,
        "zipPath": str(zip_path),
    }


def regenerate_third_party_notices(sources_cfg: dict[str, Any]) -> None:
    lines = [
        "# Third-Party Font Notices",
        "",
        "All fonts distributed by ReadSilo are open-source typefaces licensed under the **SIL Open Font License (OFL) 1.1**.",
        "",
        "| Font ID | Display Name | License | Notice File |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for entry in sources_cfg["fonts"]:
        fid = entry["id"]
        lic_file = LICENSES_DIR / f"{fid}-OFL.txt"
        notice_col = f"`licenses/{fid}-OFL.txt`" if lic_file.is_file() else "Pending build"
        lines.append(
            f"| `{fid}` | {entry['displayNameEn']} | {entry.get('licenseName', 'SIL OFL 1.1')} | {notice_col} |"
        )
    lines.append("")
    NOTICES_FILE.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ReadSilo font packs and manifest.")
    parser.add_argument(
        "--target",
        default="pilot",
        help="Target selection: 'pilot', 'all', or comma-separated font IDs (e.g. 'noto_serif_hk,shippori_mincho')",
    )
    parser.add_argument(
        "--github-repo",
        default="",
        help="Override owner/repo for downloadUrl (defaults to sources.json githubRepo)",
    )
    args = parser.parse_args()

    sources_cfg = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    github_repo = args.github_repo.strip() or sources_cfg["githubRepo"]
    all_entries: list[dict[str, Any]] = sources_cfg["fonts"]

    target = args.target.strip()
    if target == "all":
        selected_entries = all_entries
    elif target == "pilot":
        selected_entries = [e for e in all_entries if e.get("pilot") is True]
    else:
        wanted = {x.strip() for x in target.split(",") if x.strip()}
        selected_entries = [e for e in all_entries if e["id"] in wanted]
        missing = wanted - {e["id"] for e in selected_entries}
        if missing:
            print(f"ERROR: Unknown font ID(s): {', '.join(sorted(missing))}", file=sys.stderr)
            return 1

    if not selected_entries:
        print("No matching font entries selected.", file=sys.stderr)
        return 1

    existing_manifest = {"schemaVersion": 1, "fonts": []}
    if MANIFEST_FILE.is_file():
        existing_manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))

    manifest_by_id: dict[str, dict[str, Any]] = {
        item["id"]: item for item in existing_manifest.get("fonts", [])
    }

    bundled_packs: list[dict[str, Any]] = []
    release_summary: list[dict[str, str]] = []

    for entry in selected_entries:
        result = process_font(entry, github_repo)
        if result["delivery"] == "BUNDLED":
            bundled_packs.append(result["pack"])
        else:
            item = result["manifest_item"]
            manifest_by_id[item["id"]] = item
            release_summary.append({
                "id": item["id"],
                "tag": result["releaseTag"],
                "zipPath": result["zipPath"],
            })

    # Keep manifest order aligned with sources.json
    ordered_ids = [e["id"] for e in all_entries]
    ordered_fonts = [manifest_by_id[fid] for fid in ordered_ids if fid in manifest_by_id]

    MANIFEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    updated_manifest = {
        "schemaVersion": 1,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fonts": ordered_fonts,
    }
    MANIFEST_FILE.write_text(
        json.dumps(updated_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if bundled_packs:
        bundled_dir = DIST_DIR / "bundled"
        bundled_dir.mkdir(parents=True, exist_ok=True)
        (bundled_dir / "bundled_catalog.json").write_text(
            json.dumps({"fonts": bundled_packs}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    if release_summary:
        (DIST_DIR / "built_releases.json").write_text(
            json.dumps(release_summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    regenerate_third_party_notices(sources_cfg)
    print(f"\nDone! Manifest updated at {MANIFEST_FILE} ({len(ordered_fonts)} remote packs).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())