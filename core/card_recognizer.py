"""扑克牌与数字识别模块。

- 扑克牌：使用 OpenCV 模板匹配，将截取的牌角标与 ``templates/cards/`` 下的
  模板逐张比对，输出最相似的牌面代码（如 ``As``、``Kh``、``Td``）。
- 底池 / 跟注数字：用纯 OpenCV 的数字模板匹配识别数字串（零额外依赖、全离线）。

运行自检（在项目根目录下）：
    python core/card_recognizer.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# 允许直接运行本文件：将项目根目录加入 sys.path
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from core.path_manager import CARDS_DIR, DIGITS_DIR, TEMPLATES_DIR

# 按钮数字（白色描边）与底池数字（青白色）字体不同，分开两套模板
BTN_DIGITS_DIR: Path = TEMPLATES_DIR / "digits_btn"


# ---------------------------------------------------------------------------
# 扑克牌模板匹配
# ---------------------------------------------------------------------------
def load_card_templates(cards_dir: Path | None = None) -> dict[str, np.ndarray]:
    """加载 ``templates/cards/`` 下所有牌面模板。

    返回 ``{牌面代码: 灰度模板 ndarray}``；牌面代码取自文件名（不含扩展名），
    如 ``As.png`` -> ``"As"``。
    """
    cards_dir = Path(cards_dir) if cards_dir else CARDS_DIR
    templates: dict[str, np.ndarray] = {}
    dirs = [cards_dir]
    # 手牌区牌面透视/尺寸与公共牌不同，单独一套模板（cards_hole）。
    # 仅当未显式指定目录（即使用默认库）时并入，避免影响外部自定义目录。
    if cards_dir == CARDS_DIR:
        hole_dir = TEMPLATES_DIR / "cards_hole"
        if hole_dir.exists():
            dirs.append(hole_dir)
    for d in dirs:
        if not d.exists():
            continue
        for p in sorted(d.glob("*.png")):
            img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            key = p.stem
            if key in templates:  # 同牌面并存两套尺度：加后缀区分，返回时去后缀
                key = f"{key}@{d.name}"
            templates[key] = img
    return templates


def _base_code(name: str) -> str:
    """去掉并存尺度后缀（如 ``Js@cards_hole`` -> ``Js``）。"""
    return name.split("@", 1)[0]


def _to_gray(img: np.ndarray) -> np.ndarray:
    """BGR 彩色图转灰度；已是灰度则原样返回。"""
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def match_card(region: np.ndarray, templates: dict[str, np.ndarray],
               threshold: float = 0.85) -> tuple[str | None, float]:
    """在单个牌角标区域中匹配牌面，返回 ``(最佳牌面代码, 匹配分值)``。

    分值低于 ``threshold`` 时返回 ``(None, 分值)``。适用于已单独截取的单张牌角标。
    """
    if region is None or region.size == 0 or not templates:
        return None, 0.0
    gray = _to_gray(region)
    best_name: str | None = None
    best_score = -1.0
    for name, tpl in templates.items():
        if tpl.shape[0] > gray.shape[0] or tpl.shape[1] > gray.shape[1]:
            continue
        res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        if max_val > best_score:
            best_score, best_name = float(max_val), name
    if best_name is None or best_score < threshold:
        return None, best_score
    return _base_code(best_name), best_score


def _match_templates(region: np.ndarray, templates: dict[str, np.ndarray],
                     threshold: float = 0.85, nms_iou: float = 0.3) -> list[tuple[str, float, int, int, int, int]]:
    """模板匹配 + 非极大值抑制，返回按 x 从左到右排序的检测结果。

    每项为 ``(标签, 分值, x, y, w, h)``，标签即模板名。
    """
    if region is None or region.size == 0 or not templates:
        return []
    gray = _to_gray(region)
    detections: list[tuple[float, str, int, int, int, int]] = []
    for name, tpl in templates.items():
        th, tw = tpl.shape[:2]
        if th > gray.shape[0] or tw > gray.shape[1]:
            continue
        res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        for y, x in zip(ys, xs):
            detections.append((float(res[y, x]), name, int(x), int(y), tw, th))

    detections.sort(key=lambda d: d[0], reverse=True)
    kept: list[tuple[float, str, int, int, int, int]] = []
    for det in detections:
        score, name, x, y, w, h = det
        overlapped = False
        for k in kept:
            _, _, kx, ky, kw, kh = k
            inter_w = max(0, min(x + w, kx + kw) - max(x, kx))
            inter_h = max(0, min(y + h, ky + kh) - max(y, ky))
            inter = inter_w * inter_h
            union = w * h + kw * kh - inter
            if union > 0 and inter / union > nms_iou:
                overlapped = True
                break
        if not overlapped:
            kept.append(det)

    kept.sort(key=lambda d: d[2])  # 按 x 从左到右
    return [(name, score, x, y, w, h) for score, name, x, y, w, h in kept]


def match_cards_in_region(region: np.ndarray, templates: dict[str, np.ndarray],
                          threshold: float = 0.85, nms_iou: float = 0.3) -> list[tuple[str, float]]:
    """在区域内检测多张牌（模板匹配 + 非极大值抑制）。

    适用于公共牌区等包含多张牌的整块区域。返回按从左到右排序的
    ``[(牌面代码, 匹配分值)]`` 列表。
    """
    return [(_base_code(name), score) for name, score, *_ in
            _match_templates(region, templates, threshold, nms_iou)]


# ---------------------------------------------------------------------------
# 底池 / 跟注数字识别（纯 OpenCV 模板匹配，零额外依赖、全离线）
# ---------------------------------------------------------------------------
def load_digit_templates(digits_dir: Path | None = None) -> dict[str, np.ndarray]:
    """加载 ``templates/digits/`` 下的数字模板（0~9，可选 ``.`` 与 ``,``）。

    返回 ``{"0": 灰度模板, ...}``；标签取自文件名（不含扩展名）。
    """
    digits_dir = Path(digits_dir) if digits_dir else DIGITS_DIR
    templates: dict[str, np.ndarray] = {}
    if not digits_dir.exists():
        return templates
    for p in sorted(digits_dir.glob("*.png")):
        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if img is not None:
            templates[p.stem] = img
    return templates


def recognize_number(region: np.ndarray, digits_dir: Path | None = None,
                     threshold: float = 0.8, button: bool = False) -> float | None:
    """识别区域内的数字串，返回 ``float`` 或 ``None``。

    采用纯 OpenCV 的数字模板匹配：把区域与 ``templates/digits/`` 下的 0~9
    模板逐一匹配（含非极大值抑制），按从左到右拼出数字串后解析为数值。
    无需任何 OCR 库、系统级 Tesseract 或联网，全离线可用。
    """
    if region is None or region.size == 0:
        return None
    if digits_dir is None and button:
        digits_dir = BTN_DIGITS_DIR  # 按钮白字字体模板
    digits = load_digit_templates(digits_dir)
    if not digits:
        return None
    dets = _match_templates(region, digits, threshold=threshold, nms_iou=0.2)
    if not dets:
        return None

    # 水平聚类去重：数字间距很近时，同一字符位置可能残留多个匹配，
    # 按 x 中心聚合（容差为模板宽度的一半），每个位置只保留分值最高者。
    tpl_w = max(t.shape[1] for t in digits.values())
    tol = max(4.0, tpl_w * 0.5)
    clusters: list[list[tuple[str, float, int, int, int, int]]] = []
    for det in dets:  # dets 已按 x 从左到右排序
        cx = det[2] + det[4] / 2
        placed = False
        for cl in clusters:
            ccx = cl[0][2] + cl[0][4] / 2
            if abs(cx - ccx) <= tol:
                cl.append(det)
                placed = True
                break
        if not placed:
            clusters.append([det])
    # 每簇取最高分；过滤掉相对最窄的可疑匹配（逗号/细噪点）
    best = []
    for cl in clusters:
        top = max(cl, key=lambda d: d[1])
        if top[4] >= tpl_w * 0.5:  # 宽度过窄的丢弃
            best.append(top)
    best.sort(key=lambda d: d[2])

    text = "".join(name for name, *_ in best)
    # 允许逗号作为千分位：先去逗号再取数值
    cleaned = text.replace(",", "")
    m = re.search(r"\d+(?:\.\d+)?", cleaned)
    if not m:
        return None
    return float(m.group())


if __name__ == "__main__":
    card_templates = load_card_templates()
    digit_templates = load_digit_templates()
    print(f"已加载牌面模板 {len(card_templates)} 张：",
          sorted(card_templates.keys()) or "（无，请先用 tools/template_cropper.py 采集）")
    print(f"已加载数字模板 {len(digit_templates)} 个：",
          sorted(digit_templates.keys()) or "（无，请先用 tools/template_cropper.py 采集数字模板）")

    # 尝试识别 captures 下的区域图（若已通过 screen_capture.py 生成）
    from core.path_manager import get_captures_dir

    caps = get_captures_dir()
    if caps.exists():
        for key in ("hole_cards", "community_cards", "pot", "call", "player_count"):
            p = caps / f"{key}.png"
            if not p.exists():
                continue
            img = cv2.imread(str(p))
            if img is None:
                continue
            if key in ("hole_cards", "community_cards") and card_templates:
                cards = match_cards_in_region(img, card_templates)
                print(f"{key}: 检测到牌面 {cards if cards else '（无/阈值未达）'}")
            elif key in ("pot", "call"):
                # 跟注按钮数字为白色描边字体，与底池青白字体不同，用独立模板
                num = recognize_number(img, button=(key == "call"))
                print(f"{key}: 识别数值 {num if num is not None else '（无数字模板或未识别）'}")
