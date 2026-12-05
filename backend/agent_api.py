# -*- coding: utf-8 -*-
"""AI 玩家统一接口（2026-11-04）。

目标：AI 玩家是可插拔零件。引擎/驱动器只认这里定义的 4 个决策方法，
不关心对面是提示词模型、规则机器人，还是用户自己带来的 HTTP 服务。

## 协议版本

`PROTOCOL = "werewolf-agent/v1"`

一个 AI 玩家必须提供：

    seat: int
    speak(view, history) -> Decision
    act_on_target(view, history, kind) -> Decision
    decide_yes(view, history, kind) -> Decision
    decide_target(view, history, kind) -> Decision

`view` / `history` 都是引擎已经按**该座位**过滤好的公开/私有信息快照，
AI 不需要、也拿不到别人的底牌。`kind` 是动作名：
`kill` / `investigate` / `heal` / `poison` / `guard` / `shoot` / `vote`。

返回的 `Decision` 里：
  · `text`   发言文本（speak 用）
  · `target` 目标座位（**0 基**，与 view.players[].seat 一致；-1/None 见下）
  · `yes`    是/否决策（女巫解药）
  · `raw`    原始输出（复盘/战术备忘用，可选）
  · `rejected` 被拦下的理由（可选；空列表 = 干净）
  · `card`   局势卡（可选）

## 可选能力（不实现也能上桌）

  · `prefetch` / `chat_fn`：值为真 ⇒ 夜间决策可后台预跑（HTTP/模型类 AI 建议开）
  · `follows_team()`：狼队夜间协商时是否跟随队友（默认 True）
  · `kind` / `model` / `personality` / `level`：展示与复盘元信息
  · `summarize` / `experiences`：提示词 AI 的上下文压缩/跨局经验（自定义 AI 可忽略）

## 怎么接自己的 AI

  · Python：放一个模块（如 `backend/agents_plugins/my_agent.py`）实现上面的类，
    并提供 `create_agent(seat, rng, level="", config=None)`；启动时设
    `AI_PLAYER=agents_plugins.my_agent`。
  · 任意语言：起一个 HTTP 服务，设 `AI_PLAYER=http` + `AI_PLAYER_HTTP_URL=...`；
    请求/响应格式见 `docs/AI玩家接口.md`。

本模块**不 import 任何 Agent 实现**：只放协议和 Decision，避免循环依赖。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

PROTOCOL = "werewolf-agent/v1"

REQUIRED_METHODS = ("speak", "act_on_target", "decide_yes", "decide_target")


@dataclass
class Decision:
    """一次 AI 决策。字段语义与旧 `agents.Decision` 完全一致（已搬到接口层）。"""
    text: str = ""
    target: Optional[int] = None
    yes: Optional[bool] = None      # 「要不要」类决策（女巫用药）；None = 没问过 / 没听懂
    raw: str = ""
    rejected: List[str] = None  # type: ignore[assignment]
    # 局势卡（G4）：这段公开发言的要点（怀疑谁 / 站边谁 / 自称什么）。
    card: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.rejected is None:
            self.rejected = []


@runtime_checkable
class PlayerAgent(Protocol):
    """任何 AI 玩家要实现的统一接口。结构化类型：不必继承本类。"""

    seat: int

    def speak(self, view: Dict[str, Any], history: List[str]) -> Decision:
        ...

    def act_on_target(self, view: Dict[str, Any], history: List[str],
                      kind: str) -> Decision:
        ...

    def decide_yes(self, view: Dict[str, Any], history: List[str],
                   kind: str) -> Decision:
        ...

    def decide_target(self, view: Dict[str, Any], history: List[str],
                      kind: str) -> Decision:
        ...


def validate_agent(agent: Any, origin: str = "agent") -> Any:
    """启动/装配时尽早报错：缺方法的插件不要等到夜里才炸。"""
    if agent is None:
        raise TypeError(f"{origin} 没有创建出 AI 玩家（返回 None）")
    missing = [m for m in REQUIRED_METHODS if not callable(getattr(agent, m, None))]
    if missing:
        raise TypeError(f"{origin} 不满足 {PROTOCOL}：缺少方法 {', '.join(missing)}")
    if not hasattr(agent, "seat"):
        raise TypeError(f"{origin} 不满足 {PROTOCOL}：缺少 seat")
    return agent


def prefetches(agent: Any) -> bool:
    """这个 AI 的决策是否值得后台预跑（模型/HTTP 类慢 AI = True）。

    新接口优先认 `prefetch`；老提示词 Agent 没有它时退回 `chat_fn`（旧行为）。
    规则机器人没有 chat_fn ⇒ 不预跑，保持同步与确定性。
    """
    p = getattr(agent, "prefetch", None)
    if p is not None:
        try:
            return bool(p() if callable(p) else p)
        except Exception:          # noqa: BLE001
            return False
    return getattr(agent, "chat_fn", None) is not None


def follows_team(agent: Any) -> bool:
    """狼队协商时的跟随策略；接口没提供 ⇒ True（旧行为）。"""
    fn = getattr(agent, "follows_team", None)
    if not callable(fn):
        return True
    try:
        return bool(fn())
    except Exception:              # noqa: BLE001
        return True


def agent_info(agent: Any) -> Dict[str, Any]:
    """展示/复盘用的只读元信息（不参与决策）。"""
    return {
        "seat": getattr(agent, "seat", None),
        "kind": getattr(agent, "kind", None) or type(agent).__name__,
        "model": getattr(agent, "model", None),
        "level": getattr(agent, "level", None),
        "personality": getattr(agent, "personality", None),
        "prefetch": prefetches(agent),
    }


def _as_int(v: Any) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _as_bool(v: Any) -> Optional[bool]:
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "y", "是", "救", "用", "要"):
        return True
    if s in ("0", "false", "no", "n", "否", "不", "不救", "不用", "不要"):
        return False
    return None


def decision_from_mapping(data: Any, request: str = "",
                          raw: str = "") -> Decision:
    """把 HTTP/插件返回的 JSON 对象归一成 Decision。

    `request` 用于区分「明确弃票」和「解析失败」：
      · decide_target/act_on_target 里 `pass=true` 或 `action=pass` ⇒ target=None 且 rejected 为空；
      · 缺 target ⇒ rejected 非空（调用方据此走兜底）。
    """
    if not isinstance(data, dict):
        raise TypeError("AI 返回的 decision 必须是 JSON 对象")
    action = str(data.get("action") or "").strip().lower()
    is_pass = bool(data.get("pass")) or action in (
        "pass", "skip", "abstain", "弃权", "弃票", "不做", "不用")
    text = data.get("text")
    if text is None:
        text = data.get("speak")
    text = "" if text is None else str(text)
    target = _as_int(data.get("target"))
    yes = _as_bool(data.get("yes"))
    if yes is None and request == "decide_yes":
        if is_pass or action in ("no", "decline", "不救", "不毒"):
            yes = False
        elif action in ("yes", "use", "heal", "poison", "救", "用"):
            yes = True
    rejected = data.get("rejected") or []
    if isinstance(rejected, str):
        rejected = [rejected]
    elif not isinstance(rejected, list):
        rejected = [str(rejected)]
    if not raw:
        raw = str(data.get("raw") or "")
    card = data.get("card") if isinstance(data.get("card"), dict) else None
    if request in ("act_on_target", "decide_target") and target is None:
        if not is_pass and not rejected:
            rejected = [f"无法从回复中解析座位号：{raw[:40] or data!r}"[:200]]
    return Decision(text=text, target=target, yes=yes, raw=raw,
                    rejected=list(rejected), card=card)
