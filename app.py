"""Floating Zhang Weiwei meme & quote recommender for Windows (Alt+Z)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import io
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import win32clipboard
import win32con
from PIL import Image
from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from matcher import BASE_DIR, DEFAULT_INDEX_PATH, QuoteItem, QuoteMatcher

LOG_PATH = BASE_DIR / "app.log"
logging.basicConfig(
    filename=str(LOG_PATH),
    filemode="w",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    encoding="utf-8",
)


def _excepthook(exc_type, exc_value, exc_tb) -> None:
    logging.exception("Uncaught exception", exc_info=(exc_type, exc_value, exc_tb))


sys.excepthook = _excepthook

HOTKEY_ID = 0x5A57  # "ZW"
MOD_ALT = 0x0001
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
VK_Z = 0x5A

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_MENU = 0x12
VK_V = 0x56


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


def _key_event(vk: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    scan = user32.MapVirtualKeyW(vk, 0)
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
    )


def force_foreground(hwnd: int) -> bool:
    """Bring a window to foreground and verify GetForegroundWindow() == hwnd."""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, win32con.SW_RESTORE)
    fg_hwnd = user32.GetForegroundWindow()
    if fg_hwnd == hwnd:
        return True

    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    if user32.GetForegroundWindow() == hwnd:
        return True

    # Fallback: attach briefly to current foreground thread to transfer focus
    cur_tid = kernel32.GetCurrentThreadId()
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    attached_fg = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
    finally:
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    if user32.GetForegroundWindow() == hwnd:
        return True

    # Final fallback for Windows focus lock
    user32.SwitchToThisWindow(hwnd, True)
    user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd


def send_ctrl_v() -> tuple[int, int]:
    """Simulate Ctrl+V paste, releasing Shift/Alt only if currently pressed."""
    events: list[INPUT] = []
    if user32.GetAsyncKeyState(VK_SHIFT) & 0x8000:
        events.append(_key_event(VK_SHIFT, key_up=True))
    if user32.GetAsyncKeyState(VK_MENU) & 0x8000:
        events.append(_key_event(VK_MENU, key_up=True))
    events.extend(
        [
            _key_event(VK_CONTROL, key_up=False),
            _key_event(VK_V, key_up=False),
            _key_event(VK_V, key_up=True),
            _key_event(VK_CONTROL, key_up=True),
        ]
    )
    arr = (INPUT * len(events))(*events)
    sent = int(user32.SendInput(len(events), arr, ctypes.sizeof(INPUT)))
    err = ctypes.get_last_error() if sent == 0 else 0
    return sent, err


def _with_clipboard(write_fn) -> bool:
    for _ in range(6):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                write_fn()
                return True
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.025)
    return False


def copy_image_to_clipboard(image_path: Path) -> bool:
    """Copy an image to the Windows clipboard as both CF_DIB and PNG."""
    if not image_path.exists():
        return False
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        bmp_buf = io.BytesIO()
        rgb.save(bmp_buf, "BMP")
        dib_data = bmp_buf.getvalue()[14:]  # Strip 14-byte BITMAPFILEHEADER

        png_buf = io.BytesIO()
        rgb.save(png_buf, "PNG")
        png_data = png_buf.getvalue()

    png_fmt = win32clipboard.RegisterClipboardFormat("PNG")

    def _write() -> None:
        win32clipboard.SetClipboardData(win32con.CF_DIB, dib_data)
        win32clipboard.SetClipboardData(png_fmt, png_data)

    return _with_clipboard(_write)


def copy_text_to_clipboard(text: str) -> bool:
    """Copy Unicode text to the Windows clipboard."""
    return _with_clipboard(lambda: win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT))


def build_tray_icon() -> QIcon:
    """Render a crisp app icon in memory."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor("#2F54EB"))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)
    painter.setPen(QColor("#FFFFFF"))
    painter.setFont(QFont("Microsoft YaHei UI", 22, QFont.Bold))
    painter.drawText(pixmap.rect(), Qt.AlignCenter, "维")
    painter.end()
    return QIcon(pixmap)


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    """Listen for Windows WM_HOTKEY messages."""

    def __init__(self, target_hwnd: int, callback) -> None:
        super().__init__()
        self.target_hwnd = target_hwnd
        self.callback = callback

    def nativeEventFilter(self, eventType, message):
        if eventType == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                user32.AllowSetForegroundWindow(os.getpid())
                QTimer.singleShot(0, self.callback)
                return True, 0
        return False, 0


