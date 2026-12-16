"""纯 Python 的 eval7 兼容牌力评估器（离线回退实现）。

官方 ``eval7`` 目前只发布到 CPython 3.12 的预编译轮子，且源码安装需要
Microsoft Visual C++ 编译环境。若本机无法安装官方 ``eval7``，
``core.equity_engine`` 会自动回退到本模块，接口与语义保持兼容：

- ``Card("As")``：解析牌面代码（点数 ``2-9/T/J/Q/K/A`` + 花色 ``s/h/d/c``）
- ``evaluate(cards)``：返回可比较的整数牌力值，**越大越强**
  （5~7 张牌均可，取最佳 5 张组合）。

内部采用「点数计数 + 花色位掩码 + 顺子查表」的直接评估法，无第三方依赖，
速度足以支撑本地 5000 次蒙特卡洛模拟。
"""

from __future__ import annotations

from typing import Iterable

RANKS = "23456789TJQKA"
SUITS = "shdc"
RANK_INDEX = {ch: i for i, ch in enumerate(RANKS)}
SUIT_INDEX = {ch: i for i, ch in enumerate(SUITS)}

# 牌型分类编号（数值越大越强），编码进牌力分值的高位
CATEGORY_NAMES_CN = (
    "高牌",      # 0
    "一对",      # 1
    "两对",      # 2
    "三条",      # 3
    "顺子",      # 4
    "同花",      # 5
    "葫芦",      # 6
    "四条",      # 7
    "同花顺",    # 8
)

# 顺子掩码表：13 位点数掩码 -> 最高顺子点数索引（A 高为 12；4 表示 5 高顺子，以此类推）
_STRAIGHT_HIGH = [0] * 8192


def _build_straight_table() -> None:
    patterns: list[tuple[int, int]] = []
    # A-2-3-4-5（轮子顺）：最高按 5 计，索引 3（点数 5）
    wheel = (1 << 12) | (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3)
    patterns.append((wheel, 3))
    # 普通顺子：high 从 4（6 高：2-6）到 12（A 高：T-A）
    for high in range(4, 13):
        mask = 0
        for r in range(high - 4, high + 1):
            mask |= 1 << r
        patterns.append((mask, high))
    for mask in range(8192):
        best = 0
        for sm, high in patterns:
            if mask & sm == sm and high > best:
                best = high
        _STRAIGHT_HIGH[mask] = best


_build_straight_table()


def normalize_code(value: str) -> str:
    """把用户输入规范成 ``As``/``Kh``/``Td``/``2c`` 形式（支持 ``10s``）。"""
    s = str(value).strip()
    if not s:
        raise ValueError("空牌面代码")
    s = s.replace(" ", "")
    # 支持 10s / 10S
    if s[:2] == "10":
        s = "T" + s[2:]
    if len(s) != 2:
        raise ValueError(f"非法牌面代码：{value!r}，应为如 As、Kh、Td、2c")
    rank_ch, suit_ch = s[0].upper(), s[1].lower()
    if rank_ch == "10":
        rank_ch = "T"
    if rank_ch not in RANK_INDEX:
        raise ValueError(f"非法点数：{value!r}")
    if suit_ch not in SUIT_INDEX:
        raise ValueError(f"非法花色：{value!r}（应为 s/h/d/c）")
    return rank_ch + suit_ch


class Card:
    """扑克牌对象（与 eval7.Card 用法兼容的最小实现）。"""

    __slots__ = ("rank", "suit", "code")

    def __init__(self, value: str | "Card"):
        if isinstance(value, Card):
            self.rank, self.suit, self.code = value.rank, value.suit, value.code
            return
        code = normalize_code(value)
        self.code = code
        self.rank = RANK_INDEX[code[0]]
        self.suit = SUIT_INDEX[code[1]]

    def __repr__(self) -> str:  # pragma: no cover - 调试友好
        return f"Card({self.code!r})"

    def __str__(self) -> str:
        return self.code

    def __hash__(self) -> int:
        return self.rank * 4 + self.suit

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Card) and self.rank == other.rank and self.suit == other.suit


