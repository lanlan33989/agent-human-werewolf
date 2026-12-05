# -*- coding: utf-8 -*-
"""AI 玩家可插拔接口回归（2026-11-04）。

钉住四件事：
  ① 现有提示词 AI / 规则 AI / 脚本 AI 都满足统一接口 PlayerAgent；
  ② 自定义 Python 插件能按名字加载并上桌；
  ③ 任意 HTTP AI 能按 werewolf-agent/v1 JSON 协议收发（含错误退化）；
  ④ 夜间预跑认接口能力（HTTP AI 会预跑，规则 AI 不预跑）。

跑法（仓库根目录）：
    ./.venv/Scripts/python.exe tests/_smoke-agent-plugin.py
"""
import sys as _sys
try:
    _sys.stdout.reconfigure(errors="replace")
except Exception:         # noqa: BLE001
    pass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) or ".")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

os.environ.setdefault("MOCK", "1")
os.environ.setdefault("MOCK_ASR", "1")
os.environ.setdefault("MOCK_LLM", "1")
os.environ.setdefault("MOCK_TTS", "1")

import agent_api          # noqa: E402
import agent_http         # noqa: E402
import agent_registry     # noqa: E402
import agents             # noqa: E402
import game_api           # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  OK   " if ok else "  FAIL ") + name
          + (f"  <- {detail}" if detail and not ok else ""))


class _Missing:
    def speak(self, view, history):
        return agent_api.Decision()


def main() -> int:
    old_player = os.environ.get("AI_PLAYER")
    old_factory = game_api.AI_AGENT_FACTORY
    try:
        # ---- ① 现有 AI 都实现统一接口 -------------------------------
        rule = agents.RuleAgent(0)
        scripted = agents.ScriptedAgent(1, ["过"])
        llm = agents.LlmAgent(2, chat_fn=lambda msgs: "过")
        check("规则 AI 满足 PlayerAgent", isinstance(rule, agent_api.PlayerAgent),
              agent_api.agent_info(rule))
        check("脚本 AI 满足 PlayerAgent", isinstance(scripted, agent_api.PlayerAgent))
        check("提示词 AI 满足 PlayerAgent", isinstance(llm, agent_api.PlayerAgent))
        check("模型 AI 走预跑、规则 AI 不走预跑",
              agent_api.prefetches(llm) and not agent_api.prefetches(rule),
              f"llm={agent_api.prefetches(llm)} rule={agent_api.prefetches(rule)}")
        try:
            agent_api.validate_agent(_Missing(), origin="测试替身")
            bad = False
        except TypeError:
            bad = True
        check("缺方法的 AI 在装配时就被拒绝", bad)

        # ---- ② 自定义 Python 插件按名字加载 -------------------------
        ex = agent_registry.create(0, None,
                                   name="agents_plugins.example_agent")
        check("自定义 Python 插件可加载", isinstance(ex, agent_api.PlayerAgent),
              agent_api.agent_info(ex))
        view = {"seat": 0, "players": [
            {"seat": 0, "alive": True}, {"seat": 1, "alive": True},
            {"seat": 2, "alive": True}]}
        d = ex.act_on_target(view, [], "vote")
        check("插件决策能落到合法目标", d.target in (1, 2), str(d))

        # ---- ③ HTTP AI 协议 -----------------------------------------
        calls = []

        def transport(url, payload, headers, timeout):
            calls.append((url, payload, headers, timeout))
            req = payload["request"]
            if req == "speak":
                return {"decision": {"text": "我是 HTTP AI", "thought": "观察"}}
            if req == "decide_yes":
                return {"yes": False}
            if req == "decide_target":
                return {"target": 2}
            return {"target": 1}

        http = agent_http.HttpPlayerAgent(2, "http://ai.test/decide",
                                          api_key="k", timeout=7,
                                          transport=transport)
        check("HTTP AI 走预跑", agent_api.prefetches(http))
        sd = http.speak(view, ["1号：你好"])
        check("HTTP speak 解出 text", sd.text == "我是 HTTP AI", str(sd))
        check("HTTP 请求带协议/座位/视图/历史",
              calls[-1][1]["protocol"] == agent_api.PROTOCOL
              and calls[-1][1]["seat"] == 2
              and calls[-1][1]["view"]["seat"] == 0
              and calls[-1][1]["history"] == ["1号：你好"],
              str(calls[-1][1])[:200])
        check("HTTP 请求带 Bearer key", calls[-1][2].get("Authorization") == "Bearer k")
        yd = http.decide_yes(view, [], "heal")
        check("HTTP decide_yes 解出 false", yd.yes is False, str(yd))
        td = http.decide_target(view, [], "vote")
        check("HTTP decide_target 解出 0 基目标", td.target == 2, str(td))

        def broken(*a, **k):
            raise TimeoutError("模拟超时")

        bad_http = agent_http.HttpPlayerAgent(3, "http://ai.test/x",
                                              transport=broken)
        bd = bad_http.speak(view, [])
        check("HTTP 失败不抛异常，返回兜底发言", bool(bd.text) and bool(bd.rejected),
              str(bd))
        bt = bad_http.act_on_target(view, [], "kill")
        check("HTTP 失败时目标动作交给驱动器兜底", bt.target is None and bool(bt.rejected),
              str(bt))

        # ---- ④ 环境变量选中插件 + Session 装配 ----------------------
        rr = game_api.rules()
        check("/rules 暴露 AI 接口与可选实现",
              rr.get("agent_protocol") == agent_api.PROTOCOL
              and "rule" in [x["name"] for x in rr.get("ai_players") or []],
              str({k: rr.get(k) for k in ("agent_protocol", "ai_player")}))
        os.environ["AI_PLAYER"] = "agents_plugins.example_agent"
        game_api.AI_AGENT_FACTORY = agent_registry.create
        s = game_api.Session(humans=1, ais=3, seed=5)
        kinds = sorted(getattr(a, "kind", "") for a in s.agents.values())
        check("Session 按 AI_PLAYER 装配插件", kinds == ["example"] * len(kinds),
              str(kinds))

        print("=" * 74)
        print(f"结果：{len(PASS)}/{len(PASS) + len(FAIL)} 通过")
        if FAIL:
            print("失败项：")
            for n in FAIL:
                print("  - " + n)
            return 1
        print("ALL GREEN")
        return 0
    finally:
        if old_player is None:
            os.environ.pop("AI_PLAYER", None)
        else:
            os.environ["AI_PLAYER"] = old_player
        game_api.AI_AGENT_FACTORY = old_factory


if __name__ == "__main__":
    raise SystemExit(main())
