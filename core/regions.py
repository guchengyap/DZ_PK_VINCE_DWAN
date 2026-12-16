"""区域定义：统一管理屏幕区域键名与中文标签。

``tools/template_cropper``（标定）与 ``core/screen_capture``（采集）共用此定义，
避免键名在不同模块间漂移。
"""

from __future__ import annotations

# 顺序即标定工具下拉列表与采集/保存顺序
REGION_DEFS: tuple[tuple[str, str], ...] = (
    ("hole_cards", "手牌区"),
    ("community_cards", "公共牌区"),
    ("pot", "底池区"),
    ("call", "跟注区"),
    ("player_count", "在局人数区"),
)

REGION_KEYS: tuple[str, ...] = tuple(key for key, _ in REGION_DEFS)
REGION_LABELS: dict[str, str] = dict(REGION_DEFS)
