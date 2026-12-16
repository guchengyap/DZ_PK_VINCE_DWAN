"""动态牌桌状态追踪（本地内存 + 会话统计落盘）。

通过每次浮窗分析时的观测快照（手牌、公共牌、底池、跟注、筹码、在局人数）
自动完成：
- 识别新的一局（手牌变化或公共牌重置/变化），统计已记录局数
- 平均入池人数
- 翻牌前加注 / 全押频率
- 自身筹码变化（记录起始筹码、当前筹码及每局变化）
- 自动输出当前桌风标签：``松凶多人桌`` / ``紧弱被动桌`` /
  ``松弱被动桌`` / ``紧凶桌`` / ``标准均衡桌``

会话统计写入 ``runtime_data/sessions/session_<时间>.json`` 及
``latest_session.json``。仅基于截图识别结果做启发式统计，不读取进程内存。
"""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.path_manager import ensure_dir, get_sessions_dir  # noqa: E402

# 桌风阈值（6 人桌常见口径）
LOOSE_AVG_PLAYERS = 3.0      # 平均入池 >= 3 人视为松/多人
TIGHT_AVG_PLAYERS = 2.3      # 平均入池 <= 2.3 人视为紧
AGGRESSIVE_FREQ = 0.45       # 翻前主动加注/全押频率 >= 45% 视为凶
PASSIVE_FREQ = 0.25          # <= 25% 视为被动


@dataclass
class HandRecord:
    """一局牌的观测汇总。"""

    hand_id: int
    started_at: str
    hole_cards: list[str] = field(default_factory=list)
    first_board: list[str] = field(default_factory=list)
    last_board: list[str] = field(default_factory=list)
    max_board_len: int = 0
    players_in_hand: int | None = None
    final_pot: float | None = None
    preflop_raised: bool = False
    preflop_allin: bool = False
    start_stack: float | None = None
    end_stack: float | None = None
    stack_delta: float | None = None
    observations: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_table_style(
    hands_recorded: int,
    avg_players: float | None,
    aggr_freq: float,
) -> str:
    """根据统计指标输出桌风标签。``aggr_freq`` 为 0~1 小数。"""
    if hands_recorded <= 0:
        return "观察中（样本不足）"
    loose = avg_players is not None and avg_players >= LOOSE_AVG_PLAYERS
    tight = avg_players is not None and avg_players <= TIGHT_AVG_PLAYERS
    aggressive = aggr_freq >= AGGRESSIVE_FREQ
    passive = aggr_freq <= PASSIVE_FREQ
    if loose and aggressive:
        return "松凶多人桌"
    if tight and passive:
        return "紧弱被动桌"
    if loose and passive:
        return "松弱被动桌"
    if tight and aggressive:
        return "紧凶桌"
    return "标准均衡桌"


