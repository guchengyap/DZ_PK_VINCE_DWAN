"""胜率与赔率计算引擎（纯本地离线）。

功能：
- 蒙特卡洛胜率（默认 5000 次）：优先使用官方 ``eval7``；不可用时自动使用
  ``core.eval7_compat``（同接口纯 Python 实现，牌力比较语义一致）。
- 底池赔率（Pot Odds %）
- SPR（筹码底池比）
- 补牌数（Outs：下一张能提升我方成牌强度的剩余牌数）
- 牌面结构 / 当前成牌描述（供本地大模型与浮窗展示）

全部计算在本地内存完成，不联网、不读写游戏进程。
"""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import eval7_compat as _compat  # noqa: E402

# 优先官方 eval7；未安装/不可用时回退兼容实现
try:  # pragma: no cover - 取决于本机环境
    import eval7 as _official_eval7  # type: ignore

    HAS_OFFICIAL_EVAL7 = True
except Exception:  # ImportError 或二进制加载异常
    _official_eval7 = None
    HAS_OFFICIAL_EVAL7 = False

_ENGINE = _official_eval7 if HAS_OFFICIAL_EVAL7 else _compat
EVAL_BACKEND = "eval7" if HAS_OFFICIAL_EVAL7 else "eval7_compat"

DEFAULT_SIMULATIONS = 5000

# 52 张牌规范代码与引擎 Card 对象缓存
DECK_CODES: tuple[str, ...] = tuple(
    r + s for r in _compat.RANKS for s in _compat.SUITS
)
_ENGINE_CARDS: dict[str, Any] = {code: _ENGINE.Card(code) for code in DECK_CODES}

# 牌面中文显示用：点数 / 花色符号
_RANK_DISPLAY = {
    "T": "10",
    "J": "J",
    "Q": "Q",
    "K": "K",
    "A": "A",
}
_SUIT_SYMBOL = {"s": "♠", "h": "♥", "d": "♦", "c": "♣"}
_STREET_NAMES = {0: "翻牌前", 3: "翻牌圈", 4: "转牌圈", 5: "河牌圈"}


# ---------------------------------------------------------------------------
# 牌面规范化与评估封装
# ---------------------------------------------------------------------------
def normalize_cards(cards: Iterable[str]) -> list[str]:
    """把牌面代码列表规范化并做合法性检查（允许空列表）。"""
    if cards is None:
        return []
    out: list[str] = []
    for c in cards:
        if c is None:
            continue
        code = _compat.normalize_code(str(c))
        out.append(code)
    return out


def _checked_cards(cards: Iterable[str], label: str) -> list[str]:
    codes = normalize_cards(cards)
    if len(set(codes)) != len(codes):
        raise ValueError(f"{label}存在重复牌面：{codes}")
    return codes


def _eval_codes(codes: Sequence[str]) -> int:
    """用当前后端评估 5~7 张牌。"""
    return _ENGINE.evaluate([_ENGINE_CARDS[c] for c in codes])


def _category_of(codes: Sequence[str]) -> str:
    """当前最佳成牌的中文牌型（始终用兼容评估器，保证分类口径一致）。"""
    if len(codes) < 5:
        return "—"
    score = _compat.evaluate([_compat.get_card(c) for c in codes])
    return _compat.category_name(score)


def pretty_card(code: str) -> str:
    """``As`` -> ``A♠``，``Th`` -> ``10♥``（用于界面显示）。"""
    try:
        c = _compat.normalize_code(code)
    except ValueError:
        return str(code)
    return _RANK_DISPLAY.get(c[0], c[0]) + _SUIT_SYMBOL.get(c[1], c[1])


def pretty_cards(codes: Iterable[str]) -> str:
    items = list(codes or [])
    return " ".join(pretty_card(c) for c in items) if items else "—"


