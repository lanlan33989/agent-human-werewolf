# -*- coding: utf-8 -*-
"""夜间剧本表（2026-10-07 用户定稿）：播报为节拍器的夜推进。

设计要点（用户逐条拍板，勿改）：
  · 夜 = 固定节点流水线：节点 = 播报句 + 倒计时窗口 + 收割点；**闭眼句在窗口后**。
  · 窗口固定（神职 15s / 狼刀 20s），**玩家不可加速、读秒不可跳过**。
  · 节点间隔（定稿逐字）：
      【播报】XX请睁眼 →（念完 +2 秒）开始倒计时 →（窗口结束的**同时**）面板消失
      + **同时【播报】XX请闭眼** → 播报最后一个字之后等待 3 秒 → 下一个节点的开眼句。
    所以本表的间隔分两个方向：
      `gap`       = 这句**开眼句**之后的留白 —— 窗口结束后紧接着的那句**闭眼句**是
                    "同时"念的 ⇒ 默认 **0**（不是 3！第三期改的，见 §10.7）。
      `close_gap` = **闭眼句**之后的留白 ⇒ 默认 `GAP`(=3)，下一个节点才开。
      `open`/`dawn` 两个节点由引擎自己的公共播报承担（`SKIP_IN_ANNOUNCE`），
      它们那一行的留白由引擎发给 timeline 的 `delay`（= `speech_io.NIGHT_GAP`）负责。
  · 节点只按**初始板子**过滤（板子公开，去掉没有的角色节点不泄露）；
    **绝不因"药已用 / 角色已死"跳过节点** —— 固定节拍本身防泄露
    （女巫没药也要走满"你要使用毒药吗？"的 15 秒）。
  · AI 决策：节点开始即后台异步发起；到收割点未完成 = 默认放弃并打断，
    **结果直接丢弃**（用户定：LLM 不缓存）。收割点写在节点上、**已被驱动器消费**：
      · `harvest_start`：狼刀节点**开始**时收 [守卫, 狼]；
      · `harvest_end`  ：预言家节点**结束**时收 [女巫, 预言家]。
  · 人类：操作面板与倒计时严格绑定 —— 倒计时归零面板即消失，以消失时状态为准：
      守卫 = 轮盘单选可切可取消；狼刀 = 单选可切可取消 + 空刀（AI 狼无脑跟随，
      不触发 LLM；最终刀口作为私有信息传所有 AI 狼；预留 AI 二次思考接口）；
      女巫 = 解药大按钮 toggle + 毒药轮盘（**两个窗口**：解药 15s → 毒药 15s，
      中间那句"你要使用毒药吗？"是**同时**念的，没有 3 秒留白）；
      预言家 = 轮盘。未操作默认：守卫没守 / 女巫没用 / 预言家没验 / 狼跟随 AI
      （全空则空刀）。
  · 投票：最后发言结束即触发 AI 并发投票；人类轮流上机，轮盘 + 「OK / 弃票」
    （点击即锁定并切到下一人类）；AI 未投者等 5s（`AI_VOTE_GRACE`），仍没投视为弃票。
    ⚠️ 投票**没有**夜间窗口/闭眼句（定稿只给了 5s 兜底）。
  · 遗言（被票出/被枪/夜刀）：**接口占位，先不做**（见 on_executed 空钩子）。

接线（2026-10-07 第二期「异步化」+ 第三期「窗口节拍」）：
  · 节点时钟：`night_driver._night_clock()` 按本表**增量**补播 ——
    节点开始播 open 句、窗口结束播 close 句（不再入夜时一次发完）。
  · 窗口秒数**只认这张表**（`window_of` / `window_for_acts`）；
    `night_driver.NIGHT_ACT_WINDOW` 已删除（两份数字必然漂移）。
  · 前端门控认**节点 id**（timeline 条目与 pending_seats 都带 `node`），
    不再靠"念到第几句"（`nightStageIdx` 那套降级为老局兜底）。
  · 测试钩子：`set_win_scale(x)` 按比例缩短窗口（`_smoke-*` 用；生产恒 1.0）。
"""
import os
from typing import Dict, List, Optional

