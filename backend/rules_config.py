# -*- coding: utf-8 -*-
"""规则配置加载器（2026-12-05 用户定：夜间顺序 / 角色清单从代码搬进配置）。

## 为什么

原来「每晚谁先睁眼」写死在 `night_script.NIGHT_NODES`（一张 Python 列表里逐行
`node(...)`），角色清单写死在 `engine.Role` 枚举 + `GOD_ORDER` + `make_board`
的公式里。加一个角色 / 调一次顺序都要改代码、改测试、重新发版；用户想自己调
规则更是无从下手。

现在：

    backend/game_config.json   ← 唯一真相（角色清单 / 板子预设 / 夜间顺序 / 窗口）

改完重启服务生效。加载失败**不会把游戏打不开**：打一条警告，用内置默认值继续跑
（默认值与旧行为一字不差）。

## 三个概念

· `roles`    角色清单。`side` 决定阵营（wolf/good）、`god` 决定是不是神职、
             `mechanics` 决定它复用哪套已有技能（默认 = 角色 id）。
             例：新增「狼女」= `"wolfgirl": {"label":"狼女","short":"狼女",
             "side":"wolf","god":false,"mechanics":"wolf"}`，再把它加进某个
             板子预设；她就按狼的机制参与刀人 / 胜负计算，**不用改代码**。
· `board`    人数 → 角色清单。`presets` 精确指定（长度 = 人数）；没给预设的
             人数按 `wolf_ratio` / `god_order` / `神数 = 狼数` 现算（旧公式）。
· `night`    夜间顺序与节点。`order` 就是**睁眼顺序**（前端/步骤表都认它）；
             `nodes` 里每个节点 = 一句播报 + 一个窗口 + 可选动作。
             加节点 = 在 `nodes` 加一条 + 在 `order` 里排位置；前端不用改。

## 兼容

· `engine.Role` 仍是 `str` 子类，`.value` / `Role.WITCH` 等写法不变；
  配置里的新角色通过 `Role("wolfgirl")` 动态得到。
· 所有旧常量（`WIN_*` / `GAP` / `STAGE` / `ACT_NODE` / `NIGHT_NODES`）由本配置
  生成，外部 import 不变。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

# 内置兜底：与 2026-12-05 之前的写死行为逐字一致。
# 只在配置文件缺失/损坏时使用；正常情况下以 game_config.json 为准。
_DEFAULT: Dict[str, Any] = {
    "version": 1,
    "roles": {
        "wolf": {"label": "狼人", "short": "狼", "side": "wolf", "god": False,
                 "mechanics": "wolf"},
        "villager": {"label": "村民", "short": "民", "side": "good", "god": False,
                     "mechanics": "villager"},
        "seer": {"label": "预言家", "short": "预", "side": "good", "god": True,
                 "mechanics": "seer"},
        "witch": {"label": "女巫", "short": "巫", "side": "good", "god": True,
                  "mechanics": "witch"},
        "hunter": {"label": "猎人", "short": "猎", "side": "good", "god": True,
                   "mechanics": "hunter"},
        "guard": {"label": "守卫", "short": "守", "side": "good", "god": True,
                  "mechanics": "guard"},
        "idiot": {"label": "白痴", "short": "白", "side": "good", "god": True,
                  "mechanics": "idiot"},
    },
    "board": {
        "wolf_ratio": 0.34,
        "wolf": "wolf",
        "god_order": ["witch", "seer", "hunter", "guard", "idiot"],
        "villager": "villager",
        "min_total": 4,
        "side_wipe_min_total": 9,
        "presets": {
            "4": ["wolf", "witch", "villager", "villager"],
            "6": ["wolf", "wolf", "witch", "seer", "villager", "villager"],
            "9": ["wolf", "wolf", "wolf", "witch", "seer", "hunter",
                  "villager", "villager", "villager"],
            "12": ["wolf", "wolf", "wolf", "wolf", "witch", "seer", "hunter",
                   "guard", "villager", "villager", "villager", "villager"],
            "15": ["wolf", "wolf", "wolf", "wolf", "wolf", "witch", "seer",
                   "hunter", "guard", "idiot", "villager", "villager",
                   "villager", "villager", "villager"],
        },
    },
    "night": {
        "gap": 3,
        "wolf_window_default": 60,
        "wolf_last_call": 15,
        "wolf_last_call_say": "还剩15秒",
        "order": ["open", "guard", "wolf", "witch_heal", "witch_poison", "seer",
                  "seer_result", "seer_close", "dawn"],
        "steps": [
            {"key": "guard", "label": "守卫守人", "mechanics": ["guard"],
             "actions": ["guard"], "ai": "_step_ai_guard"},
            {"key": "wolf", "label": "狼队刀人", "mechanics": ["wolf"],
             "actions": ["kill"], "ai": "_step_ai_wolf"},
            {"key": "witch", "label": "女巫用药", "mechanics": ["witch"],
             "actions": ["heal", "poison"], "ai": "_step_ai_witch"},
            {"key": "seer", "label": "预言家验人", "mechanics": ["seer"],
             "actions": ["investigate"], "ai": "_step_ai_seer"},
        ],
        "nodes": {
            "open": {"say": "第{n}夜，天黑请闭眼", "role": None, "action": None,
                     "step": None, "window": 0, "gap": 3,
                     "skip_in_announce": True},
            "guard": {"say": "守卫请睁眼，请选择今晚你要守护的人", "role": "guard",
                      "action": "guard", "step": "guard", "window": 15,
                      "panel": "pick", "gap": 0, "close": "守卫请闭眼",
                      "close_gap": 3, "default": "pass"},
            "wolf": {"say": "狼人请睁眼，请选择今晚你们要击杀的人", "role": "wolf",
                     "action": "kill", "step": "wolf", "window": 20,
                     "panel": "wolf", "gap": 0, "close": "狼人请闭眼",
                     "close_gap": 3, "default": "follow_kill",
                     "harvest_start": ["guard", "wolf"],
                     "window_by_size": {"6": 30, "9": 60, "12": 90}},
            "witch_heal": {"say": "女巫请睁眼，今晚死的是他，你要救吗？",
                           "role": "witch", "action": "heal", "step": "witch",
                           "window": 15, "panel": "witch_heal", "gap": 0,
                           "default": None, "accept_noop": True},
            "witch_poison": {"say": "你要使用毒药吗？", "role": "witch",
                             "action": "poison", "step": "witch", "window": 15,
                             "panel": "witch_poison", "gap": 0,
                             "close": "女巫请闭眼", "close_gap": 3,
                             "default": "pass", "accept_noop": True},
            "seer": {"say": "预言家请睁眼，请选择今晚你要查验的人",
                     "role": "seer", "action": "investigate", "step": "seer",
                     "window": 15, "panel": "pick", "gap": 0,
                     "default": "pass", "harvest_end": ["witch", "seer"]},
            "seer_result": {"say": "他是这个", "role": "seer", "action": None,
                            "step": None, "window": 0, "panel": "seer_result",
                            "gap": 3},
            "seer_close": {"say": "预言家请闭眼", "role": "seer", "action": None,
                           "step": None, "window": 0, "gap": 3},
            "dawn": {"say": "天亮了，请所有玩家睁眼", "role": None, "action": None,
                     "step": None, "window": 0, "gap": 0,
                     "skip_in_announce": True},
        },
    },
}

BUILTIN_ROLE_IDS = ("wolf", "villager", "seer", "witch", "hunter", "guard", "idiot")

_STATE: Dict[str, Any] = {"cfg": None, "path": None, "error": None}


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    """浅合并：配置里缺的键用默认值补齐（用户只写想改的部分也能跑）。"""
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _validate(cfg: Dict[str, Any]) -> None:
    roles = cfg.get("roles")
    if not isinstance(roles, dict) or not roles:
        raise ValueError("roles 必须是非空对象")
    for rid, meta in roles.items():
        if not isinstance(meta, dict):
            raise ValueError(f"roles.{rid} 必须是对象")
        if meta.get("side") not in ("wolf", "good"):
            raise ValueError(f"roles.{rid}.side 只能是 wolf / good")
        if not isinstance(meta.get("god"), bool):
            raise ValueError(f"roles.{rid}.god 必须是 true/false")
        if not str(meta.get("label") or "").strip():
            raise ValueError(f"roles.{rid}.label 不能为空")
    board = cfg.get("board") or {}
    for key in ("wolf", "villager"):
        rid = board.get(key)
        if rid not in roles:
            raise ValueError(f"board.{key} 里的角色未定义：{rid}")
    if not isinstance(board.get("wolf_ratio", 0.34), (int, float)):
        raise ValueError("board.wolf_ratio 必须是数字")
    for rid in (board.get("god_order") or []):
        if rid not in roles:
            raise ValueError(f"board.god_order 里的角色未定义：{rid}")
    preset = board.get("presets") or {}
    if not isinstance(preset, dict):
        raise ValueError("board.presets 必须是对象（人数 → 角色数组）")
    for n, arr in preset.items():
        try:
            size = int(n)
        except (TypeError, ValueError):
            raise ValueError(f"board.presets 的键必须是人数：{n!r}") from None
        if not isinstance(arr, list) or len(arr) != size:
            raise ValueError(f"board.presets.{n} 必须是长度为 {size} 的角色数组")
        for rid in arr:
            if rid not in roles:
                raise ValueError(f"board.presets.{n} 里的角色未定义：{rid}")
    night = cfg.get("night") or {}
    nodes = night.get("nodes") or {}
    order = night.get("order") or []
    if not isinstance(nodes, dict) or not order:
        raise ValueError("night.nodes / night.order 不能为空")
    steps = night.get("steps") or []
    step_keys = {s.get("key") for s in steps if isinstance(s, dict)}
    if len(step_keys) != len(steps):
        raise ValueError("night.steps 的 key 必须唯一且非空")
    for s in steps:
        if not isinstance(s.get("mechanics"), list) or not s.get("mechanics"):
            raise ValueError(f"night.steps.{s.get('key')}.mechanics 必须是非空数组")
        if s.get("ai") is not None and not isinstance(s.get("ai"), str):
            raise ValueError(f"night.steps.{s.get('key')}.ai 必须是字符串或 null")
    if len(set(order)) != len(order):
        raise ValueError("night.order 里有重复节点")
    for nid in order:
        if nid not in nodes:
            raise ValueError(f"night.order 里的节点未定义：{nid}")
    seen_actions = set()
    for nid, nd in nodes.items():
        if not isinstance(nd, dict):
            raise ValueError(f"night.nodes.{nid} 必须是对象")
        if not str(nd.get("say") or "").strip():
            raise ValueError(f"night.nodes.{nid}.say 不能为空")
        action = nd.get("action")
        if action:
            if action in seen_actions:
                raise ValueError(f"night.nodes 里动作重复：{action}")
            seen_actions.add(action)
        role = nd.get("role")
        if role is not None and role not in roles:
            raise ValueError(f"night.nodes.{nid}.role 未定义：{role}")
        step = nd.get("step")
        if step is not None and step not in step_keys:
            raise ValueError(f"night.nodes.{nid}.step 未在 night.steps 登记：{step}")
        if not isinstance(nd.get("window", 0), (int, float)):
            raise ValueError(f"night.nodes.{nid}.window 必须是数字")
        wbs = nd.get("window_by_size")
        if wbs is not None:
            if not isinstance(wbs, dict):
                raise ValueError(f"night.nodes.{nid}.window_by_size 必须是对象")
            for k, v in wbs.items():
                try:
                    int(k)
                except (TypeError, ValueError):
                    raise ValueError(
                        f"night.nodes.{nid}.window_by_size 的键必须是人数：{k!r}") from None
                if not isinstance(v, (int, float)):
                    raise ValueError(
                        f"night.nodes.{nid}.window_by_size.{k} 必须是数字")


def _load() -> None:
    path = Path(os.environ.get("GAME_CONFIG")
                or (Path(__file__).resolve().parent / "game_config.json"))
    _STATE["path"] = path
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("顶层必须是对象")
        cfg = _merge(_DEFAULT, raw)
        _validate(cfg)
    except Exception as e:                       # noqa: BLE001
        _STATE["cfg"] = _DEFAULT
        _STATE["error"] = f"{type(e).__name__}: {e}"
        print(f"[rules] 配置加载失败（{path}）：{type(e).__name__}: {e}；"
              f"已用内置默认值继续（改好重启即可）", flush=True)
        return
    _STATE["cfg"] = cfg
    _STATE["error"] = None


def reload() -> Dict[str, Any]:
    """重新读配置文件（测试 / 管理端可用）。返回当前生效的配置。"""
    _load()
    return get()


def get() -> Dict[str, Any]:
    if _STATE["cfg"] is None:
        _load()
    return _STATE["cfg"]


def config_error() -> Optional[str]:
    get()
    return _STATE["error"]


def role_ids() -> List[str]:
    return list(get()["roles"].keys())


def all_role_ids() -> List[str]:
    """内置 + 配置里新增（Role 动态成员用）。"""
    out = list(BUILTIN_ROLE_IDS)
    for rid in role_ids():
        if rid not in out:
            out.append(rid)
    return out


def role_meta(rid: str) -> Dict[str, Any]:
    meta = (get().get("roles") or {}).get(rid)
    if meta is None:
        # 内置角色被用户从 roles 删掉时也要能跑（代码里还引用着 Role.WITCH）。
        meta = _DEFAULT["roles"].get(rid) or {}
    return meta


def role_label(rid: str) -> str:
    return str(role_meta(rid).get("label") or rid)


def role_short(rid: str) -> str:
    return str(role_meta(rid).get("short") or role_label(rid)[:1])


def role_side(rid: str) -> str:
    return str(role_meta(rid).get("side") or "good")


def role_is_god(rid: str) -> bool:
    return bool(role_meta(rid).get("god"))


def role_mech(rid: str) -> str:
    return str(role_meta(rid).get("mechanics") or rid)


def board() -> Dict[str, Any]:
    return get().get("board") or {}


def night() -> Dict[str, Any]:
    return get().get("night") or {}


def god_order() -> List[str]:
    return list(board().get("god_order") or [])


def preset_for(total: int) -> Optional[List[str]]:
    presets = board().get("presets") or {}
    arr = presets.get(str(int(total)))
    return list(arr) if arr else None
