"""Standalone visual comparison & batch deduplication tool for meme images."""

from __future__ import annotations

import hashlib
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import imagehash
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from rapidfuzz import fuzz
from send2trash import send2trash

from matcher import (
    DEFAULT_ASSETS_DIR,
    DEFAULT_INDEX_PATH,
    QuoteItem,
    load_quotes,
    normalize_text,
    save_quotes,
)

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


@dataclass
class ImageMeta:
    path: Path
    filename: str
    size_bytes: int
    width: int
    height: int
    md5: str
    phash: imagehash.ImageHash
    quote_text: str


@dataclass
class DupGroup:
    kind: str  # "md5" | "phash" | "text"
    reason: str
    items: list[ImageMeta]


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def best_item_index(items: list[ImageMeta]) -> int:
    """Return index of the highest-resolution / largest-size image to keep."""
    return max(
        range(len(items)),
        key=lambda i: (items[i].width * items[i].height, items[i].size_bytes, items[i].filename),
    )


def scan_duplicate_groups(
    assets_dir: Path = DEFAULT_ASSETS_DIR,
    index_path: Path = DEFAULT_INDEX_PATH,
    phash_threshold: int = 8,
) -> list[DupGroup]:
    quote_map = {it.filename: it.text for it in load_quotes(index_path)}
    metas: list[ImageMeta] = []

    for path in sorted(assets_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTS:
            continue
        with Image.open(path) as img:
            w, h = img.size
            ph = imagehash.phash(img)
        metas.append(
            ImageMeta(
                path=path,
                filename=path.name,
                size_bytes=path.stat().st_size,
                width=w,
                height=h,
                md5=_file_md5(path),
                phash=ph,
                quote_text=quote_map.get(path.name, ""),
            )
        )

    groups: list[DupGroup] = []
    assigned: set[str] = set()

    # 1. Exact MD5 duplicates
    by_md5: dict[str, list[ImageMeta]] = defaultdict(list)
    for m in metas:
        by_md5[m.md5].append(m)
    for md5_list in by_md5.values():
        if len(md5_list) > 1:
            groups.append(DupGroup(kind="md5", reason="完全相同 (MD5一致)", items=md5_list))
            for m in md5_list:
                assigned.add(m.filename)

    # 2. Perceptual hash (visually similar images)
    remaining = [m for m in metas if m.filename not in assigned]
    used_phash: set[str] = set()
    for i, base in enumerate(remaining):
        if base.filename in used_phash:
            continue
        cluster = [base]
        for other in remaining[i + 1 :]:
            if other.filename in used_phash:
                continue
            if (base.phash - other.phash) <= phash_threshold:
                cluster.append(other)
        if len(cluster) > 1:
            groups.append(DupGroup(kind="phash", reason="画面高度相似 (pHash)", items=cluster))
            for m in cluster:
                used_phash.add(m.filename)
                assigned.add(m.filename)

    # 3. Same or near-identical OCR quote text (different frames, same meme caption)
    remaining_text = [m for m in metas if m.filename not in assigned and normalize_text(m.quote_text)]
    used_text: set[str] = set()
    for i, base in enumerate(remaining_text):
        if base.filename in used_text:
            continue
        t1 = normalize_text(base.quote_text)
        if len(t1) < 2:
            continue
        cluster = [base]
        for other in remaining_text[i + 1 :]:
            if other.filename in used_text:
                continue
            t2 = normalize_text(other.quote_text)
            if t1 == t2 or fuzz.ratio(t1, t2) >= 92.0:
                cluster.append(other)
        if len(cluster) > 1:
            groups.append(DupGroup(kind="text", reason=f"同语录: {base.quote_text}", items=cluster))
            for m in cluster:
                used_text.add(m.filename)

    return groups


class DedupWindow(QMainWindow):
    """Side-by-side duplicate inspection with auto-select & Recycle Bin batch deletion."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("张维为表情包去重比对工具（批量清理 · 移入回收站）")
        self.resize(1120, 720)

        self.groups: list[DupGroup] = []
        self.checked_files: set[str] = set()
        self._meta_by_filename: dict[str, ImageMeta] = {}

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setSpacing(10)

        # Top status + batch action toolbar
        status_row = QHBoxLayout()
        self.status_label = QLabel("正在扫描素材...")
        status_row.addWidget(self.status_label, stretch=1)

        btn_rescan = QPushButton("重新扫描")
        btn_rescan.clicked.connect(self.reload_groups)
        status_row.addWidget(btn_rescan)
        main_layout.addLayout(status_row)

        action_row = QHBoxLayout()
        btn_auto_exact = QPushButton("自动选中相同/相似图副本（保留最佳）")
        btn_auto_exact.clicked.connect(lambda: self.auto_select(include_text_groups=False))
        action_row.addWidget(btn_auto_exact)

        btn_auto_all = QPushButton("自动选中全部组副本（含同语录）")
        btn_auto_all.clicked.connect(lambda: self.auto_select(include_text_groups=True))
        action_row.addWidget(btn_auto_all)

        btn_clear = QPushButton("清空选择")
        btn_clear.clicked.connect(self.clear_selection)
        action_row.addWidget(btn_clear)

        action_row.addStretch(1)

        self.btn_delete_batch = QPushButton("一键删除选中项 (0) → 回收站")
        self.btn_delete_batch.setStyleSheet(
            "QPushButton { background-color: #d9363e; color: white; font-weight: bold; "
            "padding: 6px 14px; border-radius: 5px; }"
            "QPushButton:disabled { background-color: #cccccc; color: #666666; }"
        )
        self.btn_delete_batch.clicked.connect(self.delete_selected_batch)
        action_row.addWidget(self.btn_delete_batch)
        main_layout.addLayout(action_row)

        # Split content: group list on left, comparison cards on right
        split = QHBoxLayout()
        self.group_list = QListWidget()
        self.group_list.setFixedWidth(320)
        self.group_list.currentRowChanged.connect(self._render_group)
        split.addWidget(self.group_list)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.cards_container = QWidget()
        self.cards_layout = QHBoxLayout(self.cards_container)
        self.cards_layout.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.cards_layout.setSpacing(14)
        self.scroll.setWidget(self.cards_container)
        split.addWidget(self.scroll, stretch=1)

        main_layout.addLayout(split, stretch=1)
        self.reload_groups()

    def reload_groups(self) -> None:
        self.groups = scan_duplicate_groups()
        self._meta_by_filename = {
            m.filename: m for grp in self.groups for m in grp.items
        }
        # Drop stale checked filenames that no longer exist
        self.checked_files.intersection_update(self._meta_by_filename.keys())
        self._refresh_group_list()
        self._update_delete_button()

        self.status_label.setText(
            f"共发现 {len(self.groups)} 组疑似重复图片（删除操作将直接移入 Windows 回收站）"
        )
        if self.groups:
            self.group_list.setCurrentRow(0)
            self._render_group(0)
        else:
            self._clear_cards()
            self.cards_layout.addWidget(QLabel("未发现重复或高度相似的图片。"))

    def _refresh_group_list(self) -> None:
        cur_row = self.group_list.currentRow()
        self.group_list.blockSignals(True)
        self.group_list.clear()
        for idx, grp in enumerate(self.groups, start=1):
            sel_cnt = sum(1 for m in grp.items if m.filename in self.checked_files)
            sel_tag = f" · 已选{sel_cnt}" if sel_cnt else ""
            self.group_list.addItem(
                QListWidgetItem(f"[{idx}] {grp.reason} ({len(grp.items)}张{sel_tag})")
            )
        if 0 <= cur_row < len(self.groups):
            self.group_list.setCurrentRow(cur_row)
        self.group_list.blockSignals(False)

    def _update_delete_button(self) -> None:
        count = len(self.checked_files)
        self.btn_delete_batch.setText(f"一键删除选中项 ({count}) → 回收站")
        self.btn_delete_batch.setEnabled(count > 0)

    def auto_select(self, include_text_groups: bool) -> None:
        """Automatically select all duplicate copies while keeping the best image per group."""
        self.checked_files.clear()
        for grp in self.groups:
            if not include_text_groups and grp.kind == "text":
                continue
            keep_idx = best_item_index(grp.items)
            for idx, meta in enumerate(grp.items):
                if idx != keep_idx:
                    self.checked_files.add(meta.filename)
        self._refresh_group_list()
        self._update_delete_button()
        cur = self.group_list.currentRow()
        if cur >= 0:
            self._render_group(cur)

    def clear_selection(self) -> None:
        self.checked_files.clear()
        self._refresh_group_list()
        self._update_delete_button()
        cur = self.group_list.currentRow()
        if cur >= 0:
            self._render_group(cur)

    def _clear_cards(self) -> None:
        while self.cards_layout.count():
            child = self.cards_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

    def _on_card_toggled(self, filename: str, checked: bool, card: QFrame) -> None:
        if checked:
            self.checked_files.add(filename)
        else:
            self.checked_files.discard(filename)
        self._apply_card_border(card, checked)
        self._refresh_group_list()
        self._update_delete_button()

    @staticmethod
    def _apply_card_border(card: QFrame, checked: bool) -> None:
        if checked:
            card.setStyleSheet("QFrame#DupCard { border: 2px solid #ff4d4f; border-radius: 6px; }")
        else:
            card.setStyleSheet("QFrame#DupCard { border: 1px solid #d0d0d0; border-radius: 6px; }")

    def _render_group(self, row: int) -> None:
        self._clear_cards()
        if row < 0 or row >= len(self.groups):
            return
        grp = self.groups[row]
        best_idx = best_item_index(grp.items)

        for idx, meta in enumerate(grp.items):
            is_checked = meta.filename in self.checked_files
            card = QFrame()
            card.setObjectName("DupCard")
            card.setFixedWidth(300)
            self._apply_card_border(card, is_checked)
            vbox = QVBoxLayout(card)

            top_card_row = QHBoxLayout()
            badge = "推荐保留（最佳）" if idx == best_idx else "副本"
            badge_lbl = QLabel(badge)
            badge_lbl.setStyleSheet(
                "color: #1677ff; font-weight: bold;" if idx == best_idx else "color: #888;"
            )
            top_card_row.addWidget(badge_lbl)
            top_card_row.addStretch(1)

            chk = QCheckBox("选中删除")
            chk.setChecked(is_checked)
            chk.toggled.connect(
                lambda state, fn=meta.filename, c=card: self._on_card_toggled(fn, state, c)
            )
            top_card_row.addWidget(chk)
            vbox.addLayout(top_card_row)

            img_lbl = QLabel()
            img_lbl.setFixedSize(276, 250)
            img_lbl.setAlignment(Qt.AlignCenter)
            if meta.path.exists():
                pix = QPixmap(str(meta.path)).scaled(
                    276, 250, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
                img_lbl.setPixmap(pix)
            vbox.addWidget(img_lbl)

            info = QLabel(
                f"语录: {meta.quote_text or '(未识别)'}\n"
                f"尺寸: {meta.width}x{meta.height}  |  大小: {meta.size_bytes / 1024:.1f} KB\n"
                f"文件: {meta.filename}"
            )
            info.setWordWrap(True)
            vbox.addWidget(info)

            self.cards_layout.addWidget(card)

    def delete_selected_batch(self) -> None:
        targets = sorted(self.checked_files)
        if not targets:
            return

        reply = QMessageBox.question(
            self,
            "确认批量删除",
            f"确定将选中的 {len(targets)} 张图片直接移入 Windows 回收站，\n"
            f"并同步从 quotes.json 移除吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        deleted_names: set[str] = set()
        errors: list[str] = []
        for fname in targets:
            meta = self._meta_by_filename.get(fname)
            if not meta or not meta.path.exists():
                deleted_names.add(fname)
                continue
            try:
                send2trash(str(meta.path))
                deleted_names.add(fname)
            except Exception as exc:
                errors.append(f"{fname}: {exc}")

        if deleted_names:
            items: list[QuoteItem] = [
                it for it in load_quotes(DEFAULT_INDEX_PATH) if it.filename not in deleted_names
            ]
            save_quotes(items, index_path=DEFAULT_INDEX_PATH, source_dir=DEFAULT_ASSETS_DIR)

        self.checked_files.difference_update(deleted_names)
        if errors:
            QMessageBox.warning(
                self,
                "部分删除失败",
                f"成功移入回收站 {len(deleted_names)} 张，失败 {len(errors)} 张：\n"
                + "\n".join(errors[:5]),
            )
        else:
            QMessageBox.information(
                self,
                "删除完成",
                f"已将 {len(deleted_names)} 张重复图片移入回收站，并同步更新 quotes.json！",
            )
        self.reload_groups()


def main() -> None:
    app = QApplication(sys.argv)
    win = DedupWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
