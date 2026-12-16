"""屏幕采集模块。

使用 ``mss`` 抓取屏幕，依据 ``config/regions.json`` 中保存的「相对比例坐标」
裁剪各区域，并把最新裁剪预览写入 ``runtime_data/captures/``（覆盖旧图，
避免文件堆积）。

运行自检（在项目根目录下）：
    python core/screen_capture.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# 允许直接运行本文件：将项目根目录加入 sys.path，使 `core.*` 导入可用
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import mss
import numpy as np

from core.path_manager import (
    REGIONS_CONFIG,
    REGIONS_EXAMPLE,
    ensure_dir,
    get_captures_dir,
)
from core.regions import REGION_KEYS


def load_regions(path: Path | None = None) -> dict:
    """加载区域配置。

    ``config/regions.json`` 缺失时回退到 ``regions.example.json`` 并打印提示；
    二者都不存在则抛 ``FileNotFoundError``。
    """
    target = Path(path) if path else REGIONS_CONFIG
    if not target.exists():
        if REGIONS_EXAMPLE.exists():
            print(f"[提示] 未找到 {target.name}，回退使用 {REGIONS_EXAMPLE.name}。")
            print("       可运行 tools/template_cropper.py 完成首次标定，生成正式配置。")
            target = REGIONS_EXAMPLE
        else:
            raise FileNotFoundError(
                f"未找到区域配置 {target}，请先运行标定工具 tools/template_cropper.py。"
            )
    data = json.loads(target.read_text(encoding="utf-8"))
    if "regions" not in data:
        raise ValueError(f"{target} 缺少 'regions' 字段，格式不正确。")
    return data


def region_to_abs(region: dict, width: int, height: int) -> tuple[int, int, int, int]:
    """把相对比例坐标 ``(x, y, w, h)``（取值 0~1）换算为绝对像素 ``(x, y, w, h)``。"""
    x = int(round(region["x"] * width))
    y = int(round(region["y"] * height))
    w = int(round(region["w"] * width))
    h = int(round(region["h"] * height))
    return x, y, w, h


def _imwrite(path: Path, img: np.ndarray) -> None:
    """``cv2.imwrite`` 的 Unicode 安全封装（imencode 写字节，兼容中文/空格路径）。"""
    ext = path.suffix if path.suffix else ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise RuntimeError(f"图像编码失败：{path}")
    path.write_bytes(buf.tobytes())


def grab_frame(monitor_index: int = 1) -> tuple[np.ndarray, dict]:
    """抓取整块显示器，返回 ``(BGR 图像 ndarray, monitor 信息)``。

    ``monitor_index`` 对应 mss 的显示器序号，1 为主显示器。
    """
    with mss.mss() as sct:
        if monitor_index < 1 or monitor_index >= len(sct.monitors):
            raise IndexError(
                f"显示器序号 {monitor_index} 越界，可用范围 1~{len(sct.monitors) - 1}。"
            )
        monitor = sct.monitors[monitor_index]
        shot = sct.grab(monitor)
        # mss 返回 BGRA，取前 3 通道得到 BGR 供 OpenCV 使用
        frame = np.asarray(shot)[:, :, :3].copy()
        return frame, dict(monitor)


def crop_regions(frame: np.ndarray, regions: dict) -> dict[str, np.ndarray]:
    """按相对坐标裁剪各区域，返回 ``{region_key: BGR ndarray}``。"""
    h, w = frame.shape[:2]
    crops: dict[str, np.ndarray] = {}
    for key in REGION_KEYS:
        region = regions.get(key)
        if not region:
            continue
        x, y, rw, rh = region_to_abs(region, w, h)
        # 边界保护，防止越界
        x = max(0, min(x, w - 1))
        y = max(0, min(y, h - 1))
        rw = max(1, min(rw, w - x))
        rh = max(1, min(rh, h - y))
        crops[key] = frame[y:y + rh, x:x + rw]
    return crops


def save_previews(crops: dict[str, np.ndarray], out_dir: Path | None = None) -> list[Path]:
    """把各区域裁剪结果写入 captures/（覆盖旧图），返回已写文件路径列表。"""
    out_dir = ensure_dir(Path(out_dir) if out_dir else get_captures_dir())
    written: list[Path] = []
    for key, img in crops.items():
        if img is None or img.size == 0:
            continue
        path = out_dir / f"{key}.png"
        _imwrite(path, img)
        written.append(path)
    return written


def capture_and_save(monitor_index: int = 1, regions: dict | None = None) -> list[Path]:
    """抓屏并按区域裁剪、保存预览，返回已保存的文件路径列表。"""
    regions = regions if regions is not None else load_regions()["regions"]
    frame, _ = grab_frame(monitor_index)
    crops = crop_regions(frame, regions)
    return save_previews(crops)


if __name__ == "__main__":
    data = load_regions()
    files = capture_and_save(regions=data["regions"])
    print("已保存预览：")
    for f in files:
        print("  ", f)