class SearchLineEdit(QLineEdit):
    """Search box that sends image on Space (outside IME composition)."""

    send_image_requested = Signal()
    send_text_requested = Signal()
    move_selection = Signal(int)
    cancel_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._composing = False

    def reset_composition(self) -> None:
        self._composing = False

    def inputMethodEvent(self, event) -> None:
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        mods = event.modifiers()

        if key == Qt.Key_Space:
            if self._composing:
                super().keyPressEvent(event)
                return
            if mods & Qt.ShiftModifier:
                self.send_text_requested.emit()
            else:
                self.send_image_requested.emit()
            return

        if key in (Qt.Key_Return, Qt.Key_Enter):
            if self._composing:
                super().keyPressEvent(event)
                return
            if mods & Qt.ShiftModifier:
                self.send_text_requested.emit()
            else:
                self.send_image_requested.emit()
            return

        if key == Qt.Key_Up:
            self.move_selection.emit(-1)
            return
        if key == Qt.Key_Down:
            self.move_selection.emit(1)
            return
        if key == Qt.Key_Escape:
            self.cancel_requested.emit()
            return

        super().keyPressEvent(event)


class MemePopup(QWidget):
    """Frameless floating candidate bar for Zhang Weiwei memes."""

    def __init__(self, matcher: QuoteMatcher) -> None:
        super().__init__(None)
        self.matcher = matcher
        self.tray: QSystemTrayIcon | None = None
        self._target_hwnd: int = 0
        self._shown_at: float = 0.0
        self._current_results: list[tuple[QuoteItem, float]] = []

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setFixedSize(620, 344)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("Card")
        root_layout.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 14, 14, 12)
        card_layout.setSpacing(10)

        # Search input
        self.search_input = SearchLineEdit()
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("输入关键词 / 拼音 / 首字母搜索张维为语录…")
        self.search_input.textChanged.connect(self._on_query_changed)
        self.search_input.send_image_requested.connect(self._send_selected_image)
        self.search_input.send_text_requested.connect(self._send_selected_text)
        self.search_input.move_selection.connect(self._move_selection)
        self.search_input.cancel_requested.connect(self._dismiss)
        self.setFocusProxy(self.search_input)
        card_layout.addWidget(self.search_input)

        # Main split area: candidates left, preview right
        body_layout = QHBoxLayout()
        body_layout.setSpacing(12)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("CandidateList")
        self.list_widget.setFocusPolicy(Qt.NoFocus)
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        self.list_widget.itemClicked.connect(lambda _: self._send_selected_image())
        body_layout.addWidget(self.list_widget, stretch=3)

        preview_box = QFrame()
        preview_box.setObjectName("PreviewBox")
        preview_layout = QVBoxLayout(preview_box)
        preview_layout.setContentsMargins(8, 8, 8, 8)
        preview_layout.setSpacing(6)

        self.preview_image = QLabel("暂无预览")
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.setMinimumSize(210, 185)
        self.preview_image.setObjectName("PreviewImage")
        preview_layout.addWidget(self.preview_image, stretch=1)

        self.preview_caption = QLabel("")
        self.preview_caption.setWordWrap(True)
        self.preview_caption.setAlignment(Qt.AlignCenter)
        self.preview_caption.setObjectName("PreviewCaption")
        preview_layout.addWidget(self.preview_caption)

        body_layout.addWidget(preview_box, stretch=2)
        card_layout.addLayout(body_layout, stretch=1)

        # Footer hints
        self.footer = QLabel(
            "空格: 发送表情包  |  Shift+空格: 仅发文字  |  ↑↓: 切换  |  Esc: 关闭"
        )
        self.footer.setObjectName("FooterHint")
        card_layout.addWidget(self.footer)

        self.setStyleSheet(
            """
            #Card {
                background-color: #1A1C23;
                border: 1px solid #3A3F50;
                border-radius: 8px;
            }
            #SearchInput {
                background-color: #14161C;
                color: #F3F5FA;
                border: 1px solid #424960;
                border-radius: 8px;
                padding: 8px 12px;
                font-family: "Microsoft YaHei UI";
                font-size: 14px;
            }
            #SearchInput:focus {
                border: 1px solid #5B7CFA;
            }
            #CandidateList {
                background-color: transparent;
                border: none;
                outline: none;
                color: #E6E9F2;
                font-family: "Microsoft YaHei UI";
                font-size: 13px;
            }
            #CandidateList::item {
                padding: 8px 10px;
                border-radius: 6px;
                margin-bottom: 2px;
            }
            #CandidateList::item:selected {
                background-color: #2F54EB;
                color: #FFFFFF;
            }
            #CandidateList::item:hover:!selected {
                background-color: rgba(255, 255, 255, 0.06);
            }
            #PreviewBox {
                background-color: #14161C;
                border: 1px solid #2D3240;
                border-radius: 8px;
            }
            #PreviewImage {
                color: #7D859B;
                font-size: 12px;
            }
            #PreviewCaption {
                color: #C7CEE0;
                font-family: "Microsoft YaHei UI";
                font-size: 12px;
            }
            #FooterHint {
                color: #8A92A8;
                font-family: "Microsoft YaHei UI";
                font-size: 11px;
            }
            """
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        try:
            dwmapi = ctypes.WinDLL("dwmapi")
            pref = wintypes.DWORD(2)  # DWMWCP_ROUND on Windows 11
            dwmapi.DwmSetWindowAttribute(
                int(self.winId()), 33, ctypes.byref(pref), ctypes.sizeof(pref)
            )
        except Exception:
            pass

    def _dismiss(self) -> None:
        self.search_input.reset_composition()
        self.search_input.clearFocus()
        self.hide()

    def changeEvent(self, event: QEvent) -> None:
        if (
            event.type() == QEvent.ActivationChange
            and not self.isActiveWindow()
            and (time.monotonic() - self._shown_at) > 0.25
        ):
            self._dismiss()
        super().changeEvent(event)

    def toggle_popup(self) -> None:
        if self.isVisible():
            logging.info("toggle_popup -> hiding")
            self._dismiss()
            return
        fg = user32.GetForegroundWindow()
        if fg and fg != int(self.winId()):
            self._target_hwnd = fg

        self.search_input.blockSignals(True)
        self.search_input.reset_composition()
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self._refresh_results("")

        cursor_pos = QCursor.pos()
        screen = QApplication.screenAt(cursor_pos) or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = max(geo.left() + 8, min(cursor_pos.x() - 40, geo.right() - self.width() - 8))
        y = max(geo.top() + 8, min(cursor_pos.y() + 18, geo.bottom() - self.height() - 8))
        self.move(QPoint(x, y))

        self._shown_at = time.monotonic()
        self.show()
        self.raise_()
        fg_ok = force_foreground(int(self.winId()))
        self.activateWindow()
        self.search_input.setFocus(Qt.ActiveWindowFocusReason)
        logging.info(
            "toggle_popup -> shown target=%s fg_ok=%s active=%s input_focus=%s",
            self._target_hwnd,
            fg_ok,
            self.isActiveWindow(),
            self.search_input.hasFocus(),
        )
        QTimer.singleShot(30, self._ensure_input_focus)

    def _ensure_input_focus(self) -> None:
        if self.isVisible():
            if user32.GetForegroundWindow() != int(self.winId()):
                force_foreground(int(self.winId()))
            self.activateWindow()
            self.search_input.setFocus(Qt.ActiveWindowFocusReason)
            logging.info(
                "_ensure_input_focus active=%s input_focus=%s",
                self.isActiveWindow(),
                self.search_input.hasFocus(),
            )

    def _on_query_changed(self, text: str) -> None:
        self._refresh_results(text)

    def _refresh_results(self, query: str) -> None:
        self._current_results = self.matcher.search(query, limit=8)
        self.list_widget.clear()

        for idx, (item, _score) in enumerate(self._current_results, start=1):
            label = item.text or f"(未识别文本) {item.filename}"
            row_text = f"{idx}.  {label}"
            list_item = QListWidgetItem(row_text)
            list_item.setSizeHint(QSize(0, 34))
            self.list_widget.addItem(list_item)

        if self._current_results:
            self.list_widget.setCurrentRow(0)
        else:
            self.preview_image.setPixmap(QPixmap())
            self.preview_image.setText("没有匹配的语录")
            self.preview_caption.setText("")

        self.list_widget.viewport().update()
        self.update()

    def _on_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._current_results):
            return
        item, _ = self._current_results[row]
        img_path = Path(item.image_path)
        if img_path.exists():
            pix = QPixmap(str(img_path))
            scaled = pix.scaled(
                self.preview_image.size(),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            self.preview_image.setPixmap(scaled)
        else:
            self.preview_image.setPixmap(QPixmap())
            self.preview_image.setText("图片不存在")
        self.preview_caption.setText(f"{item.text}\n({item.initials})")

    def _move_selection(self, delta: int) -> None:
        count = self.list_widget.count()
        if count == 0:
            return
        cur = self.list_widget.currentRow()
        nxt = (cur + delta) % count
        self.list_widget.setCurrentRow(nxt)

    def _selected_item(self) -> QuoteItem | None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._current_results):
            return self._current_results[row][0]
        return None

    def _send_selected_image(self) -> None:
        item = self._selected_item()
        if not item:
            return
        if copy_image_to_clipboard(Path(item.image_path)):
            logging.info("Copied image to clipboard: %s", item.filename)
            self._paste_to_target()
        else:
            logging.warning("Failed to copy image to clipboard: %s", item.image_path)

    def _send_selected_text(self) -> None:
        item = self._selected_item()
        if not item or not item.text:
            return
        if copy_text_to_clipboard(item.text):
            logging.info("Copied text to clipboard: %s", item.text)
            self._paste_to_target()
        else:
            logging.warning("Failed to copy text to clipboard: %s", item.text)

    def _paste_to_target(self) -> None:
        target = self._target_hwnd
        self._dismiss()
        if target and user32.IsWindow(target):
            force_foreground(target)
            QTimer.singleShot(90, lambda: self._finish_paste(target))

    def _finish_paste(self, target: int) -> None:
        if user32.IsWindow(target):
            force_foreground(target)
        sent, err = send_ctrl_v()
        logging.info("send_ctrl_v target=%s sent=%s err=%s", target, sent, err)
        if sent == 0 and self.tray is not None:
            hint = (
                "目标窗口权限较高（如管理员模式），请手动按 Ctrl+V 粘贴"
                if err == 5
                else f"自动粘贴失败 (错误码 {err})，内容已复制到剪贴板，请 Ctrl+V"
            )
            self.tray.showMessage("已复制到剪贴板", hint, QSystemTrayIcon.Information, 2500)