# ---------------------------------------------------------------------------
# 蒙特卡洛胜率
# ---------------------------------------------------------------------------
def monte_carlo_equity(
    hero_cards: Iterable[str],
    board_cards: Iterable[str] = (),
    num_opponents: int = 1,
    simulations: int = DEFAULT_SIMULATIONS,
    seed: int | None = None,
) -> dict[str, Any]:
    """蒙特卡洛胜率模拟。

    参数：
        hero_cards: 我方 2 张手牌（如 ``["As", "Kh"]``）
        board_cards: 已知公共牌 0~5 张
        num_opponents: 对手数量（每人随机 2 张未知手牌）
        simulations: 模拟次数，默认 5000
        seed: 可选随机种子（便于测试复现）

    返回字典含 ``equity_pct``（胜率份额含平局分摊，%）、``win_pct``、``tie_pct``、
    ``lose_pct``、``simulations``、``num_opponents``、``backend``。
    """
    hero = _checked_cards(hero_cards, "手牌")
    board = _checked_cards(board_cards, "公共牌")
    if len(hero) != 2:
        raise ValueError(f"手牌必须为 2 张，收到 {len(hero)} 张：{hero}")
    if len(board) > 5:
        raise ValueError(f"公共牌最多 5 张，收到 {len(board)} 张")
    if len(set(hero) & set(board)) != 0:
        raise ValueError("手牌与公共牌存在重复牌面")
    num_opponents = int(num_opponents)
    if num_opponents < 1:
        raise ValueError("对手数量至少为 1")
    simulations = int(simulations)
    if simulations < 1:
        raise ValueError("模拟次数至少为 1")

    used = set(hero) | set(board)
    deck = [c for c in DECK_CODES if c not in used]
    need_board = 5 - len(board)
    draw_n = need_board + 2 * num_opponents
    if draw_n > len(deck):
        raise ValueError("剩余牌不足，无法模拟该对手数量的对局")

    rng = random.Random(seed)
    wins = ties = 0
    tie_units = 0.0

    for _ in range(simulations):
        sampled = rng.sample(deck, draw_n)
        full_board = board + sampled[:need_board]
        hero_score = _eval_codes(hero + full_board)
        opp_cards = sampled[need_board:]

        best_opp = -1
        tied_opps = 0
        for k in range(num_opponents):
            sc = _eval_codes([opp_cards[2 * k], opp_cards[2 * k + 1]] + full_board)
            if sc > best_opp:
                best_opp = sc
                tied_opps = 1
            elif sc == best_opp:
                tied_opps += 1

        if hero_score > best_opp:
            wins += 1
        elif hero_score == best_opp:
            ties += 1
            tie_units += 1.0 / (tied_opps + 1)  # 与并列对手平分底池

    equity_units = wins + tie_units
    return {
        "simulations": simulations,
        "num_opponents": num_opponents,
        "equity_pct": round(equity_units / simulations * 100.0, 2),
        "win_pct": round(wins / simulations * 100.0, 2),
        "tie_pct": round(ties / simulations * 100.0, 2),
        "lose_pct": round((simulations - wins - ties) / simulations * 100.0, 2),
        "backend": EVAL_BACKEND,
    }


# ---------------------------------------------------------------------------
# 底池赔率 / SPR / 补牌
# ---------------------------------------------------------------------------
def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN
        return None
    return v


def pot_odds_pct(call_amount: Any, pot_amount: Any) -> float | None:
    """底池赔率（%）= 需跟注 / (当前底池 + 需跟注) × 100。

    需跟注为 0（过牌/无需跟注）时返回 0.0；数据缺失返回 ``None``。
    """
    call = _to_float(call_amount)
    pot = _to_float(pot_amount)
    if call is None or pot is None or pot < 0 or call < 0:
        return None
    if call == 0:
        return 0.0
    total = pot + call
    if total <= 0:
        return None
    return round(call / total * 100.0, 2)


def calc_spr(hero_stack: Any, pot_amount: Any) -> float | None:
    """SPR（筹码底池比）= 有效筹码 / 底池。"""
    stack = _to_float(hero_stack)
    pot = _to_float(pot_amount)
    if stack is None or pot is None or stack <= 0 or pot <= 0:
        return None
    return round(stack / pot, 2)