import rules_config as _rc

# ---------------------------------------------------------------- 时长（秒）
# ★ 2026-12-05：夜间顺序 / 台词 / 窗口全部搬进 game_config.json（rules_config 读）。
#   下面的常量与 NIGHT_NODES 都是**从配置生成**的，外部 import 名不变。
_NIGHT = _rc.night()
_NODES_CFG: Dict[str, Dict] = _NIGHT.get("nodes") or {}

WIN_GUARD = int((_NODES_CFG.get("guard") or {}).get("window", 15) or 15)
WIN_WOLF = int((_NODES_CFG.get("wolf") or {}).get("window", 20) or 20)
WIN_GOD = int((_NODES_CFG.get("seer") or {}).get("window", 15) or 15)
AI_VOTE_GRACE = 5       # AI 投票兜底（投票不在夜间剧本里，固定 5 秒）
GAP = int(_NIGHT.get("gap", 3))

# ★ 狼刀窗口按**人数**定（2026-10-28 用户定）：
#     6 人局 30 秒 / 9 人局 60 秒 / 12 人局 90 秒。
#   为什么必须长：窗口太短时，狼队"睁眼→闭眼"之间几乎没有停留，
#   只要狼全是 AI，桌上光凭这个节奏就能断定"狼队没人" —— 这是结构性泄露。
#   窗口拉长之后，人类狼有充分时间改刀，AI 狼也照常在这段时间里协商。
#   窗口**结束的那一刻**才结算，以当时的点子为准（见 engine.settle_wolf_window）。
_WOLF_NODE = _NODES_CFG.get("wolf") or {}
WOLF_WIN_BY_SIZE = {int(k): int(v) for k, v in
                    (_WOLF_NODE.get("window_by_size")
                     or _NIGHT.get("wolf_window_by_size")
                     or {6: 30, 9: 60, 12: 90}).items()}
WOLF_WIN_DEFAULT = int(_NIGHT.get("wolf_window_default", 60))
WOLF_LAST_CALL = int(_NIGHT.get("wolf_last_call", 15))
WOLF_LAST_CALL_SAY = str(_NIGHT.get("wolf_last_call_say", "还剩15秒"))


def wolf_window(size: Optional[int]) -> int:
    """狼刀窗口（秒）：6→30 / 9→60 / 12→90；表外人数按最近的档位取。

    取"最近档"而不是"默认 60"，是为了让 8 人、10 人、11 人这类自定义局
    不会出现"10 人局只给 30 秒"这种明显偏短的窗口。
    """
    if size in WOLF_WIN_BY_SIZE:
        return WOLF_WIN_BY_SIZE[size]
    if not size:
        return WOLF_WIN_DEFAULT
    return WOLF_WIN_BY_SIZE[min(WOLF_WIN_BY_SIZE,
                                key=lambda k: (abs(k - size), k))]


def wolf_has_last_call(size: Optional[int]) -> bool:
    """这个人数下，狼刀窗口够不够长到能喊一句「还剩15秒」。

    ⚠️ 判据必须用**原始秒数**（不是 `_WIN_SCALE` 缩放后的）—— 测试把窗口
    缩到 1.5 秒时，这句仍然应该出现在"剩 15 秒"对应的**相对位置**上，
    而不是因为 1.5 < 15 就整个消失。
    """
    return wolf_window(size) > WOLF_LAST_CALL


def wolf_last_call_offset(size: Optional[int]) -> float:
    """「还剩15秒」这句在窗口开始后多少秒发出（已按 `_WIN_SCALE` 缩放）。"""
    return _scaled(WOLF_LAST_CALL)

# 测试钩子（**只在测试里调**）：0.05 ⇒ 15s→0.75s。生产恒 1.0。
# 为什么要有它：窗口是真·墙上时间，不缩短短跑不进 CI（一夜四段 = 65 秒）。
_WIN_SCALE: List[float] = [float(os.environ.get("NIGHT_WIN_SCALE", "1"))]


def set_win_scale(x: float) -> None:
    """测试钩子：按比例缩短窗口（`_smoke-*` 在 import server 之前调）。"""
    _WIN_SCALE[0] = float(x)


