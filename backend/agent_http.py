# -*- coding: utf-8 -*-
"""HTTP AI 玩家适配器（2026-11-04）。

把「用户自己带来的 AI」接上桌：只要它提供一个 HTTP 端点，按
`docs/AI玩家接口.md` 的 `werewolf-agent/v1` 协议收发 JSON 即可。
语言/框架不限（Python、Node、Go、托管 API 都行）。

服务端每次决策发一个 POST：

    {
      "protocol": "werewolf-agent/v1",
      "request": "speak" | "act_on_target" | "decide_yes" | "decide_target",
      "kind": "kill" | "investigate" | "heal" | "poison" | "guard" | "shoot" | "vote" | null,
      "seat": 3,
      "view": {...},        // 该座位可见的完整视图（已做信息隔离）
      "history": ["..."]    // 本白天公开发言
    }

响应（`decision` 包一层或直接平铺都行）：

    {"decision": {"text": "我今天先听", "target": 2, "yes": true,
                  "thought": "...", "card": {"accuse": [2]}, "rejected": []}}

**target 用 0 基座位号**（和 `view.players[].seat` 一致）。
`decide_target` / `act_on_target` 想明确“不做”时回
`{"pass": true}`（或 `{"action": "pass"}`）。

失败策略：HTTP 超时/坏 JSON 不会卡住对局 —— 返回带 rejected 的 Decision，
驱动器按它既有的「随机兜底 / 默认放弃」继续推进。
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from agent_api import PROTOCOL, Decision, decision_from_mapping

FALLBACK_SPEAK = "我先过，听你们的。"


def _post_json(url: str, payload: Dict[str, Any],
               headers: Dict[str, str], timeout: float) -> Any:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=float(timeout)) as f:
        raw = f.read().decode("utf-8", "replace")
    if not raw.strip():
        return None
    return json.loads(raw)


class HttpPlayerAgent:
    """一个把决策转发到外部 HTTP 服务的 PlayerAgent。"""

    kind = "http"

    def __init__(self, seat: int, url: str, *,
                 api_key: Optional[str] = None,
                 timeout: float = 20.0,
                 headers: Optional[Dict[str, str]] = None,
                 transport: Optional[Callable[..., Any]] = None,
                 level: Optional[str] = None) -> None:
        if not str(url or "").strip():
            raise ValueError("HTTP AI 需要 url（AI_PLAYER_HTTP_URL）")
        self.seat = int(seat)
        self.url = str(url)
        self.timeout = float(timeout or 20.0)
        self.level = level
        self.model = "http:" + self.url
        self.personality = None
        self.experiences: List[str] = []
        self.summarize = None
        self.best_of = 1
        self._headers = {"Content-Type": "application/json"}
        if api_key:
            self._headers["Authorization"] = "Bearer " + str(api_key)
        self._headers.update(headers or {})
        self._transport = transport or _post_json

    @property
    def prefetch(self) -> bool:
        """外部服务通常比本地规则慢：夜间决策走后台预跑。"""
        return True

    def _call(self, request: str, view: Dict[str, Any],
              history: List[str], kind: Optional[str] = None) -> Any:
        payload = {
            "protocol": PROTOCOL,
            "request": request,
            "kind": kind,
            "seat": self.seat,
            "view": view,
            "history": list(history or []),
        }
        return self._transport(self.url, payload, dict(self._headers), self.timeout)

    def _decision(self, request: str, view: Dict[str, Any],
                  history: List[str], kind: Optional[str] = None) -> Decision:
        try:
            data = self._call(request, view, history, kind)
        except Exception as e:                     # noqa: BLE001
            msg = f"HTTP AI 调用失败：{type(e).__name__}：{str(e)[:120]}"
            return Decision(text=FALLBACK_SPEAK if request == "speak" else "",
                            rejected=[msg])
        # 允许极简响应：直接给字符串/数字/布尔（仍然属于 v1 的宽松子集）。
        if isinstance(data, dict) and "decision" in data:
            data = data["decision"]
        if isinstance(data, str):
            data = {"text": data}
        elif isinstance(data, bool):
            data = {"yes": data}
        elif isinstance(data, (int, float)):
            data = {"target": int(data)}
        try:
            d = decision_from_mapping(data, request=request,
                                      raw=json.dumps(data, ensure_ascii=False))
        except Exception as e:                     # noqa: BLE001
            return Decision(text=FALLBACK_SPEAK if request == "speak" else "",
                            rejected=[f"HTTP AI 响应不合法：{str(e)[:120]}"])
        if request == "speak" and not (d.text or "").strip():
            d.text = FALLBACK_SPEAK
            if not d.rejected:
                d.rejected = ["HTTP AI 没给 text，已用兜底发言"]
        return d

    # ---- PlayerAgent 的四个决策方法 ----------------------------------
    def speak(self, view: Dict[str, Any], history: List[str]) -> Decision:
        return self._decision("speak", view, history)

    def act_on_target(self, view: Dict[str, Any], history: List[str],
                      kind: str) -> Decision:
        return self._decision("act_on_target", view, history, kind)

    def decide_yes(self, view: Dict[str, Any], history: List[str],
                   kind: str) -> Decision:
        return self._decision("decide_yes", view, history, kind)

    def decide_target(self, view: Dict[str, Any], history: List[str],
                      kind: str) -> Decision:
        return self._decision("decide_target", view, history, kind)
