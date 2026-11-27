"""Fetch Zhang Weiwei memes from public repositories, validate via OCR & dedup, and add to library."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import imagehash
from PIL import Image
from rapidfuzz import fuzz
from rapidocr_onnxruntime import RapidOCR

from build_index import extract_quote_from_image
from matcher import (
    DEFAULT_ASSETS_DIR,
    DEFAULT_INDEX_PATH,
    QuoteItem,
    build_pinyin_fields,
    load_quotes,
    normalize_text,
    save_quotes,
)

GITHUB_CONTENTS_API = (
    "https://api.github.com/repos/ArtichoKaleyard/VVQuest/contents/data/images"
)
SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*]+')


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_remote_list(api_url: str = GITHUB_CONTENTS_API) -> list[dict]:
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "zww-meme-fetcher/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, list):
        return []
    return [
        entry
        for entry in data
        if entry.get("type") == "file"
        and Path(entry.get("name", "")).suffix.lower() in SUPPORTED_EXTS
        and entry.get("download_url")
    ]


def _download_file(url: str, dest: Path) -> Path | None:
    try:
        # Ensure non-ASCII path segments in download_url are properly percent-encoded
        parsed = urllib.parse.urlsplit(url)
        encoded_path = urllib.parse.quote(urllib.parse.unquote(parsed.path), safe="/")
        safe_url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, encoded_path, parsed.query, parsed.fragment)
        )
        req = urllib.request.Request(safe_url, headers={"User-Agent": "zww-meme-fetcher/1.0"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            dest.write_bytes(resp.read())
        return dest
    except Exception:
        return None


def _is_valid_ocr_quote(text: str) -> bool:
    cleaned = text.strip()
    zh_chars = sum(1 for ch in cleaned if "\u4e00" <= ch <= "\u9fff")
    return zh_chars >= 2 and len(cleaned) <= 45


def _unique_dest_path(assets_dir: Path, desired_name: str) -> Path:
    stem = INVALID_WIN_CHARS.sub("_", Path(desired_name).stem).strip() or "meme"
    suffix = Path(desired_name).suffix.lower() or ".png"
    candidate = assets_dir / f"{stem}{suffix}"
    idx = 2
    while candidate.exists():
        candidate = assets_dir / f"{stem}_{idx}{suffix}"
        idx += 1
    return candidate


def fetch_and_validate(
    assets_dir: Path = DEFAULT_ASSETS_DIR,
    index_path: Path = DEFAULT_INDEX_PATH,
    limit: int = 80,
    keep_same_text: bool = False,
) -> tuple[int, dict[str, int]]:
    assets_dir.mkdir(parents=True, exist_ok=True)
    existing_items = load_quotes(index_path)

    existing_md5: set[str] = set()
    existing_phashes: list[imagehash.ImageHash] = []
    existing_texts: list[str] = []

    for p in assets_dir.iterdir():
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_EXTS:
            continue
        try:
            existing_md5.add(_file_md5(p))
            with Image.open(p) as img:
                existing_phashes.append(imagehash.phash(img))
        except Exception:
            continue

    for it in existing_items:
        nt = normalize_text(it.text)
        if nt:
            existing_texts.append(nt)

    print("正在拉取公开张维为表情包列表...")
    remote_entries = _fetch_remote_list()
    print(f"远端共发现 {len(remote_entries)} 张候选图片。")

    # Pre-filter candidates whose filename quote already exists in library (saves download time)
    filtered_entries: list[dict] = []
    skipped_pre = 0
    for entry in remote_entries:
        stem_norm = normalize_text(Path(entry["name"]).stem)
        if not keep_same_text and stem_norm and any(
            stem_norm == t or fuzz.ratio(stem_norm, t) >= 92.0 for t in existing_texts
        ):
            skipped_pre += 1
            continue
        filtered_entries.append(entry)

    if limit > 0:
        filtered_entries = filtered_entries[:limit]

    print(
        f"预去重跳过 {skipped_pre} 张已知同语录图片，本次将下载并 OCR 校验 {len(filtered_entries)} 张..."
    )
    if not filtered_entries:
        return 0, {"added": 0, "ocr_failed": 0, "dup": skipped_pre, "dl_failed": 0}

    ocr = RapidOCR()
    stats = {"added": 0, "ocr_failed": 0, "dup": skipped_pre, "dl_failed": 0}

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        downloaded: list[tuple[dict, Path]] = []

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {
                pool.submit(
                    _download_file,
                    entry["download_url"],
                    tmp_root / f"{idx}_{Path(entry['name']).suffix.lower() or '.png'}",
                ): entry
                for idx, entry in enumerate(filtered_entries)
            }
            for fut in as_completed(futures):
                entry = futures[fut]
                path = fut.result()
                if path and path.exists():
                    downloaded.append((entry, path))
                else:
                    stats["dl_failed"] += 1

        for idx, (entry, tmp_path) in enumerate(downloaded, start=1):
            try:
                md5 = _file_md5(tmp_path)
                if md5 in existing_md5:
                    stats["dup"] += 1
                    continue

                with Image.open(tmp_path) as img:
                    w, h = img.size
                    if w < 200 or h < 150:
                        stats["ocr_failed"] += 1
                        continue
                    ph = imagehash.phash(img)

                if any((ph - ex_ph) <= 8 for ex_ph in existing_phashes):
                    stats["dup"] += 1
                    continue

                subtitle, raw, w, h = extract_quote_from_image(ocr, tmp_path)
                if not _is_valid_ocr_quote(subtitle):
                    stats["ocr_failed"] += 1
                    print(f"[{idx}/{len(downloaded)}] OCR未通过跳过: {entry['name']} -> {subtitle!r}")
                    continue

                norm_sub = normalize_text(subtitle)
                if not keep_same_text and any(
                    norm_sub == t or fuzz.ratio(norm_sub, t) >= 92.0 for t in existing_texts
                ):
                    stats["dup"] += 1
                    continue

                dest_path = _unique_dest_path(assets_dir, f"{subtitle}{tmp_path.suffix}")
                shutil.move(str(tmp_path), str(dest_path))

                pinyin, initials = build_pinyin_fields(subtitle)
                new_item = QuoteItem(
                    id=dest_path.stem,
                    text=subtitle,
                    pinyin=pinyin,
                    initials=initials,
                    image_path=str(dest_path),
                    filename=dest_path.name,
                    width=w,
                    height=h,
                    ocr_raw=raw,
                    edited=False,
                )
                existing_items.append(new_item)
                existing_md5.add(md5)
                existing_phashes.append(ph)
                existing_texts.append(norm_sub)
                stats["added"] += 1
                print(f"[{idx}/{len(downloaded)}] +入库: {subtitle} ({dest_path.name})")
            except Exception as exc:
                stats["ocr_failed"] += 1
                print(f"[{idx}/{len(downloaded)}] 处理异常跳过: {entry['name']} ({exc})")

    save_quotes(existing_items, index_path=index_path, source_dir=assets_dir)
    print(
        f"\n自动扩充完成: 新增入库 {stats['added']} 张 | 去重跳过 {stats['dup']} 张 | "
        f"OCR未通过/过小 {stats['ocr_failed']} 张 | 下载失败 {stats['dl_failed']} 张。"
    )
    print(f"当前素材库总计: {len(existing_items)} 条语录。")
    return stats["added"], stats


def main() -> None:
    parser = argparse.ArgumentParser(description="从公开开源图库抓取张维为表情包并 OCR 校验入库")
    parser.add_argument("--limit", type=int, default=60, help="本次最多校验下载多少张（0 表示全部）")
    parser.add_argument("--keep-same-text", action="store_true", help="允许保留同语录不同画面的图片")
    args = parser.parse_args()
    fetch_and_validate(limit=args.limit, keep_same_text=args.keep_same_text)


if __name__ == "__main__":
    main()
