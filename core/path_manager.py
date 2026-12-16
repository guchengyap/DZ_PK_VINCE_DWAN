"""路径与权限管理模块。

统一管理项目根目录与运行时数据目录，遵循两条核心规则：

1. **禁止硬编码绝对路径** —— 通过 ``Path(__file__).resolve().parent.parent``
   动态定位项目根目录（本文件位于 ``<ROOT>/core/path_manager.py``，
   因此 ``.parent`` 为 ``core/``，``.parent.parent`` 即项目根目录）。

2. **运行时数据统一入口** —— 所有运行产生的数据（日志、临时截图、牌桌统计、
   会话记录）一律写入 ``runtime_data/`` 下的对应子目录，与源代码、配置分离。

同时提供目录自动创建与可写性检查；针对项目被放置在受系统 UAC 保护的目录下、
普通权限写入被拒绝的情况，输出友好提示与可选方案。

使用方式::

    from core.path_manager import (
        ROOT_DIR, get_runtime_dir, get_logs_dir, ensure_runtime_dirs,
    )

    ensure_runtime_dirs()
    print("根目录:", ROOT_DIR)
    print("日志目录:", get_logs_dir())
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------------------
# 根目录定位（核心规则：禁止硬编码绝对路径）
# ---------------------------------------------------------------------------
ROOT_DIR: Path = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# 静态目录常量（随源码分发，只读为主）
# ---------------------------------------------------------------------------
CONFIG_DIR: Path = ROOT_DIR / "config"
TEMPLATES_DIR: Path = ROOT_DIR / "templates"
CARDS_DIR: Path = TEMPLATES_DIR / "cards"
DIGITS_DIR: Path = TEMPLATES_DIR / "digits"
CORE_DIR: Path = ROOT_DIR / "core"
UI_DIR: Path = ROOT_DIR / "ui"
TOOLS_DIR: Path = ROOT_DIR / "tools"

# 常用配置文件路径
SETTINGS_CONFIG: Path = CONFIG_DIR / "settings.json"
REGIONS_CONFIG: Path = CONFIG_DIR / "regions.json"           # 本地生成，不入库
REGIONS_EXAMPLE: Path = CONFIG_DIR / "regions.example.json"  # 模板示例，入库
PREFLOP_RANGES_CONFIG: Path = CONFIG_DIR / "preflop_ranges.json"

# ---------------------------------------------------------------------------
# 运行时数据目录
# ---------------------------------------------------------------------------
# 默认运行时数据根目录；可通过环境变量 DZ_PK_DATA_DIR 重定向到可写位置，
# 以解决项目位于 Program Files 等保护目录下无法写入的问题。
RUNTIME_DIR: Path = ROOT_DIR / "runtime_data"

# 运行时会自动创建并写入的运行时子目录
_RUNTIME_SUBDIR_NAMES: tuple[str, ...] = ("logs", "captures", "sessions")

# 可写性探测临时文件前缀
_WRITE_PROBE_PREFIX: str = ".write_test"

# Program Files 写入失败时的友好提示
_PERMISSION_HINT: str = (
    "检测到项目位于系统保护目录（如 Program Files）下，写入被拒绝。\n"
    "可选方案：\n"
    "  1) 以管理员身份运行本程序；\n"
    "  2) 右键项目文件夹 -> 属性 -> 安全，为当前用户授予「完全控制」权限；\n"
    "  3) 将项目迁移到非系统保护目录（用户可写的任意文件夹），\n"
    "     本程序会自动以新位置作为根目录，无需改动任何代码；\n"
    "  4) 设置环境变量 DZ_PK_DATA_DIR 指向一个可写目录，\n"
    "     将日志/截图/统计等运行时数据重定向过去。\n"
)


# ---------------------------------------------------------------------------
# 运行时目录访问器
# ---------------------------------------------------------------------------
def get_runtime_dir() -> Path:
    """返回运行时数据根目录（支持 DZ_PK_DATA_DIR 环境变量重定向）。"""
    override = os.environ.get("DZ_PK_DATA_DIR")
    return Path(override) if override else RUNTIME_DIR


def get_logs_dir() -> Path:
    """日志目录。"""
    return get_runtime_dir() / "logs"


def get_captures_dir() -> Path:
    """临时截图目录。"""
    return get_runtime_dir() / "captures"


def get_sessions_dir() -> Path:
    """会话 / 牌桌统计目录。"""
    return get_runtime_dir() / "sessions"


def runtime_subdirs() -> tuple[Path, ...]:
    """返回当前运行时数据根目录下的全部子目录路径。"""
    base = get_runtime_dir()
    return tuple(base / name for name in _RUNTIME_SUBDIR_NAMES)


# ---------------------------------------------------------------------------
# 目录创建与可写性检查
# ---------------------------------------------------------------------------
def ensure_dir(path: Path) -> Path:
    """创建目录（含父目录），已存在则跳过。返回规范化后的 Path。"""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def check_writable(target: Path) -> bool:
    """检查目录是否可写。

    采用「实际创建临时文件再删除」的方式探测。在 Windows 上 ``os.access``
    对受 UAC 保护的目录可能误报为可写，实际写入才会失败，故这里用真实写入
    结果作为判断依据。
    """
    target = Path(target)
    try:
        ensure_dir(target)
        probe = target / f"{_WRITE_PROBE_PREFIX}_{os.getpid()}.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _is_under_program_files(path: Path) -> bool:
    """判断路径是否位于 Windows 的 Program Files / Program Files (x86) 之下。"""
    lowered = [part.lower() for part in path.parts]
    return "program files" in lowered or "program files (x86)" in lowered


def ensure_runtime_dirs() -> dict[str, bool]:
    """自动创建所有运行时数据子目录并检查可写性。

    返回形如 ``{"logs": True, "captures": False, "sessions": True}`` 的结果，
    其中 ``True`` 表示该目录创建成功且可写。任一目录失败时打印友好提示，
    但不会抛出异常中断程序。
    """
    report: dict[str, bool] = {}
    failed = False
    for subdir in runtime_subdirs():
        try:
            ensure_dir(subdir)
            ok = check_writable(subdir)
        except OSError:
            ok = False
        report[subdir.name] = ok
        if not ok:
            failed = True

    if failed:
        if _is_under_program_files(get_runtime_dir()):
            print(_PERMISSION_HINT)
        else:
            print("运行时数据目录不可写，请检查目录权限。")
    return report


if __name__ == "__main__":
    # 自检：打印根目录并校验运行时目录，可直接 ``python core/path_manager.py`` 运行。
    print("项目根目录     :", ROOT_DIR)
    print("运行时数据目录 :", get_runtime_dir())
    report = ensure_runtime_dirs()
    for name, ok in report.items():
        print(f"  {name:10s} -> {'可写' if ok else '不可写'}")