class TableTracker:
    """本地内存牌桌追踪器（线程安全）。"""

    def __init__(
        self,
        big_blind: float = 500.0,
        session_dir: Path | None = None,
        auto_save: bool = True,
    ) -> None:
        self.big_blind = float(big_blind) if big_blind and big_blind > 0 else 500.0
        self.session_dir = Path(session_dir) if session_dir else get_sessions_dir()
        self.auto_save = auto_save
        self._lock = threading.RLock()
        now = datetime.now()
        self.session_id = now.strftime("%Y%m%d_%H%M%S")
        self.started_at = now.isoformat(timespec="seconds")
        self._hands: list[HandRecord] = []
        self._current: HandRecord | None = None
        self._next_id = 1
        self._session_start_stack: float | None = None
        self._current_stack: float | None = None

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    @staticmethod
    def _norm_cards(cards: Any) -> list[str]:
        if not cards:
            return []
        return [str(c) for c in cards if c]

    @staticmethod
    def _to_float(v: Any) -> float | None:
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return None if f != f else f

    def _new_hand(self, hole: list[str], board: list[str], players: int | None,
                  stack: float | None) -> HandRecord:
        hand = HandRecord(
            hand_id=self._next_id,
            started_at=datetime.now().isoformat(timespec="seconds"),
            hole_cards=list(hole),
            first_board=list(board),
            last_board=list(board),
            max_board_len=len(board),
            players_in_hand=players,
            start_stack=stack,
        )
        self._next_id += 1
        self._current = hand
        return hand

    def _finalize_current(self, next_stack: float | None = None) -> None:
        if self._current is None:
            return
        hand = self._current
        end_stack = next_stack if next_stack is not None else hand.end_stack
        if end_stack is None:
            end_stack = hand.start_stack
        hand.end_stack = end_stack
        if hand.end_stack is not None and hand.start_stack is not None:
            hand.stack_delta = round(hand.end_stack - hand.start_stack, 2)
        self._hands.append(hand)
        self._current = None

    # ------------------------------------------------------------------
    # 观测入口
    # ------------------------------------------------------------------
    def observe(
        self,
        hole_cards: Any,
        board_cards: Any = (),
        *,
        pot: Any = None,
        call: Any = None,
        hero_stack: Any = None,
        players_in_hand: int | None = None,
    ) -> dict[str, Any]:
        """记录一次分析快照，返回当前会话摘要。"""
        with self._lock:
            hole = self._norm_cards(hole_cards)
            board = self._norm_cards(board_cards)
            pot_v = self._to_float(pot)
            call_v = self._to_float(call)
            stack_v = self._to_float(hero_stack)
            players_v = int(players_in_hand) if players_in_hand is not None else None

            # 新一局判定：手牌变化 / 公共牌归零 / 公共牌不是上一帧的前缀
            is_new = self._current is None
            if not is_new and self._current is not None:
                cur = self._current
                hole_changed = bool(hole) and bool(cur.hole_cards) and hole != cur.hole_cards
                board_reset = bool(cur.last_board) and len(board) == 0
                board_diverged = bool(board) and bool(cur.last_board) and (
                    len(board) < len(cur.last_board)
                    or board[: len(cur.last_board)] != cur.last_board
                )
                is_new = hole_changed or board_reset or board_diverged

            if is_new:
                self._finalize_current(next_stack=stack_v)
                self._new_hand(hole, board, players_v, stack_v)
            else:
                hand = self._current
                assert hand is not None
                hand.observations += 1
                if hole and not hand.hole_cards:
                    hand.hole_cards = list(hole)
                if board:
                    if not hand.last_board:
                        hand.first_board = list(board)
                    hand.last_board = list(board)
                    hand.max_board_len = max(hand.max_board_len, len(board))
                if players_v is not None:
                    hand.players_in_hand = players_v
                if pot_v is not None:
                    hand.final_pot = pot_v
                if stack_v is not None:
                    if hand.start_stack is None:
                        hand.start_stack = stack_v
                    hand.end_stack = stack_v

            hand = self._current
            assert hand is not None
            if pot_v is not None:
                hand.final_pot = pot_v
            if players_v is not None:
                hand.players_in_hand = players_v

            # 翻前加注 / 全押启发式判定
            if len(hand.last_board) == 0:
                bb = self.big_blind
                if (pot_v is not None and pot_v > bb * 1.5 * 1.05) or (
                    call_v is not None and call_v > bb * 1.01
                ):
                    hand.preflop_raised = True
                if stack_v is not None and call_v is not None and call_v > 0 and call_v >= stack_v * 0.85:
                    hand.preflop_allin = True

            # 自身筹码追踪
            if stack_v is not None:
                if self._session_start_stack is None:
                    self._session_start_stack = stack_v
                self._current_stack = stack_v
                if hand.start_stack is None:
                    hand.start_stack = stack_v
                hand.end_stack = stack_v

            summary = self.summary()
        if self.auto_save and (is_new or self._current is None):
            self.save_session()
        return summary

    def close_session(self) -> dict[str, Any]:
        """结束当前会话：收尾当前手牌并落盘。"""
        with self._lock:
            if self._current is not None:
                self._finalize_current()
            summary = self.summary()
            if self.auto_save:
                self.save_session()
            return summary

    # ------------------------------------------------------------------
    # 统计汇总
    # ------------------------------------------------------------------
    def _all_hands(self) -> list[HandRecord]:
        hs = list(self._hands)
        if self._current is not None:
            hs.append(self._current)
        return hs

    def summary(self) -> dict[str, Any]:
        """返回当前会话统计摘要（含桌风标签）。"""
        with self._lock:
            hands = self._all_hands()
            n = len(hands)
            players_samples = [h.players_in_hand for h in hands if h.players_in_hand]
            avg_players = (
                round(sum(players_samples) / len(players_samples), 2)
                if players_samples else None
            )
            raise_count = sum(1 for h in hands if h.preflop_raised)
            allin_count = sum(1 for h in hands if h.preflop_allin)
            aggr_count = sum(1 for h in hands if h.preflop_raised or h.preflop_allin)
            raise_freq = raise_count / n if n else 0.0
            allin_freq = allin_count / n if n else 0.0
            aggr_freq = aggr_count / n if n else 0.0
            style = classify_table_style(n, avg_players, aggr_freq)

            stack_change = None
            if self._session_start_stack is not None and self._current_stack is not None:
                stack_change = round(self._current_stack - self._session_start_stack, 2)

            return {
                "session_id": self.session_id,
                "hands_recorded": n,
                "hands_completed": len(self._hands),
                "hands_in_progress": self._current is not None,
                "avg_players_in_pot": avg_players,
                "preflop_raise_count": raise_count,
                "preflop_allin_count": allin_count,
                "preflop_raise_freq_pct": round(raise_freq * 100.0, 1),
                "preflop_allin_freq_pct": round(allin_freq * 100.0, 1),
                "preflop_aggr_freq_pct": round(aggr_freq * 100.0, 1),
                "hero_stack_start": self._session_start_stack,
                "hero_stack_current": self._current_stack,
                "hero_stack_change": stack_change,
                "table_style": style,
            }

    # ------------------------------------------------------------------
    # 落盘
    # ------------------------------------------------------------------
    def save_session(self) -> Path:
        """把会话统计写入 runtime_data/sessions/。"""
        with self._lock:
            self.session_dir = ensure_dir(self.session_dir)
            summary = self.summary()
            all_hands = [h.to_dict() for h in self._all_hands()]
            payload = {
                "session_id": self.session_id,
                "started_at": self.started_at,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "big_blind": self.big_blind,
                "summary": summary,
                "hands": all_hands,
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            target = self.session_dir / f"session_{self.session_id}.json"
            target.write_text(text, encoding="utf-8")
            latest = self.session_dir / "latest_session.json"
            latest.write_text(text, encoding="utf-8")
            return target


if __name__ == "__main__":  # 合成数据自检
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        tr = TableTracker(big_blind=500, session_dir=Path(td), auto_save=False)
        for i in range(4):
            tr.observe(["As", "Kd"], [], pot=2000, call=1000, hero_stack=10000 + i * 500, players_in_hand=4)
        print("松凶样例 ->", tr.summary()["table_style"], tr.summary()["avg_players_in_pot"])
        tr2 = TableTracker(big_blind=500, session_dir=Path(td), auto_save=False)
        for i in range(4):
            tr2.observe(["7c", "2d"], [], pot=750, call=500, hero_stack=10000, players_in_hand=2)
        print("紧弱样例 ->", tr2.summary()["table_style"], tr2.summary()["avg_players_in_pot"])
        print("会话文件:", tr.close_session() is not None, tr.save_session().name)
