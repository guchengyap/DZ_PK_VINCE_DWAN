"""极简置顶浮窗（PySide6）。

- 无边框、半透明深色底 + 冰川蓝高亮文字、始终置顶
- 支持鼠标左键拖拽移动
- 全局快捷键 F2 触发一次「抓屏 → 识别 → 胜率/赔率/SPR/补牌 → 本地 qwen3:8b 三段建议」
- 关闭浮窗时通过回调卸载本地模型、保存会话统计
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QDoubleSpinBox,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 全局热键（Win32 RegisterHotKey + 独立消息循环线程）
# ---------------------------------------------------------------------------
class GlobalHotkeyThread(QThread):
    """在后台线程注册全局热键（默认 F2），按下时发出 ``activated`` 信号。"""

    activated = Signal()
    failed = Signal(str)

    WM_HOTKEY = 0x0312
    WM_QUIT = 0x0012
    HOTKEY_ID = 1
    MOD_NOREPEAT = 0x4000
    VK_F2 = 0x71

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tid = 0
        self._running = True

    def run(self) -> None:  # noqa: D401
        if sys.platform != "win32":
            self.failed.emit("仅 Windows 支持全局热键 F2")
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int

        self._tid = int(kernel32.GetCurrentThreadId())
        ok = user32.RegisterHotKey(None, self.HOTKEY_ID, self.MOD_NOREPEAT, self.VK_F2)
        if not ok:
            self.failed.emit("F2 热键注册失败（可能被其它程序占用）")
            return
        logger.info("全局热键 F2 注册成功")
        msg = wintypes.MSG()
        try:
            while self._running:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == self.WM_HOTKEY and int(msg.wParam) == self.HOTKEY_ID:
                    self.activated.emit()
        finally:
            try:
                user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:  # pragma: no cover
                pass
            logger.info("全局热键 F2 已注销")

    def stop(self) -> None:
        self._running = False
        tid = self._tid
        if sys.platform == "win32" and tid:
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                user32.PostThreadMessageW(tid, self.WM_QUIT, 0, 0)
            except Exception:  # pragma: no cover
                pass
        self.wait(1500)


# ---------------------------------------------------------------------------
# 跨线程信号桥
# ---------------------------------------------------------------------------
class _WorkerSignals(QObject):
    progress = Signal(str)
    finished = Signal(dict)
    failed = Signal(str)


def _fmt_pct(v: Any) -> str:
    return f"{v:.1f}%" if isinstance(v, (int, float)) else "--"


def _fmt_ratio(v: Any) -> str:
    return f"{v:.2f}" if isinstance(v, (int, float)) else "--"


class OverlayWindow(QWidget):
    """置顶胜率浮窗。"""

    llm_status = Signal(str)

    def __init__(
        self,
        settings: dict[str, Any],
        client: Any = None,
        tracker: Any = None,
        card_templates: dict[str, Any] | None = None,
        *,
        on_close: Callable[[], None] | None = None,
        llm_enabled: bool = True,
    ) -> None:
        super().__init__()
        self.settings = settings or {}
        self.client = client
        self.tracker = tracker
        self.card_templates = card_templates or {}
        self.on_close = on_close
        self.llm_enabled = bool(llm_enabled)
        self.model_name = str((self.settings.get("llm") or {}).get("model", "qwen3:8b"))
        self.simulations = int((self.settings.get("odds") or {}).get("monte_carlo_simulations", 5000))
        self.monitor = int((self.settings.get("capture") or {}).get("monitor", 1))

        self._busy = False
        self._closing = False
        self._dragging = False
        self._drag_offset = None
        self.hotkey: GlobalHotkeyThread | None = None
        self._signals = _WorkerSignals(self)
        self._signals.progress.connect(self._on_progress)
        self._signals.finished.connect(self._on_finished)
        self._signals.failed.connect(self._on_failed)
        self.llm_status.connect(self._on_llm_status)

        self._build_ui()
        self._start_hotkey()

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        overlay_cfg = self.settings.get("overlay") or {}
        engine_cfg = self.settings.get("engine") or {}
        width = int(overlay_cfg.get("width", 440))

        self.setWindowTitle("DZ 本地胜率助手")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(width)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QFrame(self)
        panel.setObjectName("panel")
        outer.addWidget(panel)

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(7)

        # 标题栏
        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel("♠ 本地胜率助手")
        title.setObjectName("title")
        header.addWidget(title)
        header.addStretch(1)
        self.status_label = QLabel("正在初始化…")
        self.status_label.setObjectName("status")
        header.addWidget(self.status_label)
        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("closeBtn")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("关闭浮窗并卸载本地模型")
        self.close_btn.clicked.connect(self.close)
        header.addWidget(self.close_btn)
        lay.addLayout(header)

        # 牌面
        self.cards_label = QLabel("手牌  —    ｜    公共牌  —")
        self.cards_label.setObjectName("cards")
        lay.addWidget(self.cards_label)

        # 核心指标
        self.metrics_label = QLabel("胜率 --.-%   底池赔率 --.-%   SPR --.--   补牌 --")
        self.metrics_label.setObjectName("metrics")
        lay.addWidget(self.metrics_label)

        self.meta_label = QLabel("桌风：观察中（样本不足） · 对手 1 · 已记录 0 手")
        self.meta_label.setObjectName("meta")
        lay.addWidget(self.meta_label)

        # 对手 / 筹码输入行（仅工具参数，用于胜率模拟与 SPR）
        controls = QHBoxLayout()
        controls.setSpacing(6)
        lbl_opp = QLabel("对手")
        lbl_opp.setObjectName("fieldLabel")
        controls.addWidget(lbl_opp)
        self.opp_spin = QSpinBox()
        self.opp_spin.setRange(1, 8)
        self.opp_spin.setValue(max(1, min(8, int(engine_cfg.get("default_opponents", 1)))))
        self.opp_spin.setFixedWidth(54)
        self.opp_spin.setToolTip("对手数量（不含自己），用于蒙特卡洛胜率模拟")
        controls.addWidget(self.opp_spin)

        lbl_stack = QLabel("我方筹码")
        lbl_stack.setObjectName("fieldLabel")
        controls.addSpacing(6)
        controls.addWidget(lbl_stack)
        self.stack_spin = QDoubleSpinBox()
        self.stack_spin.setRange(0, 999_999_999)
        self.stack_spin.setDecimals(0)
        self.stack_spin.setSingleStep(500)
        self.stack_spin.setGroupSeparatorShown(True)
        self.stack_spin.setValue(float(engine_cfg.get("hero_stack", 20000)))
        self.stack_spin.setFixedWidth(112)
        self.stack_spin.setToolTip("剩余筹码，用于计算 SPR；填 0 则不计算")
        controls.addWidget(self.stack_spin)
        controls.addStretch(1)
        lay.addLayout(controls)

        # 建议文本
        self.advice_label = QLabel(
            "按 F2 抓屏分析：自动识别手牌、公共牌、底池与跟注金额，\n"
            "计算胜率 / 底池赔率 / SPR / 补牌，并调用本地 qwen3:8b 输出三段建议。"
        )
        self.advice_label.setObjectName("advice")
        self.advice_label.setWordWrap(True)
        self.advice_label.setMinimumHeight(94)
        self.advice_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.advice_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.advice_label)

        hint = QLabel("F2 分析 · 按住拖动浮窗 · ✕ 关闭并卸载模型")
        hint.setObjectName("hint")
        lay.addWidget(hint)

        self.setStyleSheet(
            """
            #panel {
                background-color: rgba(8, 14, 24, 232);
                border: 1px solid rgba(127, 227, 255, 110);
                border-radius: 12px;
            }
            QLabel {
                color: #bcd9e8;
                background: transparent;
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                font-size: 12px;
            }
            QLabel#title {
                color: #7fe3ff;
                font-size: 14px;
                font-weight: 600;
                letter-spacing: 0.5px;
            }
            QLabel#status {
                color: #9fd8ea;
                font-size: 11px;
            }
            QLabel#cards {
                color: #e6f7ff;
                font-size: 12px;
            }
            QLabel#metrics {
                color: #7fe3ff;
                font-size: 13px;
                font-weight: 600;
            }
            QLabel#meta {
                color: #a9dfee;
                font-size: 12px;
            }
            QLabel#fieldLabel {
                color: #8cc7dc;
                font-size: 11px;
            }
            QLabel#advice {
                color: #e8f8ff;
                font-size: 12px;
                padding: 6px;
                background-color: rgba(18, 32, 48, 170);
                border: 1px solid rgba(127, 227, 255, 45);
                border-radius: 8px;
            }
            QLabel#hint {
                color: #5f8fa5;
                font-size: 10px;
            }
            QPushButton#closeBtn {
                color: #7fc4dc;
                background: transparent;
                border: none;
                font-size: 13px;
                font-weight: 600;
                padding: 0px;
            }
            QPushButton#closeBtn:hover {
                color: #ffffff;
                background-color: rgba(255, 110, 130, 160);
                border-radius: 12px;
            }
            QSpinBox, QDoubleSpinBox {
                color: #dff6ff;
                background-color: rgba(20, 36, 54, 220);
                border: 1px solid rgba(127, 227, 255, 70);
                border-radius: 6px;
                padding: 2px 4px;
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                font-size: 12px;
                selection-background-color: #2c6b85;
            }
            QSpinBox::up-button, QDoubleSpinBox::up-button,
            QSpinBox::down-button, QDoubleSpinBox::down-button {
                width: 14px;
                background-color: rgba(127, 227, 255, 28);
                border: none;
            }
            """
        )
        self.adjustSize()
        self._place_default()

    def _place_default(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(geo.right() - self.width() - 28, geo.top() + 90)

    # ------------------------------------------------------------------
    # 全局热键
    # ------------------------------------------------------------------
    def _start_hotkey(self) -> None:
        self.hotkey = GlobalHotkeyThread(self)
        self.hotkey.activated.connect(self.trigger_analysis)
        self.hotkey.failed.connect(self._on_hotkey_failed)
        self.hotkey.start()

    def _on_hotkey_failed(self, msg: str) -> None:
        logger.warning("全局热键不可用：%s", msg)
        self._set_status("F2 全局热键不可用（详见日志）")
        # 兜底：浮窗获得焦点时仍可用 F2
        shortcut = QShortcut(QKeySequence("F2"), self)
        shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        shortcut.activated.connect(self.trigger_analysis)

    # ------------------------------------------------------------------
    # 拖拽 & 关闭
    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._drag_offset = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closing:
            self._closing = True
            logger.info("浮窗关闭，开始收尾…")
            if self.hotkey is not None:
                self.hotkey.stop()
            if self.tracker is not None:
                try:
                    self.tracker.close_session()
                except Exception:  # noqa: BLE001
                    logger.exception("保存会话统计失败")
            if self.on_close is not None:
                try:
                    self.on_close()
                except Exception:  # noqa: BLE001
                    logger.exception("关闭回调执行失败")
        event.accept()
        # 显式退出事件循环，避免 Tool 窗口关闭后进程仍在后台等待
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # ------------------------------------------------------------------
    # 状态更新
    # ------------------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _on_llm_status(self, text: str) -> None:
        if not self._busy:
            self._set_status(text)

    def _on_progress(self, text: str) -> None:
        if self._busy:
            self._set_status(text)

    def _on_hotkey_state(self, msg: str) -> None:  # pragma: no cover - 备用
        self._set_status(msg)

    # ------------------------------------------------------------------
    # 触发分析
    # ------------------------------------------------------------------
    def trigger_analysis(self) -> None:
        if self._closing:
            return
        if self._busy:
            self._set_status("正在分析中，请稍候…")
            return
        self._busy = True
        opponents = int(self.opp_spin.value())
        stack = float(self.stack_spin.value()) or None
        self._set_status("抓屏分析中…")
        self.advice_label.setText("正在抓屏识别牌面并计算胜率…")
        t = threading.Thread(
            target=self._worker, args=(opponents, stack), name="analysis-worker", daemon=True
        )
        t.start()

    def _worker(self, opponents: int, stack: float | None) -> None:
        try:
            from core import card_recognizer, screen_capture
            from core.equity_engine import analyze_spot
            from core.ollama_client import (
                SYSTEM_PROMPT,
                build_user_prompt,
                ensure_advice_format,
                fallback_advice,
            )

            self._signals.progress.emit("正在抓屏与识别牌面…")
            regions = screen_capture.load_regions()["regions"]
            frame, _ = screen_capture.grab_frame(self.monitor)
            crops = screen_capture.crop_regions(frame, regions)
            screen_capture.save_previews(crops)

            if "hole_cards" not in crops or "community_cards" not in crops:
                raise RuntimeError("区域配置缺少手牌区或公共牌区，请先完成标定")
            hole = [
                c for c, _s in card_recognizer.match_cards_in_region(
                    crops["hole_cards"], self.card_templates, threshold=0.85
                )
            ]
            board = [
                c for c, _s in card_recognizer.match_cards_in_region(
                    crops["community_cards"], self.card_templates, threshold=0.85
                )
            ]
            if len(hole) != 2:
                raise RuntimeError(
                    f"未识别到两张手牌（结果：{hole or '空'}），请确认游戏窗口最大化且位置与标定一致"
                )

            pot = None
            call = None
            if "pot" in crops:
                pot = card_recognizer.recognize_number(crops["pot"])
            if "call" in crops:
                call = card_recognizer.recognize_number(crops["call"], button=True)
            # 数字识别合理性过滤：底池不可能小于半个大盲（避免把标签/杂点误认成 5 之类）
            bb = float((self.settings.get("table") or {}).get("big_blind", 500) or 500)
            if pot is not None and pot < max(1.0, bb * 0.5):
                logger.warning("底池识别值 %.2f 明显偏小，按未识别处理", pot)
                pot = None

            result = analyze_spot(
                hole,
                board,
                pot=pot,
                call=call,
                hero_stack=stack,
                num_opponents=opponents,
                simulations=self.simulations,
            )
            tracker_summary: dict[str, Any] = {}
            if self.tracker is not None:
                tracker_summary = self.tracker.observe(
                    hole,
                    board,
                    pot=pot,
                    call=call,
                    hero_stack=stack,
                    players_in_hand=opponents + 1,
                )
            result["tracker"] = tracker_summary
            result["table_style"] = tracker_summary.get("table_style", "—")

            self._signals.progress.emit("本地模型生成建议…")
            advice = None
            llm_used = False
            if self.client is not None and self.llm_enabled:
                advice = self.client.advice(SYSTEM_PROMPT, build_user_prompt(result))
                llm_used = bool(advice) and ensure_advice_format(advice)
            if not llm_used:
                advice = fallback_advice(result)
            result["advice"] = advice
            result["llm_used"] = llm_used
            self._signals.finished.emit(result)
        except Exception as exc:  # noqa: BLE001
            logger.exception("分析流程失败")
            self._signals.failed.emit(str(exc))

    def _on_finished(self, result: dict[str, Any]) -> None:
        from core.equity_engine import pretty_cards

        self._busy = False
        hero = pretty_cards(result.get("hero_cards"))
        board = pretty_cards(result.get("board_cards"))
        self.cards_label.setText(f"手牌  {hero}    ｜    公共牌  {board}")

        eq = _fmt_pct(result.get("equity_pct"))
        odds = _fmt_pct(result.get("pot_odds_pct"))
        spr = _fmt_ratio(result.get("spr"))
        outs = result.get("outs", 0)
        self.metrics_label.setText(
            f"胜率 {eq}   底池赔率 {odds}   SPR {spr}   补牌 {outs}"
        )

        tracker = result.get("tracker") or {}
        style = result.get("table_style") or tracker.get("table_style") or "—"
        meta = (
            f"桌风：{style} · 对手 {result.get('num_opponents', 1)} · "
            f"已记录 {tracker.get('hands_recorded', 0)} 手"
        )
        avg_players = tracker.get("avg_players_in_pot")
        if isinstance(avg_players, (int, float)):
            meta += f" · 均 {avg_players:.1f} 人入池"
        self.meta_label.setText(meta)

        self.advice_label.setText(result.get("advice") or "（无建议）")
        if result.get("llm_used"):
            self._set_status(f"✓ 已分析 · {self.model_name}")
        else:
            self._set_status("已分析 · 本地规则建议（模型未用）")
        self.adjustSize()

    def _on_failed(self, msg: str) -> None:
        self._busy = False
        self._set_status("分析失败")
        self.advice_label.setText(
            f"分析失败：{msg}\n请确认游戏窗口最大化且位置未变；详细错误见 runtime_data/logs/assistant.log"
        )
        self.adjustSize()
