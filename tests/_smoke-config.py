# -*- coding: utf-8 -*-
"""规则配置回归（2026-12-05）—— 角色清单 / 板子 / 夜间顺序都从 JSON 来。

用户要求：以后加新角色（警长、狼女之类）、改夜间睁眼顺序，**不改代码**。
这个用例钉住：
  ① 默认配置与旧行为一致（内置 7 角色、6 人板、夜间节点顺序）；
  ② 加一个「狼女」（mechanics=wolf）到 6 人预设 ⇒ 板子里真的有她，
     且她是狼阵营、能触发狼刀节点；
  ③ 改 night.order / 节点窗口 ⇒ night_script 立即按新配置生成；
  ④ 配置写坏 ⇒ 用内置默认值继续跑（不能把游戏打不开）。

跑法（仓库根目录）：
    ./.venv/Scripts/python.exe tests/_smoke-config.py
"""
import sys as _sys
try:
    _sys.stdout.reconfigure(errors="replace")
except Exception:         # noqa: BLE001
    pass
import copy
import importlib
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) or ".")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

os.environ.setdefault("MOCK", "1")
os.environ.setdefault("MOCK_ASR", "1")
os.environ.setdefault("MOCK_LLM", "1")
os.environ.setdefault("MOCK_TTS", "1")

import rules_config as rc    # noqa: E402
import engine                # noqa: E402
import night_script as ns    # noqa: E402
import steps                 # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  OK   " if ok else "  FAIL ") + name
          + (f"  <- {detail}" if detail and not ok else ""))


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="wwcfg_")
    tmp = os.path.join(tmpdir, "game_config.json")
    base = copy.deepcopy(rc.get())

    # ---- ① 默认配置：与旧行为一致 -------------------------------------
    check("默认配置加载无错误", rc.config_error() is None, str(rc.config_error()))
    check("内置角色齐全",
          set(rc.role_ids()) == {"wolf", "villager", "seer", "witch",
                                "hunter", "guard", "idiot"},
          str(rc.role_ids()))
    six = engine.make_board(1, 5)
    check("6 人局板子与旧公式一致（2 狼 + 女巫 + 预言家 + 2 民）",
          [r.value for r in six.roles] ==
          ["wolf", "wolf", "witch", "seer", "villager", "villager"],
          str([r.value for r in six.roles]))
    check("默认夜间顺序 = 配置 order",
          [n["id"] for n in ns.NIGHT_NODES] == rc.night()["order"],
          str([n["id"] for n in ns.NIGHT_NODES]))

    # ---- ② 新增角色：狼女（mechanics=wolf），只改配置 -------------------
    cfg = copy.deepcopy(base)
    cfg["roles"]["wolfgirl"] = {"label": "狼女", "short": "狼女",
                                "side": "wolf", "god": False,
                                "mechanics": "wolf"}
    cfg["board"]["presets"]["6"] = ["wolf", "wolfgirl", "witch", "seer",
                                    "villager", "villager"]
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.environ["GAME_CONFIG"] = tmp
    rc.reload()

    wg = engine.Role("wolfgirl")
    check("新角色可由 Role 动态得到", wg.value == "wolfgirl", str(wg))
    check("狼女按配置算狼阵营", wg.is_wolf and not wg.is_god, repr(wg))
    check("狼女复用狼的机制", wg.mech == "wolf", wg.mech)
    six2 = engine.make_board(1, 5)
    check("6 人预设里出现狼女（板子可配置）",
          [r.value for r in six2.roles].count("wolfgirl") == 1,
          str([r.value for r in six2.roles]))
    check("狼女计入狼数", sum(1 for r in six2.roles if r.is_wolf) == 2,
          str([r.value for r in six2.roles]))
    check("板子里有狼女 ⇒ 狼刀节点照样生成（mechanics 过滤）",
          "wolf" in [n["id"] for n in ns.build(
              {r.value for r in six2.roles}, 1)],
          str([n["id"] for n in ns.build({r.value for r in six2.roles}, 1)]))
    game2 = engine.Game(six2, ["ai"] * 6, seed=3)
    game2.start()
    wg_seat = next(p.seat for p in game2.players if p.role.value == "wolfgirl")
    check("狼女在夜里真的拿到狼刀动作（复用狼机制）",
          "kill" in game2.actions_for(wg_seat),
          str(game2.actions_for(wg_seat)))

    # ---- ③ 改夜间顺序 / 窗口：只改配置 ---------------------------------
    cfg["night"]["order"] = ["open", "wolf", "guard", "witch_heal",
                             "witch_poison", "seer", "seer_result",
                             "seer_close", "dawn"]
    cfg["night"]["nodes"]["guard"]["window"] = 22
    cfg["night"]["nodes"]["guard"]["say"] = "守卫请睁眼（自定义）"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    rc.reload()
    importlib.reload(ns)
    importlib.reload(steps)
    check("改 order 后节点顺序立即变化（狼在守卫前）",
          [n["id"] for n in ns.NIGHT_NODES][:3] ==
          ["open", "wolf", "guard"],
          str([n["id"] for n in ns.NIGHT_NODES]))
    check("AI 步骤顺序跟着 night.order 走（不用再单独调 steps）",
          steps.night_step_names()[:2] == ("wolf", "guard"),
          str(steps.night_step_names()))
    check("改窗口立即生效（守卫 22 秒）",
          ns.window_of("guard") == 22, str(ns.window_of("guard")))
    check("改台词立即生效",
          ns._BY_ID["guard"]["say"] == "守卫请睁眼（自定义）",
          ns._BY_ID["guard"]["say"])

    # ---- ④ 配置写坏：回落默认值，不让服务起不来 ------------------------
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("{这个不是 JSON")
    rc.reload()
    check("配置写坏时有明确错误", rc.config_error() is not None)
    check("配置写坏时仍用内置默认值", rc.role_label("wolf") == "狼人",
          rc.role_label("wolf"))
    check("配置写坏时板子仍可生成", len(engine.make_board(1, 5).roles) == 6)

    # 还原现场
    os.environ.pop("GAME_CONFIG", None)
    rc.reload()
    importlib.reload(ns)
    importlib.reload(steps)
    shutil.rmtree(tmpdir, ignore_errors=True)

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
