# -*- coding: utf-8 -*-
"""夜间卡死回归（2026-12-05）—— 摘要模型调用**绝不许**阻塞夜间推进。

案发现场：女巫毒药窗口到点、没人操作 ⇒ 驱动器注入默认 `pass` ⇒ 走
`Session._act_locked` ⇒ 里面**同步**调 `ensure_night_summaries()`（一个可选的
模型摘要）。模型网络一挂，这一步就冻住：面板不退、闭眼句不念、下一节点不开。
真机日志里出现过 577s / 685s 的夜晚冻结。

修法：摘要改成后台 daemon 线程，调用方立即返回。这个用例钉住三件事：
  ① 毒药窗口的到点注入在模型**挂住**时也必须在 1 秒内返回；
  ② 注入本身必须已经落库（毒药这一问收口）；
  ③ 同一批摘要只跑一次（后台在飞时再次调用不重复起线程）。

跑法（仓库根目录）：
    ./.venv/Scripts/python.exe tests/_smoke-night-stall.py
"""
import sys as _sys
try:
    _sys.stdout.reconfigure(errors="replace")
except Exception:         # noqa: BLE001
    pass
import os
import sys
import time
import threading
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) or ".")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

os.environ.setdefault("MOCK", "1")
os.environ.setdefault("MOCK_ASR", "1")
os.environ.setdefault("MOCK_LLM", "1")
os.environ.setdefault("MOCK_TTS", "1")

import server                    # noqa: E402,F401
import game_api as _ga           # noqa: E402
import night_driver              # noqa: E402
import night_script              # noqa: E402
from engine import Phase         # noqa: E402

PASS, FAIL = [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(("  OK   " if ok else "  FAIL ") + name
          + (f"  <- {detail}" if detail and not ok else ""))


def main() -> int:
    # 这个用例只测"夜间推进不被摘要模型卡住"：所有 AI 都换成零延迟的本地
    # RuleAgent，避免构造 Session 时真的去调模型。
    _ga.AI_AGENT_FACTORY = None
    s = _ga.Session(humans=1, ais=5, seed=11)
    g = s.game
    witch = next((p for p in g.players if p.role.mech == "witch"), None)
    if witch is None:
        print("棋盘里没有女巫，无法复现（这本身是配置错误）")
        return 1
    witch.kind = "human"

    # 摆到「毒药窗口到点」的那一刻，且第 2 夜有第 1 天的发言待摘要。
    g.phase = Phase.NIGHT
    g.round = 2
    g.speeches = [{"seat": 0, "round": 1, "text": "测试发言：我是好人"}]
    poison_node = night_script.ACT_NODE["poison"]
    g.night.update({"kill": -1, "kill_settled": True,
                    "stage": poison_node, "stage_action": "poison",
                    "poison_picked": False, "poison": None,
                    "heal": None, "witch_asked": False})
    s.day_summaries = {}
    s._summary_job = None
    s._summary_fail_until = 0.0

    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_chat(messages):
        calls.append(messages)
        started.set()
        release.wait(8.0)          # 模拟模型/网络挂住（修复前会把整夜冻在这）
        return "第1天摘要：测试。"

    # 摘要只要求 agents 里**任意一个**带 chat_fn 的 Agent。
    # 只留这一个，确保它一定被选中（Session 默认 Agent 可能带真模型通道）。
    s.agents = {0: types.SimpleNamespace(chat_fn=slow_chat)}

    # 这些副作用会推进状态机 / 播音，和本用例无关，换成空实现。
    s.auto_advance = lambda deadline=None: "done"
    s._flush_log = lambda: None
    s._harvest = lambda: None

    t0 = time.monotonic()
    night_driver._inject_default(s, witch.seat, ["poison", "pass"], poison_node)
    elapsed = time.monotonic() - t0
    check("★ 女巫毒药窗口到点注入不被摘要模型阻塞（< 1s）",
          elapsed < 1.0, f"{elapsed:.2f}s")
    check("★ 注入已落库：毒药这一问收口（poison_picked / witch_asked）",
          bool(g.night.get("poison_picked")) and bool(g.night.get("witch_asked")),
          str(g.night))
    check("★ 摘要确实在后台线程里跑（不是没启动）",
          started.wait(1.0), "后台线程没有起来")

    # 后台还在飞：再次调用必须立即返回，且不重复起摘要（同一批只跑一次）。
    before = len(calls)
    t1 = time.monotonic()
    s.ensure_night_summaries()
    again = time.monotonic() - t1
    check("★ 摘要在飞时再次调用立即返回（不干等）", again < 0.5, f"{again:.2f}s")
    check("★ 同一批摘要不会重复起线程", len(calls) == before,
          f"calls {before} -> {len(calls)}")

    release.set()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not s.day_summaries.get(1):
        time.sleep(0.02)
    check("★ 模型返回后摘要写回 day_summaries（后台结果不丢）",
          bool(s.day_summaries.get(1)), str(s.day_summaries))

    print("=" * 74)
    print(f"结果：{len(PASS)}/{len(PASS) + len(FAIL)} 通过")
    if FAIL:
        print("失败项：")
        for n in FAIL:
            print("  - " + n)
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
