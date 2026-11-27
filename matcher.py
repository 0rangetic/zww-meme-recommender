"""Shared quote schema I/O, pinyin generation, and fuzzy matching engine."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from pypinyin import Style, lazy_pinyin
from rapidfuzz import fuzz

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_ASSETS_DIR = BASE_DIR / "素材" / "张vv名言"
DEFAULT_INDEX_PATH = BASE_DIR / "quotes.json"

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")
_ASCII_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def build_pinyin_fields(text: str) -> tuple[str, str]:
    """Return compact lowercase (full_pinyin, initials) for a Chinese quote."""
    if not text:
        return "", ""
    full_parts = lazy_pinyin(text, style=Style.NORMAL, errors="default")
    init_parts = lazy_pinyin(text, style=Style.FIRST_LETTER, errors="default")
    full_py = _ASCII_ALNUM_RE.sub("", "".join(full_parts).lower())
    init_py = _ASCII_ALNUM_RE.sub("", "".join(init_parts).lower())
    return full_py, init_py


def normalize_text(text: str) -> str:
    """Normalize text for case-insensitive matching without punctuation noise."""
    return _NON_ALNUM_RE.sub("", text.lower())


@dataclass
class QuoteItem:
    id: str
    text: str
    pinyin: str
    initials: str
    image_path: str
    filename: str
    width: int = 0
    height: int = 0
    ocr_raw: str = ""
    edited: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> "QuoteItem":
        text = str(data.get("text", "")).strip()
        pinyin = str(data.get("pinyin", "")).strip()
        initials = str(data.get("initials", "")).strip()
        if text and (not pinyin or not initials):
            pinyin, initials = build_pinyin_fields(text)
        filename = str(data.get("filename", ""))
        image_path = str(data.get("image_path", ""))
        if image_path and not Path(image_path).is_absolute():
            rel_candidate = BASE_DIR / image_path
            if rel_candidate.exists():
                image_path = str(rel_candidate)
        if filename and (not image_path or not Path(image_path).exists()):
            candidate = DEFAULT_ASSETS_DIR / filename
            if candidate.exists():
                image_path = str(candidate)
        return cls(
            id=str(data.get("id", filename)),
            text=text,
            pinyin=pinyin,
            initials=initials,
            image_path=image_path,
            filename=filename,
            width=int(data.get("width", 0)),
            height=int(data.get("height", 0)),
            ocr_raw=str(data.get("ocr_raw", "")),
            edited=bool(data.get("edited", False)),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "pinyin": self.pinyin,
            "initials": self.initials,
            "image_path": self.image_path,
            "filename": self.filename,
            "width": self.width,
            "height": self.height,
            "ocr_raw": self.ocr_raw,
            "edited": self.edited,
        }


def load_quotes(index_path: Path = DEFAULT_INDEX_PATH) -> list[QuoteItem]:
    """Load quote items from quotes.json."""
    if not index_path.exists():
        return []
    raw = json.loads(index_path.read_text(encoding="utf-8"))
    items = raw.get("items", []) if isinstance(raw, dict) else raw
    return [QuoteItem.from_dict(entry) for entry in items]


def save_quotes(
    items: Iterable[QuoteItem],
    index_path: Path = DEFAULT_INDEX_PATH,
    source_dir: Path = DEFAULT_ASSETS_DIR,
) -> None:
    """Persist quote items cleanly to quotes.json."""
    serialized = [item.to_dict() for item in items]
    payload = {
        "source_dir": str(source_dir),
        "count": len(serialized),
        "items": serialized,
    }
    index_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


class QuoteMatcher:
    """Fast local keyword + pinyin + fuzzy ranker for meme quotes."""

    def __init__(self, items: list[QuoteItem] | None = None) -> None:
        self.items: list[QuoteItem] = items or []
        self._norm_texts = [normalize_text(it.text) for it in self.items]

    def reload(self, index_path: Path = DEFAULT_INDEX_PATH) -> int:
        self.items = load_quotes(index_path)
        self._norm_texts = [normalize_text(it.text) for it in self.items]
        return len(self.items)

    def search(self, query: str, limit: int = 8) -> list[tuple[QuoteItem, float]]:
        """Return ranked (QuoteItem, score) pairs matching query."""
        q_raw = query.strip()
        if not q_raw:
            return [(item, 100.0) for item in self.items[:limit]]

        q_norm = normalize_text(q_raw)
        q_ascii = _ASCII_ALNUM_RE.sub("", q_raw.lower())
        is_ascii_query = bool(q_ascii) and q_ascii == q_norm

        scored: list[tuple[float, int, QuoteItem]] = []
        for idx, item in enumerate(self.items):
            norm_text = self._norm_texts[idx]
            score = self._score_item(q_raw.lower(), q_norm, q_ascii, is_ascii_query, item, norm_text)
            if score >= 35.0:
                # Prefer higher score, then shorter/crisper quotes
                scored.append((score, -len(item.text), item))

        scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return [(item, round(score, 1)) for score, _, item in scored[:limit]]

    @staticmethod
    def _score_item(
        q_lower: str,
        q_norm: str,
        q_ascii: str,
        is_ascii_query: bool,
        item: QuoteItem,
        norm_text: str,
    ) -> float:
        text_lower = item.text.lower()
        if not text_lower and not item.filename:
            return 0.0

        best = 0.0

        # 1. Direct Chinese / text substring match
        if q_norm and q_norm in norm_text:
            pos = norm_text.find(q_norm)
            coverage = len(q_norm) / max(len(norm_text), 1)
            prefix_bonus = 8.0 if pos == 0 else 0.0
            best = max(best, 100.0 + coverage * 15.0 + prefix_bonus)
        elif q_lower in text_lower:
            best = max(best, 98.0)

        # 2. Pinyin initials & full pinyin match
        if is_ascii_query and q_ascii:
            if item.initials:
                if item.initials.startswith(q_ascii):
                    best = max(best, 96.0 + (len(q_ascii) / len(item.initials)) * 10.0)
                elif q_ascii in item.initials:
                    best = max(best, 88.0 + (len(q_ascii) / len(item.initials)) * 8.0)
            if item.pinyin:
                if item.pinyin.startswith(q_ascii):
                    best = max(best, 93.0 + (len(q_ascii) / len(item.pinyin)) * 10.0)
                elif q_ascii in item.pinyin:
                    best = max(best, 84.0 + (len(q_ascii) / len(item.pinyin)) * 8.0)

        # 3. Fuzzy matching (partial + token/order-tolerant)
        if q_norm and norm_text:
            # Ordered character subsequence boost (e.g. "看乐" matches "我看了都乐了")
            if _is_subsequence(q_norm, norm_text):
                best = max(best, 82.0 + (len(q_norm) / len(norm_text)) * 10.0)
            fuzzy_text = max(
                fuzz.partial_ratio(q_norm, norm_text),
                fuzz.WRatio(q_norm, norm_text) * 0.92,
            )
            best = max(best, fuzzy_text * 0.88)

        if is_ascii_query and q_ascii:
            if item.initials:
                best = max(best, fuzz.partial_ratio(q_ascii, item.initials) * 0.85)
            if item.pinyin:
                best = max(best, fuzz.partial_ratio(q_ascii, item.pinyin) * 0.82)

        return best


def _is_subsequence(needle: str, haystack: str) -> bool:
    if len(needle) < 2 or len(needle) > len(haystack):
        return False
    it = iter(haystack)
    return all(ch in it for ch in needle)
