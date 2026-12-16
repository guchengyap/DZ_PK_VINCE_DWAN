"""本地 Ollama（qwen3:8b）客户端与全自动生命周期管理。

约束：
- 仅允许连接本机回环 ``http://127.0.0.1:11434``，拒绝任何远程地址；
- 启动时：检测服务 → 未启动则静默后台拉起 ``ollama serve`` → 发送空请求
  携带 ``keep_alive="30m"`` 预热载入 ``qwen3:8b``；
- 退出时：发送 ``keep_alive=0`` 立即卸载模型；若 ``ollama serve`` 由本程序
  拉起，则一并安全终止；
- 内置系统提示词，要求按【建议行动】【数学与牌面】【动态调整】三段输出
  90 字以内的建议；模型不可用时回退到本地规则建议。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.equity_engine import pretty_cards  # noqa: E402

logger = logging.getLogger(__name__)

LOCAL_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3:8b"

ADVICE_SECTIONS = ("【建议行动】", "【数学与牌面】", "【动态调整】")

SYSTEM_PROMPT = (
    "你是本地离线的德州扑克复盘助手，只根据用户提供的数据给出简明、可执行的实战建议。\n"
    "必须严格按以下三段格式输出，不得增删段名、不得使用 Markdown 或编号列表：\n"
    "【建议行动】给出明确的行动倾向（弃牌/过牌/跟注/加注）与理由；\n"
    "【数学与牌面】对比精确胜率与底池赔率，并结合牌面结构、当前成牌与补牌数；\n"
    "【动态调整】结合动态桌风标签、对手数量、SPR 与筹码变化做微调。\n"
    "要求：1) 胜率高于所需底池赔率才倾向跟注/加注，否则谨慎；"
    "2) 三段合计不超过 90 个汉字，结论先行、句子精炼；"
    "3) 数据缺失就直说，不要编造；本建议仅供复盘参考。"
)


def build_user_prompt(result: dict[str, Any]) -> str:
    """把分析结果整理为大模型用户输入。"""
    tracker = result.get("tracker") or {}
    hero = pretty_cards(result.get("hero_cards"))
    board = pretty_cards(result.get("board_cards"))
    street = result.get("street", "—")
    eq = result.get("equity_pct")
    odds = result.get("pot_odds_pct")
    edge = result.get("equity_edge_pct")
    pot = result.get("pot")
    call = result.get("call")
    spr = result.get("spr")
    outs = result.get("outs", 0)
    hand_cat = result.get("hand_category", "—")
    texture = result.get("board_texture", "—")
    style = tracker.get("table_style") or result.get("table_style", "—")
    hands_n = tracker.get("hands_recorded", 0)
    avg_players = tracker.get("avg_players_in_pot")
    raise_freq = tracker.get("preflop_raise_freq_pct", 0.0)
    allin_freq = tracker.get("preflop_allin_freq_pct", 0.0)
    stack_change = tracker.get("hero_stack_change")

    lines = [
        f"手牌：{hero}；公共牌：{board}（{street}）；对手数量：{result.get('num_opponents', 1)} 人",
        f"精确胜率：{eq:.1f}%（{result.get('simulations', 0)} 次蒙特卡洛）"
        if isinstance(eq, (int, float)) else "精确胜率：数据缺失",
    ]
    if pot is not None and call is not None:
        odds_str = f"{odds:.1f}%" if isinstance(odds, (int, float)) else "—"
        lines.append(f"底池：{pot:g}；需跟注：{call:g}；底池赔率：{odds_str}")
    else:
        lines.append("底池/跟注金额：未能识别")
    if isinstance(edge, (int, float)):
        lines.append(f"胜率 - 底池赔率：{edge:+.1f} 个百分点")
    lines.append(
        f"SPR：{f'{spr:.2f}' if isinstance(spr, (int, float)) else '未设置筹码'}"
        f"；补牌：{outs} 张；当前成牌：{hand_cat}"
    )
    lines.append(f"牌面结构：{texture}")
    lines.append(
        f"动态桌风：{style}（已记录 {hands_n} 手，"
        f"平均入池人数：{avg_players if avg_players is not None else '未知'}，"
        f"翻前加注率：{raise_freq}%，翻前全押率：{allin_freq}%，"
        f"自身筹码变化：{f'{stack_change:+g}' if isinstance(stack_change, (int, float)) else '未知'}）"
    )
    lines.append("请严格按【建议行动】【数学与牌面】【动态调整】三段、90 字以内输出。")
    return "\n".join(lines)


def fallback_advice(result: dict[str, Any]) -> str:
    """本地规则兜底建议（当 Ollama 不可用/超时/模型格式不符时使用）。"""
    eq = result.get("equity_pct")
    odds = result.get("pot_odds_pct")
    call = result.get("call")
    pot = result.get("pot")
    spr = result.get("spr")
    outs = result.get("outs", 0)
    hand_cat = result.get("hand_category", "—")
    style = result.get("table_style") or (result.get("tracker") or {}).get("table_style", "—")

    if not isinstance(eq, (int, float)):
        action = "数据不足，暂不建议行动"
        math_line = "胜率与牌面数据缺失，无法对比底池赔率"
    elif call is not None and call > 0 and isinstance(odds, (int, float)):
        if eq >= odds + 8:
            action = "胜率明显高于赔率，倾向加注或跟注"
        elif eq >= odds:
            action = "胜率略高于赔率，倾向小注跟注"
        else:
            action = "胜率低于底池赔率，倾向弃牌或过牌"
        math_line = f"胜率{eq:.0f}%对赔率{odds:.0f}%"
    else:
        if eq >= 65:
            action = "胜率占优，倾向主动下注或加注"
        elif eq >= 45:
            action = "胜率中等，倾向控池跟注或过牌"
        else:
            action = "胜率偏低，倾向谨慎弃牌或过牌"
        math_line = f"胜率{eq:.0f}%，赔率数据缺失"

    part2 = f"{math_line}；{hand_cat}，补牌{outs}张"
    part3 = f"{style}"
    if isinstance(spr, (int, float)):
        part3 += f"，SPR {spr:.1f}"
    if pot is None:
        part3 += "，底池未识别"
    return f"【建议行动】{action}【数学与牌面】{part2}【动态调整】{part3}"


def ensure_advice_format(text: str | None) -> bool:
    """检查三段格式是否完整。"""
    if not text:
        return False
    return all(sec in text for sec in ADVICE_SECTIONS)


def clean_advice_text(text: str) -> str:
    """去掉 qwen3 可能输出的 ``…`` 思考块、首尾空白与多余空行。"""
    if not text:
        return ""
    # 思考标签用拼接构造，避免源码中出现类似 XML 的标签影响编辑工具
    open_tag = "<" + "think" + ">"
    close_tag = "</" + "think" + ">"
    cleaned = re.sub(
        re.escape(open_tag) + r".*?" + re.escape(close_tag),
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    cleaned = "\n".join(lines).strip().strip('"').strip("“”")
    return cleaned


class OllamaClient:
    """本地 Ollama 生命周期与对话封装。"""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = LOCAL_HOST,
        keep_alive: str = "30m",
        timeout: float = 120.0,
        load_timeout: float = 300.0,
        temperature: float = 0.3,
        num_predict: int = 180,
    ) -> None:
        host = (host or LOCAL_HOST).rstrip("/")
        parsed = urlparse(host)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.port != 11434
        ):
            raise ValueError("出于离线安全约束，Ollama 仅允许连接本机 http://127.0.0.1:11434")
        self.host = host
        self.model = model or DEFAULT_MODEL
        self.keep_alive = keep_alive or "30m"
        self.timeout = float(timeout)
        self.load_timeout = float(load_timeout)
        self.temperature = float(temperature)
        self.num_predict = int(num_predict)

        self.status = "未连接"
        self.warmed = False
        self.started_service = False
        self._serve_proc: subprocess.Popen | None = None
        self._closed = False
        self._close_lock = threading.RLock()
        self._warm_lock = threading.Lock()

    # ------------------------------------------------------------------
    # HTTP 探测
    # ------------------------------------------------------------------
    def is_service_up(self, timeout: float = 1.0) -> bool:
        try:
            resp = requests.get(f"{self.host}/api/tags", timeout=timeout)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def list_models(self, timeout: float = 3.0) -> list[str]:
        try:
            resp = requests.get(f"{self.host}/api/tags", timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.debug("获取本地 Ollama 模型列表失败：%s", exc)
            return []
        out: list[str] = []
        for item in data.get("models", []) or []:
            name = item.get("name") or item.get("model")
            if name:
                out.append(str(name))
        return out

    def _model_installed(self) -> bool:
        models = self.list_models()
        if self.model in models:
            return True
        if ":" not in self.model:
            return any(m.split(":")[0] == self.model for m in models)
        # 某些版本名称带命名空间前缀，如 registry.ollama.ai/library/qwen3:8b
        return any(m.endswith("/" + self.model) for m in models)

    # ------------------------------------------------------------------
    # 服务生命周期
    # ------------------------------------------------------------------
    @staticmethod
    def _find_ollama_exe() -> str | None:
        candidates: list[str | None] = [os.environ.get("OLLAMA_EXE"), shutil.which("ollama")]
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(str(Path(local) / "Programs" / "Ollama" / "ollama.exe"))
        for pf in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if pf:
                candidates.append(str(Path(pf) / "Ollama" / "ollama.exe"))
        for c in candidates:
            if c and Path(c).is_file():
                return c
        return None

    def start_service_if_needed(self) -> None:
        """检测本地 Ollama 服务；未启动则静默后台拉起 ``ollama serve``。"""
        if self.is_service_up():
            self.status = "服务在线"
            logger.info("本地 Ollama 服务已在线：%s", self.host)
            return
        exe = self._find_ollama_exe()
        if not exe:
            self.status = "未找到 ollama 可执行文件"
            raise RuntimeError("未找到 ollama 可执行文件（需已安装 Ollama 并加入 PATH）")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        logger.info("本地 Ollama 未运行，后台拉起：%s serve", exe)
        try:
            self._serve_proc = subprocess.Popen(
                [exe, "serve"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            self.started_service = True
        except OSError as exc:
            self.status = "拉起 Ollama 服务失败"
            raise RuntimeError(f"拉起 ollama serve 失败：{exc}") from exc

        deadline = time.time() + 25.0
        while time.time() < deadline:
            if self.is_service_up(timeout=1.0):
                self.status = "服务已启动"
                logger.info("本地 Ollama 服务启动成功")
                return
            proc = self._serve_proc
            if proc is not None and proc.poll() is not None and not self.is_service_up():
                break
            time.sleep(0.4)
        self.status = "Ollama 服务启动超时"
        raise RuntimeError("ollama serve 启动超时（请检查是否已手动启动 Ollama）")

    def start_and_warmup(self) -> tuple[bool, str]:
        """启动服务并预热模型（keep_alive=30m），返回 ``(是否成功, 状态文案)``。"""
        with self._warm_lock:
            if self._closed:
                return False, "客户端已关闭"
            try:
                self.start_service_if_needed()
                if not self._model_installed():
                    raise RuntimeError(f"本地未找到模型 {self.model}（请先 ollama pull {self.model}）")
                self.status = f"正在预热 {self.model}…"
                logger.info("发送空请求预热模型 %s（keep_alive=%s）", self.model, self.keep_alive)
                payload = {
                    "model": self.model,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": self.keep_alive,
                }
                resp = requests.post(
                    f"{self.host}/api/generate", json=payload, timeout=self.load_timeout
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"预热请求失败 HTTP {resp.status_code}: {resp.text[:200]}")
                self.warmed = True
                self.status = f"模型已就绪（{self.model}）"
                logger.info("模型 %s 预热完成", self.model)
                return True, self.status
            except Exception as exc:  # noqa: BLE001 - 启动失败不应中断浮窗
                logger.warning("Ollama 预热失败：%s", exc)
                self.status = f"模型未就绪：{exc}"
                return False, self.status

    # ------------------------------------------------------------------
    # 对话建议
    # ------------------------------------------------------------------
    def advice(self, system_prompt: str, user_prompt: str) -> str | None:
        """向本地 qwen3:8b 请求建议；失败返回 ``None``（由调用方回退本地规则）。"""
        if self._closed:
            return None
        if not self.is_service_up(timeout=1.0):
            ok, _ = self.start_and_warmup()
            if not ok:
                return None
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "keep_alive": self.keep_alive,
            "think": False,  # qwen3 关闭思考链，保证 90 字内直出三段建议
            "options": {
                "temperature": self.temperature,
                "num_predict": self.num_predict,
            },
        }
        try:
            resp = requests.post(f"{self.host}/api/chat", json=payload, timeout=self.timeout)
            if resp.status_code == 400:
                # 兼容不支持 think 字段的旧版 Ollama
                payload.pop("think", None)
                resp = requests.post(f"{self.host}/api/chat", json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            content = (data.get("message") or {}).get("content", "")
            text = clean_advice_text(content)
            if not text:
                logger.warning("本地模型返回空内容")
                return None
            logger.info("本地模型建议（%d 字）：%s", len(text), text.replace("\n", " "))
            return text
        except requests.RequestException as exc:
            self.status = f"模型调用失败：{exc}"
            logger.warning("本地模型调用失败：%s", exc)
            return None
        except ValueError as exc:
            self.status = "模型返回解析失败"
            logger.warning("解析 Ollama 返回失败：%s", exc)
            return None

    # ------------------------------------------------------------------
    # 卸载与关闭
    # ------------------------------------------------------------------
    def unload_model(self) -> None:
        """发送 keep_alive=0 让 Ollama 立即卸载 qwen3:8b 释放显存。"""
        if not self.is_service_up(timeout=1.0):
            return
        try:
            resp = requests.post(
                f"{self.host}/api/generate",
                json={
                    "model": self.model,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": 0,
                },
                timeout=10.0,
            )
            logger.info("已发送模型卸载请求（keep_alive=0），HTTP %s", resp.status_code)
            self.warmed = False
            self.status = "模型已卸载"
        except requests.RequestException as exc:
            logger.warning("卸载本地模型失败（可忽略）：%s", exc)

    def stop_service_if_started(self) -> None:
        """若 ``ollama serve`` 由本程序拉起，则安全终止该子进程。"""
        proc = self._serve_proc
        self._serve_proc = None
        if proc is None or proc.poll() is not None:
            self.started_service = False
            return
        logger.info("正在终止由本程序启动的 ollama serve 子进程（pid=%s）", proc.pid)
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        except OSError as exc:
            logger.warning("终止 ollama serve 失败：%s", exc)
        finally:
            self.started_service = False

    def close(self) -> None:
        """关闭客户端：卸载模型，并在需要时终止本程序拉起的服务（幂等）。"""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.unload_model()
            finally:
                try:
                    self.stop_service_if_started()
                finally:
                    self.status = "已关闭"
                    logger.info("Ollama 客户端已关闭")


if __name__ == "__main__":  # 手动自检：启动 → 预热 → 输出建议 → 卸载
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    client = OllamaClient()
    ok, msg = client.start_and_warmup()
    print("预热:", ok, msg)
    if ok:
        demo_result = {
            "hero_cards": ["As", "Ks"],
            "board_cards": ["Qs", "7h", "2c"],
            "street": "翻牌圈",
            "num_opponents": 2,
            "simulations": 5000,
            "equity_pct": 58.6,
            "pot": 1000.0,
            "call": 250.0,
            "pot_odds_pct": 20.0,
            "spr": 4.5,
            "outs": 9,
            "hand_category": "同花听牌",
            "board_texture": "翻牌圈 · 两色面 · 牌面较干",
            "equity_edge_pct": 38.6,
            "tracker": {
                "table_style": "松凶多人桌",
                "hands_recorded": 5,
                "avg_players_in_pot": 3.4,
                "preflop_raise_freq_pct": 60.0,
                "preflop_allin_freq_pct": 20.0,
                "hero_stack_change": 1500,
            },
        }
        text = client.advice(SYSTEM_PROMPT, build_user_prompt(demo_result))
        print("模型输出:", text)
        print("格式完整:", ensure_advice_format(text))
    client.close()