def main() -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    matcher = QuoteMatcher()
    count = matcher.reload(DEFAULT_INDEX_PATH)
    logging.info("Started app.py with %d quotes", count)

    popup = MemePopup(matcher)
    popup.createWinId()
    hwnd = int(popup.winId())

    hotkey_ok = bool(user32.RegisterHotKey(hwnd, HOTKEY_ID, MOD_ALT | MOD_NOREPEAT, VK_Z))
    logging.info("RegisterHotKey Alt+Z ok=%s err=%s", hotkey_ok, ctypes.get_last_error() if not hotkey_ok else 0)

    hotkey_filter = GlobalHotkeyFilter(hwnd, popup.toggle_popup)
    app.installNativeEventFilter(hotkey_filter)

    tray = QSystemTrayIcon(build_tray_icon(), app)
    popup.tray = tray
    tray.setToolTip(f"张维为语录推荐器 (Alt+Z) - 已加载 {count} 条")

    menu = QMenu()
    act_open = QAction("呼出推荐框 (Alt+Z)", menu)
    act_open.triggered.connect(popup.toggle_popup)
    menu.addAction(act_open)

    def reload_index() -> None:
        new_count = matcher.reload(DEFAULT_INDEX_PATH)
        tray.setToolTip(f"张维为语录推荐器 (Alt+Z) - 已加载 {new_count} 条")
        tray.showMessage("语录库已重载", f"当前共 {new_count} 条表情包语录", QSystemTrayIcon.Information, 2000)

    act_reload = QAction("重新加载语录库", menu)
    act_reload.triggered.connect(reload_index)
    menu.addAction(act_reload)

    def open_dedup() -> None:
        dedup_script = Path(__file__).resolve().parent / "dedup_tool.py"
        subprocess.Popen([sys.executable, str(dedup_script)])

    act_dedup = QAction("打开去重比对工具", menu)
    act_dedup.triggered.connect(open_dedup)
    menu.addAction(act_dedup)

    menu.addSeparator()
    act_quit = QAction("退出", menu)
    act_quit.triggered.connect(app.quit)
    menu.addAction(act_quit)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: popup.toggle_popup() if reason == QSystemTrayIcon.Trigger else None
    )
    tray.show()
    if hotkey_ok:
        tray.showMessage(
            "张维为语录推荐器已启动",
            f"已加载 {count} 条语录，按 Alt+Z 随时呼出，空格发图！",
            QSystemTrayIcon.Information,
            2500,
        )
    else:
        tray.showMessage(
            "热键 Alt+Z 注册失败",
            "可能已有另一个推荐器在运行或热键被占用，请退出旧实例或通过托盘图标呼出",
            QSystemTrayIcon.Warning,
            3500,
        )

    try:
        sys.exit(app.exec())
    finally:
        user32.UnregisterHotKey(hwnd, HOTKEY_ID)


if __name__ == "__main__":
    main()