def win_scale() -> float:
    return _WIN_SCALE[0]


def _scaled(sec: Optional[float]) -> float:
    if not sec:
        return 0.0
    return float(sec) * _WIN_SCALE[0]


# 这两个节点的播报**不由节点时钟发**：
# "天黑请闭眼" 由引擎 _open_night 的公共播报承担，"天亮" 由 open_discuss 承担。
# 哪些节点跳过由配置的 `skip_in_announce` 决定（见 game_config.json）。
SKIP_IN_ANNOUNCE = tuple(
    nid for nid in (_NIGHT.get("order") or [])
    if (_NODES_CFG.get(nid) or {}).get("skip_in_announce"))
# 第三期之后**没有**"延后补播"的节点了 —— 预言家结果/闭眼就是两个普通节点，
# 由节点时钟在窗口结束时按顺序发。旧名字保留（空元组）防老 import 炸。
DEFERRED: tuple = ()


def _node_from_cfg(nid: str, cfg: Dict) -> Dict:
    """配置节点 → 运行时节点（字段名与旧 `node()` 产物保持兼容）。"""
    role = cfg.get("role")
    roles = tuple(cfg.get("roles") or ((role,) if role else ()))
    action = cfg.get("action")
    # JSON 的键都是字符串：窗口人数表统一成 int 键（否则人数比较会 TypeError）。
    wbs = cfg.get("window_by_size")
    wbs = {int(k): int(v) for k, v in wbs.items()} if wbs else None
    # stage = 前端夜间门控用的角色键：有动作的节点归它的角色（女巫两问都归
    # "witch"），纯播报节点归节点 id（seer_result / seer_close / open / dawn）。
    stage = cfg.get("stage") or (role if action else nid)
    return dict(
        id=nid,
        say=str(cfg.get("say") or ""),
        win=cfg.get("window", 0),
        window=cfg.get("window", 0),
        window_by_size=wbs,
        gap=cfg.get("gap", 0),
        close=cfg.get("close"),
        close_gap=cfg.get("close_gap", GAP),
        panel=cfg.get("panel"),
        harvest_start=tuple(cfg.get("harvest_start") or ()),
        harvest_end=tuple(cfg.get("harvest_end") or ()),
        roles=roles,
        role=role,
        action=action,
        step=cfg.get("step"),
        stage=stage,
        default=cfg.get("default"),
        accept_noop=bool(cfg.get("accept_noop")),
        skip_in_announce=bool(cfg.get("skip_in_announce")),
    )


# 夜剧本。build() 按板子过滤 roles；**顺序就是播报顺序**（配置的 night.order）。
NIGHT_NODES: List[Dict] = [
    _node_from_cfg(nid, _NODES_CFG[nid])
    for nid in (_NIGHT.get("order") or [])
    if nid in _NODES_CFG
]

_BY_ID: Dict[str, Dict] = {nd["id"]: nd for nd in NIGHT_NODES}
# 节点 → 前端夜间门控用的 stage（= engine.Role 的 value / 节点 id）。
STAGE: Dict[str, str] = {nd["id"]: nd["stage"] for nd in NIGHT_NODES}
# 动作 → 节点（**窗口/门控都按节点查**，绝不再立第二份数字或第二份映射）。
# "confirm" 不是独立动作（它是狼刀的锁定键），"pass" 是放弃 —— 都不带节点。
ACT_NODE: Dict[str, str] = {nd["action"]: nd["id"]
                            for nd in NIGHT_NODES if nd.get("action")}
_NODE_ACTS: Dict[str, tuple] = {}
for _act, _nid in ACT_NODE.items():
    _NODE_ACTS[_nid] = tuple(_NODE_ACTS.get(_nid, ())) + (_act,)


def stage_of(node_id: str) -> Optional[str]:
    return STAGE.get(node_id)


def action_of(node_id: Optional[str]) -> Optional[str]:
    """节点对应的动作（kill/heal/...；纯播报节点 = None）。"""
    nd = _BY_ID.get(node_id or "")
    return nd.get("action") if nd else None