# 52 张牌单例缓存，避免蒙特卡洛循环里反复构造对象
_ALL_CARDS: tuple[Card, ...] = tuple(
    Card(r + s) for r in RANKS for s in SUITS
)
_CODE_TO_CARD: dict[str, Card] = {c.code: c for c in _ALL_CARDS}


def get_card(value: str | Card) -> Card:
    """返回共享的 Card 单例。"""
    if isinstance(value, Card):
        return value
    code = normalize_code(value)
    return _CODE_TO_CARD[code]


def all_cards() -> tuple[Card, ...]:
    return _ALL_CARDS


def _pack_top_ranks(mask: int, n: int) -> list[int]:
    out: list[int] = []
    for r in range(12, -1, -1):
        if mask >> r & 1:
            out.append(r)
            if len(out) == n:
                break
    return out


def evaluate(cards: Iterable[Card | str]) -> int:
    """评估 5~7 张牌的最佳牌力，返回越大越强的整数。

    分值编码：``高位 = 牌型编号 (0~8)``，低位依次填入关键点数（4 位一项）。
    """
    cnt = [0] * 13
    suit_cnt = [0] * 4
    suit_mask = [0] * 4
    rank_mask = 0
    total = 0
    for c in cards:
        if not isinstance(c, Card):
            c = get_card(c)
        r = c.rank
        s = c.suit
        cnt[r] += 1
        suit_cnt[s] += 1
        suit_mask[s] |= 1 << r
        rank_mask |= 1 << r
        total += 1
    if total < 5 or total > 7:
        raise ValueError(f"evaluate 需要 5~7 张牌，收到 {total} 张")

    flush_mask = 0
    for s in range(4):
        if suit_cnt[s] >= 5:
            flush_mask = suit_mask[s]
            break

    # 1) 同花顺
    if flush_mask:
        sh = _STRAIGHT_HIGH[flush_mask]
        if sh:
            return (8 << 20) | sh

    # 2) 四条
    for r in range(12, -1, -1):
        if cnt[r] == 4:
            kicker = 0
            for k in range(12, -1, -1):
                if k != r and cnt[k] > 0:
                    kicker = k
                    break
            return (7 << 20) | (r << 4) | kicker

    trips = [r for r in range(12, -1, -1) if cnt[r] >= 3]
    pairs = [r for r in range(12, -1, -1) if cnt[r] >= 2]

    # 3) 葫芦
    if trips:
        t = trips[0]
        p = next((x for x in pairs if x != t), None)
        if p is not None:
            return (6 << 20) | (t << 4) | p

    # 4) 同花
    if flush_mask:
        top = _pack_top_ranks(flush_mask, 5)
        return (5 << 20) | (top[0] << 16) | (top[1] << 12) | (top[2] << 8) | (top[3] << 4) | top[4]

    # 5) 顺子
    sh = _STRAIGHT_HIGH[rank_mask]
    if sh:
        return (4 << 20) | sh

    # 6) 三条
    if trips:
        t = trips[0]
        kickers = [r for r in range(12, -1, -1) if r != t and cnt[r] > 0][:2]
        return (3 << 20) | (t << 12) | (kickers[0] << 8) | (kickers[1] << 4)

    # 7) 两对
    if len(pairs) >= 2:
        p1, p2 = pairs[0], pairs[1]
        kicker = next((r for r in range(12, -1, -1) if r not in (p1, p2) and cnt[r] > 0), 0)
        return (2 << 20) | (p1 << 8) | (p2 << 4) | kicker

    # 8) 一对
    if pairs:
        p = pairs[0]
        kickers = [r for r in range(12, -1, -1) if r != p and cnt[r] > 0][:3]
        return (1 << 20) | (p << 12) | (kickers[0] << 8) | (kickers[1] << 4) | kickers[2]

    # 9) 高牌
    top = _pack_top_ranks(rank_mask, 5)
    return (top[0] << 16) | (top[1] << 12) | (top[2] << 8) | (top[3] << 4) | top[4]


def category_index(score: int) -> int:
    """从 evaluate 的分值取回牌型编号（0~8）。"""
    return int(score) >> 20


def category_name(score: int) -> str:
    """从 evaluate 的分值取回中文牌型名称。"""
    idx = category_index(score)
    return CATEGORY_NAMES_CN[idx] if 0 <= idx < len(CATEGORY_NAMES_CN) else "未知"
