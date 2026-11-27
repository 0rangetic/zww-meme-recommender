"""Offline OCR indexer for Zhang Weiwei meme images."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

from matcher import (
    DEFAULT_ASSETS_DIR,
    DEFAULT_INDEX_PATH,
    QuoteItem,
    build_pinyin_fields,
    load_quotes,
    save_quotes,
)

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# Common watermark / podium / TV logo noise observed in meme screenshots
NOISE_PATTERNS = [
    re.compile(r"@.*"),
    re.compile(r"^贴$"),
    re.compile(r"^中国人口吧$"),
    re.compile(r"^东方卫视$"),
    re.compile(r"^DRAGON\s*TV$", re.IGNORECASE),
    re.compile(r"^CHINA(\s*NOW)?$", re.IGNORECASE),
    re.compile(r"^[OCMD]H?INA(NOW|HOW)?$", re.IGNORECASE),
    re.compile(r"^MONYNINO$", re.IGNORECASE),
    re.compile(r"^CH$", re.IGNORECASE),
    re.compile(r"^这就$"),
    re.compile(r"^观视频$"),
    re.compile(r"^同[济濟]?大[学學]$"),
    re.compile(r"出入口商[會会]"),
    re.compile(r"Importers|Exporters", re.IGNORECASE),
    re.compile(r"^主题演[讲講]$"),
    re.compile(r"^\d{1,2}[:.]\d{2}$"),
]


def _is_noise_text(text: str, x_min_ratio: float, y_center_ratio: float, box_h_ratio: float) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return True
    for pat in NOISE_PATTERNS:
        if pat.search(cleaned):
            return True
    # Tiny watermark in bottom-right corner
    if x_min_ratio > 0.65 and y_center_ratio > 0.72 and box_h_ratio < 0.16:
        return True
    # Right-side show banner ("我们质疑...", "\"普世价值\"面临的...") above bottom subtitle
    if x_min_ratio > 0.58 and y_center_ratio < 0.55:
        return True
    # Right-side show logo ("这就是中国", "国像丨这就", etc.)
    if x_min_ratio > 0.58 and (
        re.fullmatch(r"这就是(中国|中)?", cleaned)
        or "这就" in cleaned
        or re.fullmatch(r"[A-Za-z0-9\s]{2,}", cleaned)
    ):
        return True
    return False


def _extract_subtitle_from_strip(
    ocr: RapidOCR,
    strip_img: Image.Image,
) -> tuple[str, str]:
    """Run OCR on the cropped bottom strip and select the main subtitle line(s)."""
    arr = np.array(strip_img.convert("RGB"))
    strip_h, strip_w = arr.shape[:2]
    result, _ = ocr(arr)
    if not result:
        return "", ""

    raw_texts: list[str] = []
    candidates: list[dict] = []

    for entry in result:
        box, text, conf = entry
        text = str(text).strip()
        if not text:
            continue
        raw_texts.append(text)
        if float(conf) < 0.45:
            continue

        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        x_min, x_max = min(xs), max(xs)
        y_min, y_max = min(ys), max(ys)
        y_center = (y_min + y_max) / 2.0
        box_h = y_max - y_min

        x_min_ratio = x_min / max(strip_w, 1)
        y_center_ratio = y_center / max(strip_h, 1)
        box_h_ratio = box_h / max(strip_h, 1)

        if _is_noise_text(text, x_min_ratio, y_center_ratio, box_h_ratio):
            continue

        candidates.append(
            {
                "text": text,
                "x_min": x_min,
                "x_max": x_max,
                "y_center": y_center,
                "box_h": box_h,
                "x_min_ratio": x_min_ratio,
                "y_center_ratio": y_center_ratio,
            }
        )

    raw_joined = " | ".join(raw_texts)
    if not candidates:
        return "", raw_joined

    # Group candidates into horizontal lines based on y_center proximity
    candidates.sort(key=lambda c: c["y_center"])
    lines: list[list[dict]] = []
    for cand in candidates:
        placed = False
        for line in lines:
            avg_y = sum(c["y_center"] for c in line) / len(line)
            avg_h = sum(c["box_h"] for c in line) / len(line)
            if abs(cand["y_center"] - avg_y) <= max(avg_h, cand["box_h"]) * 0.7:
                line.append(cand)
                placed = True
                break
        if not placed:
            lines.append([cand])

    # Score each horizontal line: prefer bottom-left/center, larger font, Chinese chars
    def line_score(line: list[dict]) -> float:
        line.sort(key=lambda c: c["x_min"])
        joined = " ".join(c["text"] for c in line)
        min_x_ratio = min(c["x_min_ratio"] for c in line)
        avg_y_ratio = sum(c["y_center_ratio"] for c in line) / len(line)
        avg_h = sum(c["box_h"] for c in line) / len(line)
        zh_count = sum(1 for ch in joined if "\u4e00" <= ch <= "\u9fff")
        if zh_count == 0:
            return -100.0
        left_bonus = 30.0 if min_x_ratio < 0.45 else (10.0 if min_x_ratio < 0.6 else -25.0)
        y_bonus = 28.0 if 0.50 <= avg_y_ratio <= 0.90 else (15.0 if 0.20 <= avg_y_ratio < 0.50 else 5.0)
        return avg_h * 1.3 + left_bonus + y_bonus + min(len(joined), 20) * 1.4

    lines.sort(key=line_score, reverse=True)
    best_line = lines[0]
    best_line.sort(key=lambda c: c["x_min"])
    subtitle = " ".join(c["text"] for c in best_line).strip()
    return subtitle, raw_joined


def extract_quote_from_image(ocr: RapidOCR, img_path: Path) -> tuple[str, str, int, int]:
    """Extract subtitle quote and dimensions from a meme image."""
    with Image.open(img_path) as img:
        w, h = img.size
        # Primary pass: bottom 38% where meme captions reside
        crop_top = int(h * 0.62)
        strip = img.crop((0, crop_top, w, h))
        subtitle, raw = _extract_subtitle_from_strip(ocr, strip)

        # Fallback pass: bottom 60% if bottom 38% missed (e.g. thick podium or higher caption)
        if not subtitle:
            crop_top_fb = int(h * 0.40)
            strip_fb = img.crop((0, crop_top_fb, w, h))
            subtitle, raw_fb = _extract_subtitle_from_strip(ocr, strip_fb)
            if raw_fb:
                raw = raw_fb

    return subtitle, raw, w, h


def build_index(
    src_dir: Path = DEFAULT_ASSETS_DIR,
    index_path: Path = DEFAULT_INDEX_PATH,
    force: bool = False,
) -> list[QuoteItem]:
    if not src_dir.exists():
        raise FileNotFoundError(f"素材目录不存在: {src_dir}")

    existing_by_filename: dict[str, QuoteItem] = {}
    if not force and index_path.exists():
        for item in load_quotes(index_path):
            existing_by_filename[item.filename] = item

    image_files = sorted(
        p for p in src_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    )

    ocr = RapidOCR()
    items: list[QuoteItem] = []

    for idx, img_path in enumerate(image_files, start=1):
        prev = existing_by_filename.get(img_path.name)
        if prev and prev.edited:
            # Keep user-edited quotes intact, refresh path if needed
            prev.image_path = str(img_path)
            items.append(prev)
            continue

        subtitle, raw, w, h = extract_quote_from_image(ocr, img_path)
        text = subtitle or (prev.text if prev else "")
        pinyin, initials = build_pinyin_fields(text)
        item = QuoteItem(
            id=img_path.stem,
            text=text,
            pinyin=pinyin,
            initials=initials,
            image_path=str(img_path),
            filename=img_path.name,
            width=w,
            height=h,
            ocr_raw=raw,
            edited=False,
        )
        items.append(item)
        print(f"[{idx}/{len(image_files)}] {img_path.name[:20]}... -> {text or '(未识别)'}")

    save_quotes(items, index_path=index_path, source_dir=src_dir)
    empty_count = sum(1 for it in items if not it.text)
    print(f"\n建库完成: 共 {len(items)} 张图片，成功提取语录 {len(items) - empty_count} 张，未识别 {empty_count} 张。")
    print(f"索引已保存至: {index_path}")
    return items


def main() -> None:
    parser = argparse.ArgumentParser(description="张维为表情包底部语录 OCR 建库工具")
    parser.add_argument("--src", type=Path, default=DEFAULT_ASSETS_DIR, help="表情包素材文件夹")
    parser.add_argument("--out", type=Path, default=DEFAULT_INDEX_PATH, help="输出 quotes.json 路径")
    parser.add_argument("--force", action="store_true", help="忽略已有手动编辑并全量重新 OCR")
    args = parser.parse_args()
    build_index(src_dir=args.src, index_path=args.out, force=args.force)


if __name__ == "__main__":
    main()