def build(roles_present: set, round_no: int) -> List[Dict]:
    """按本局板子生成实际节点表。roles_present = 引擎 Role.value 的集合。

    只按板子过滤（公开信息）；药/死状态不影响节点存在。
    2026-12-05：同时认 `mechanics` —— 配置里的新角色（如狼女）复用狼的节点时，
    只要她的 mechanics=wolf，板子里有她就保留狼刀节点。
    """
    present = set(roles_present or ())
    present |= {_rc.role_mech(r) for r in list(present)}
    out: List[Dict] = []
    for nd in NIGHT_NODES:
        if nd["roles"]:
            need = set(nd["roles"])
            need |= {_rc.role_mech(r) for r in nd["roles"]}
            if not need & present:
                continue
        d = dict(nd)
        d["say"] = d["say"].replace("{n}", str(round_no))
        out.append(d)
    return out


def acts_of(node_id: str) -> tuple:
    """这个节点涵盖哪些人类动作（空 = 纯播报节点，没有面板/窗口）。"""
    return _NODE_ACTS.get(node_id, ())


def default_of(node_id: Optional[str]) -> Optional[str]:
    """到点没人操作时注入什么（**表说了算**，2026-10-08 表化①）。
    语义见 `node()` 的 `default` 说明。查不到（猎人开枪等不在剧本里的）= 'pass'。"""
    nd = _BY_ID.get(node_id or "")
    return nd.get("default") if nd else "pass"


def accepts_noop(node_id: Optional[str]) -> bool:
    """noop 占位待办（女巫"药已用"防泄露）算不算这个节点的人类。"""
    nd = _BY_ID.get(node_id or "")
    return bool(nd and nd.get("accept_noop"))


def node_for_acts(acts) -> Optional[str]:
    """这组待办属于哪个节点（按剧本顺序取第一个命中的）。
    女巫：还没答解药 ⇒ `[heal,…]` ⇒ witch_heal；答完 ⇒ `[poison,…]` ⇒ witch_poison。
    认不出（`pass`/`shoot`/空）⇒ None。"""
    s = set(acts or ())
    if not s:
        return None
    for nd in NIGHT_NODES:
        if s & set(_NODE_ACTS.get(nd["id"], ())):
            return nd["id"]
    return None


def _nearest_window(by_size: Dict[int, int], size: int) -> int:
    """按最近的档位取窗口（8/10/11 人这类自定义局别掉进偏短的档）。"""
    if size in by_size:
        return by_size[size]
    return by_size[min(by_size, key=lambda k: (abs(k - size), k))]


def window_of(node_id: Optional[str], size: Optional[int] = None) -> float:
    """节点的倒计时窗口（秒，已按 `_WIN_SCALE` 缩放）。

    节点配了 `window_by_size`（狼刀就是这种）⇒ 按人数现算（6/9/12 人 =
    30/60/90 秒）；`size` 传 None 时退回节点自己的 `window` 兜底值。
    查不到节点的 = 神职档 15s。
    """
    nd = _BY_ID.get(node_id or "")
    if nd is None:
        return _scaled(WIN_GOD)
    by_size = nd.get("window_by_size")
    if by_size:
        return _scaled(_nearest_window(by_size, size) if size
                       else nd.get("window", WIN_WOLF))
    return _scaled(nd.get("window", 0))


def window_for_acts(acts, size: Optional[int] = None) -> float:
    """一组待办的窗口 —— 按它所属的节点查（**唯一的窗口来源**）。"""
    return window_of(node_for_acts(acts), size)


def window_for_act(act: Optional[str], size: Optional[int] = None) -> float:
    """单个动作的窗口（AI 预跑的上限用它；狼刀按人数算）。"""
    return window_of(ACT_NODE.get(act or ""), size)


def on_executed(kind: str, ctx: dict) -> None:
    """遗言钩子（占位，2026-10-07 用户定：先不做）。
    kind ∈ {'voted_out', 'shot', 'night_killed'}；ctx 带座位/死因/轮次。
    以后做遗言时在这里接入播报与发言流程。"""
    return None
