"""DZ_PK_VINCE_DWAN 入口：置顶浮窗 + 本地胜率分析 + 本地 Ollama 生命周期。

启动流程：
1. 创建 runtime_data 子目录并配置文件日志 ``runtime_data/logs/assistant.log``
2. 加载配置与牌面模板，创建 TableTracker / OllamaClient
3. 显示 PySide6 置顶浮窗，注册全局 F2 热键
4. 后台预热本地 Ollama 的 qwen3:8b（未启动则静默拉起 ollama serve）
5. 关闭浮窗时：保存会话统计 → 发送 keep_alive=0 卸载模型 → 终止由本程序拉起的服务

运行：``run_assistant.bat``，或 ``.venv\\Scripts\\python.exe main.py``
"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import logging.handlers
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logger = logging.getLogger("main")


def _load_settings() -> dict[str, Any]:
    from core.path_manager import SETTINGS_CONFIG

    try:
        return json.loads(SETTINGS_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[警告] 读取 {SETTINGS_CONFIG} 失败，使用默认配置：{exc}")
        return {}


def _setup_logging(settings: dict[str, Any]) -> None:
    from core.path_manager import ensure_dir, get_logs_dir

    logs_dir = ensure_dir(get_logs_dir())
    runtime = settings.get("runtime") or {}
    level_name = str(runtime.get("log_level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)
    max_bytes = int(runtime.get("log_max_bytes", 5_242_880))
    backup_count = int(runtime.get("log_backup_count", 3))

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    file_handler = logging.handlers.RotatingFileHandler(
        logs_dir / "assistant.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)

    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover
        pass
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)
    # Qt 的调试日志太吵，压到 WARNING
    logging.getLogger("PySide6").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DZ 本地胜率浮窗")
    parser.add_argument("--no-llm", action="store_true", help="禁用本地大模型，仅用本地规则建议")
    parser.add_argument(
        "--smoke-test",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="自动退出冒烟测试：启动后 N 秒自动关闭浮窗",
    )
    args = parser.parse_args(argv)

    settings = _load_settings()
    from core.path_manager import ensure_runtime_dirs, get_sessions_dir

    report = ensure_runtime_dirs()
    _setup_logging(settings)
    logger.info("=== DZ_PK_VINCE_DWAN 启动 ===")
    logger.info("运行时目录可写性：%s", report)

    from core.card_recognizer import load_card_templates
    from core.ollama_client import OllamaClient
    from core.table_tracker import TableTracker
    from ui.overlay_window import OverlayWindow

    llm_cfg = settings.get("llm") or {}
    table_cfg = settings.get("table") or {}
    llm_enabled = (not args.no_llm) and bool(llm_cfg.get("enabled", True))

    client: OllamaClient | None = None
    if llm_enabled:
        try:
            client = OllamaClient(
                model=str(llm_cfg.get("model", "qwen3:8b")),
                host=str(llm_cfg.get("host", "http://127.0.0.1:11434")),
                keep_alive=str(llm_cfg.get("keep_alive", "30m")),
                timeout=float(llm_cfg.get("timeout_sec", 120)),
                load_timeout=float(llm_cfg.get("load_timeout_sec", 300)),
                temperature=float(llm_cfg.get("temperature", 0.3)),
                num_predict=int(llm_cfg.get("num_predict", 180)),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ollama 客户端初始化失败，将使用本地规则建议：%s", exc)
            client = None

    tracker = TableTracker(
        big_blind=float(table_cfg.get("big_blind", 500)),
        session_dir=get_sessions_dir(),
    )
    try:
        card_templates = load_card_templates()
        logger.info("已加载牌面模板 %d 张", len(card_templates))
    except Exception:  # noqa: BLE001
        logger.exception("加载牌面模板失败")
        card_templates = {}

    shutdown_lock = threading.Lock()
    shutdown_done = False

    def shutdown() -> None:
        nonlocal shutdown_done
        with shutdown_lock:
            if shutdown_done:
                return
            shutdown_done = True
        logger.info("正在关闭：保存会话并卸载本地模型…")
        try:
            tracker.close_session()
        except Exception:  # noqa: BLE001
            logger.exception("保存会话统计失败")
        if client is not None:
            client.close()
        logger.info("=== 已安全退出 ===")

    atexit.register(shutdown)

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName("DZ_PK_VINCE_DWAN")
    app.setQuitOnLastWindowClosed(True)

    overlay = OverlayWindow(
        settings,
        client=client,
        tracker=tracker,
        card_templates=card_templates,
        on_close=shutdown,
        llm_enabled=llm_enabled and client is not None,
    )
    overlay.show()

    def warmup_worker() -> None:
        if not llm_enabled or client is None:
            overlay.llm_status.emit("模型未启用 · F2 使用本地规则")
            return
        overlay.llm_status.emit("本地模型预热中…")
        t0 = time.time()
        ok, msg = client.start_and_warmup()
        elapsed = time.time() - t0
        logger.info("模型预热结果 ok=%s（%.1fs）：%s", ok, elapsed, msg)
        if ok:
            overlay.llm_status.emit(f"✓ {client.model} 就绪 · F2 分析")
        else:
            overlay.llm_status.emit("模型未就绪 · F2 用本地规则建议")

    threading.Thread(target=warmup_worker, name="ollama-warmup", daemon=True).start()

    if args.smoke_test > 0:
        QTimer.singleShot(int(args.smoke_test * 1000), overlay.close)

    try:
        code = app.exec()
    finally:
        shutdown()
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