def _cat_index(codes: Sequence[str]) -> int:
    """当前成牌的牌型编号（0 高牌 ~ 8 同花顺，用于补牌判定）。"""
    score = _compat.evaluate([_compat.get_card(c) for c in codes])
    return _compat.category_index(score)


def calc_outs(hero_cards: Iterable[str], board_cards: Iterable[str]) -> dict[str, Any]:
    """计算下一张牌的补牌数（Outs）。

    仅翻牌圈（2 手牌 + 3 公共牌）与转牌圈（2 手牌 + 4 公共牌）统计下一张
    公共牌；翻牌前/河牌圈返回 0。补牌口径：该剩余牌能让**我方牌型升级**
    （高牌→一对→两对→三条→顺子→同花→葫芦→四条→同花顺），且升级确实
    与我方手牌相关（例如高牌成对必须是击中自己的手牌点数，而不是公共牌
    自己成对；转牌圈完全由公共牌组成的成牌不算）。因此听花会得到剩余
    同花牌张、听顺会得到成顺牌张、两张高牌会得到 6 张成对补牌等常见口径。
    """
    hero = _checked_cards(hero_cards, "手牌")
    board = _checked_cards(board_cards, "公共牌")
    if len(hero) != 2 or len(board) not in (3, 4):
        return {"outs": 0, "outs_cards": [], "note": "仅翻牌圈/转牌圈统计补牌"}

    used = set(hero) | set(board)
    unseen = [c for c in DECK_CODES if c not in used]
    hero_ranks = {c[0] for c in hero}
    current_cat = _cat_index(hero + board)
    better: list[str] = []

    for c in unseen:
        new_cards = hero + board + [c]
        new_cat = _cat_index(new_cards)
        if new_cat <= current_cat:
            continue

        counts: dict[str, int] = {}
        for card in new_cards:
            counts[card[0]] = counts.get(card[0], 0) + 1

        if new_cat == 1:  # 一对：必须命中自己手牌的点数
            ok = any(counts.get(r, 0) >= 2 for r in hero_ranks)
        elif new_cat == 2:  # 两对：至少一对来自自己手牌
            ok = any(counts.get(r, 0) >= 2 for r in hero_ranks)
        elif new_cat == 3:  # 三条：三条点数需来自自己手牌
            ok = any(counts.get(r, 0) >= 3 for r in hero_ranks)
        else:
            # 顺子/同花/葫芦/四条/同花顺：转牌圈时排除“公共牌自己成牌”
            if len(board) == 4 and _eval_codes(board + [c]) >= _eval_codes(new_cards):
                ok = False
            else:
                ok = True
        if ok:
            better.append(c)

    return {
        "outs": len(better),
        "outs_cards": better,
        "note": "下一张能让我方牌型升级的剩余牌数（含成对等次级补牌）",
    }


# ---------------------------------------------------------------------------
# 牌面结构描述
# ---------------------------------------------------------------------------
def describe_board(hero_cards: Iterable[str], board_cards: Iterable[str]) -> str:
    """生成简洁牌面结构描述，如 ``转牌圈 · 彩虹面 · 对子面 · 偏连接 · 当前成牌: 一对``。"""
    hero = normalize_cards(hero_cards)
    board = _checked_cards(board_cards, "公共牌")
    if not board:
        return "翻牌前（无公共牌）"

    street = _STREET_NAMES.get(len(board), f"{len(board)}张公共牌")
    parts = [street]

    # 花色结构
    suit_counts = {s: 0 for s in "shdc"}
    for c in board:
        suit_counts[c[1]] += 1
    max_suit = max(suit_counts.values())
    if max_suit >= 3:
        suit_name = {3: "三张同花面", 4: "四张同花面", 5: "同花面"}[max_suit]
        parts.append(suit_name)
    elif max_suit == 2:
        parts.append("两色面")
    else:
        parts.append("彩虹面")

    # 点数结构
    rank_counts: dict[str, int] = {}
    for c in board:
        rank_counts[c[0]] = rank_counts.get(c[0], 0) + 1
    counts_desc = sorted(rank_counts.values(), reverse=True)
    if counts_desc[0] >= 3:
        parts.append("三条面")
    elif counts_desc[:2] == [2, 2]:
        parts.append("双对子面")
    elif counts_desc[0] == 2:
        parts.append("对子面")

    # 连接度
    rank_vals = sorted({_compat.RANK_INDEX[c[0]] for c in board})
    span = rank_vals[-1] - rank_vals[0]
    if span <= 4:
        parts.append("连接紧密（顺子/听顺面）")
    elif span <= 6:
        parts.append("偏连接")
    else:
        parts.append("牌面较干")

    if len(hero) == 2 and len(hero) + len(board) >= 5:
        parts.append(f"当前成牌：{_category_of(hero + board)}")
    return " · ".join(parts)


# ---------------------------------------------------------------------------
# 一站式分析
# ---------------------------------------------------------------------------
def analyze_spot(
    hero_cards: Iterable[str],
    board_cards: Iterable[str] = (),
    *,
    pot: Any = None,
    call: Any = None,
    hero_stack: Any = None,
    num_opponents: int = 1,
    simulations: int = DEFAULT_SIMULATIONS,
    seed: int | None = None,
) -> dict[str, Any]:
    """汇总计算一手牌的全部本地指标，返回可直接供浮窗/大模型使用的字典。"""
    hero = _checked_cards(hero_cards, "手牌")
    board = _checked_cards(board_cards, "公共牌")
    if len(hero) != 2:
        raise ValueError(f"手牌必须为 2 张，实际识别到 {len(hero)} 张：{hero}")
    if len(set(hero) & set(board)) != 0:
        raise ValueError("手牌与公共牌存在重复牌面")

    pot_val = _to_float(pot)
    call_val = _to_float(call)
    stack_val = _to_float(hero_stack)
    opponents = max(1, int(num_opponents))

    equity = monte_carlo_equity(
        hero, board, num_opponents=opponents, simulations=simulations, seed=seed
    )
    odds = pot_odds_pct(call_val, pot_val)
    spr = calc_spr(stack_val, pot_val)
    outs = calc_outs(hero, board)
    texture = describe_board(hero, board)

    current_cards = hero + board if len(hero) + len(board) >= 5 else []
    hand_cat = _category_of(current_cards) if current_cards else "—"

    edge = None
    if odds is not None:
        edge = round(equity["equity_pct"] - odds, 2)

    return {
        "hero_cards": hero,
        "board_cards": board,
        "street": _STREET_NAMES.get(len(board), f"{len(board)}张公共牌"),
        "num_opponents": opponents,
        "simulations": simulations,
        "equity_pct": equity["equity_pct"],
        "win_pct": equity["win_pct"],
        "tie_pct": equity["tie_pct"],
        "lose_pct": equity["lose_pct"],
        "pot": pot_val,
        "call": call_val,
        "pot_odds_pct": odds,
        "hero_stack": stack_val,
        "spr": spr,
        "outs": outs["outs"],
        "outs_cards": outs["outs_cards"],
        "outs_note": outs["note"],
        "board_texture": texture,
        "hand_category": hand_cat,
        "equity_edge_pct": edge,
        "backend": equity["backend"],
    }


if __name__ == "__main__":  # 简单自检
    demo = analyze_spot(
        ["As", "Ks"],
        ["Qs", "7h", "2c"],
        pot=1000,
        call=250,
        hero_stack=10000,
        num_opponents=2,
        simulations=DEFAULT_SIMULATIONS,
        seed=42,
    )
    print("评估后端:", EVAL_BACKEND)
    print("演示结果:")
    for k in (
        "hero_cards", "board_cards", "street", "equity_pct", "pot_odds_pct",
        "spr", "outs", "board_texture", "hand_category",
    ):
        print(f"  {k}: {demo[k]}")
