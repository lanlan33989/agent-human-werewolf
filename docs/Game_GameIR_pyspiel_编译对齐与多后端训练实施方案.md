# Game → GameIR → pyspiel.State：无损规则对齐、模块化扩展与多训练后端实施方案

> 版本：v1.0（2026-11-14）  
> 对象：`lanlan33989/agent-human-werewolf` 的现有 `main` 项目  
> 核心要求：**不重写狼人杀规则；保持原 `engine.Game` 为唯一规则权威；增加编译/校验层，支持 Native RL、OpenSpiel 与后续 PettingZoo；用已有四人 MVP 做最小训练实验。**  
> 实施状态：附带一个可执行 **GameIR 契约编译/路由原型**、Native REINFORCE 训练程序及 OpenSpiel 适配器；本次执行环境**未安装真正 `pyspiel`，也未获得原项目 `engine.py` 的可执行本地副本**。所附数值来自**测试替身游戏**，不能当作生产版的策略性能。

---

## 0. 结论与交付边界

正确的工程目标不是把 Python `Game` 源码静态转换成官方 `social_deduction.cc`，更不是克隆官方简化狼人杀的规则。应实现：

```text
原游戏配置 + 当前 engine.Game + 纯规则调度器
                       │
                       ▼
         GameIR Compiler（校验 + 注册 + 组装）
                       │
                       ▼
       GameIR（规则引用、动作注册、事件模式、阶段图）
                       │
            ┌──────────┼───────────┐
            ▼          ▼           ▼
        Native RL   OpenSpiel   PettingZoo
        PyTorch     pyspiel     MARL API
            │          │           │
            └────── Policy/Belief/Value ──────┘
                           │
                可选 LLM Encoder/Decoder
```

**最重要的实施约束**：

1. `engine.Game` 的实际投票、药剂、狼刀、验人、开枪、死亡、复投、胜负计算只保留一份。适配器不再写这些游戏规则。
2. `GameIR` 是一种**声明式、可验证的过程式扩展博弈描述**：它保存规范、状态/动作接口、阶段图、可见性策略以及调用原规则的注册方法。不是自动反编译任意 Python 的魔法工具。
3. “无损”要分层验证：规则转移及信息权限可以严格对齐；若自由语言被限制为少数枚举发言动作，则策略空间已经改变，不能宣称整个自然语言游戏完全等价。
4. 编译器、训练算法**不能依赖任何具体职业名称**；职业差异通过游戏插件注册。需要新规则时只改对应游戏插件；不是只改 YAML 就会自动产生任意新技能。
5. 原 Web/ASR/TTS/LLM 服务保留，并在适配完成后改为走同一个纯逻辑调度器，而非另起一套规则。

## 1. 现有代码的对齐清单（已通过连接的 GitHub 仓库核查）

| 文件/方法 | 现状 | 目标变更 | 严禁重复实现 |
|---|---|---|---|
| `engine.py::Game` | 真正的规则核心、角色和状态 | 增加 `legal_commands / apply_command / snapshot / restore / emit_event` | `cast_vote`、`resolve_vote`、`resolve_night`、`check_winner` |
| `engine.py::get_view_for(seat)` | 根据玩家返回角色/私有记录和公开状态 | 拆分纯 `observe(seat)` 与外部 UI 表示；建立可见事件序列 | 私有身份和技能访问规则 |
| `engine.py::actions_for(seat)` | 主要返回 `vote/kill/speak` 等**动作类型** | 改为唯一完整合法命令（含参数/目标）；修正原核心内部的最终权限校验 | 第二套合法动作判据 |
| `steps.py::NIGHT_STEPS / PHASE_STEPS` | 夜间步骤及总相位列表 | 转为可注册的逻辑节点与依赖关系 | 阶段规则二次维护 |
| `night_script.py::NIGHT_NODES` | 节点、面板、文案、倒计时、超时默认动作混合 | 提取逻辑节点 `id/role/acts/settle/default`，将播报时间留给 UI | 夜间窗口结算的第二套算法 |
| `night_driver.py::_nn_open/_nn_close` | 处理计时与调用 `settle_*` | 纯 `PhaseScheduler` 执行结算；Web Driver 只处理开关窗与计时 | 两种不同的角色结算逻辑 |
| `game_api.py::Session` | Web 会话、锁、时间与 Agent | 保留 HTTP 层，调用纯逻辑 Core；不进入搜索 `clone()` | HTTP 状态机替代游戏规则 |
| `game_api.py::_act_locked` | 通过 action 字符串分派到游戏方法 | 将动作分派合并到 `Game.apply_command()`，供 Web/Spiel 同用 | 两套 dispatch |
| `run_archive.py` | 模型调用与对局日志 | 继续存档，增加游戏版本/随机事件/动作 ID/信息可见性版本 | 用战报逆推游戏真实状态 |

**已识别的高风险点**：

- `Game.__init__()` 当前通过 `random.Random(seed).shuffle(roles)` 分配身份；`_day_speech_plan()` 随机起点与方向；狼刀争议和平票也可能触发 `rng.choice()`。这些若要用于完整 OpenSpiel 树搜索，必须显式抽出 Chance 事件，不能仅设置 seed 后让随机数在核心内部暗中跳变。
- 狼刀结算存在“真人狼优先”的行为。若竞技模式取消它，这属于**新 ruleset**，不是对旧模式的无损编译。旧模式仍要保持原语义，竞技模式另设规则版本。
- `game_api.py::_act_locked()` 中动作校验依赖外部会话。`cast_vote()` 部分资格控制由调用方保证；建议补一个原核心唯一的合法命令验证入口，防止 Search/Script 直接调用时绕过规则。
- 原项目夜间动作支持**反复改点、确认、窗口关闭才结算**。一次性选择若取代这些行为，将损失时间窗口内的策略机会；必须区分“等价交互模式”和“压缩训练模式”。
- 已知 `GET /api/game/{gid}/seat/{seat}` 和 `/act` 的路由级座位认证需要强化，局中 `scoreboard` 存在全知统计暴露风险；匿名赛事必须以服务端能力令牌保障访问，而不是只依靠 `pyspiel.Observer`。

## 2. 数据模型：GameIR 的最小可扩展定义

建议把规范与运行时分开：`GameSpec` 是不可变游戏元信息；`GameIR` 是已编译、已校验的规则接口注册表；`IRState` 是某局的可复制运行状态。

```python
from dataclasses import dataclass
from typing import Any, Protocol, Literal

@dataclass(frozen=True)
class GameSpec:
    game_id: str
    ruleset_id: str
    rules_hash: str
    players: int
    max_rounds: int
    max_game_actions: int
    communication_mode: Literal['symbolic', 'natural_language']
    action_schema_version: int
    event_schema_version: int

@dataclass(frozen=True)
class GameCommand:
    actor: int
    kind: str
    target: int | None = None
    payload: tuple = ()     # 参数化行动：查两人、选装备等

@dataclass(frozen=True)
class GameEvent:
    event_id: str
    round: int
    phase: str
    kind: str
    payload: dict[str, Any]
    audience: Literal['public', 'actor', 'team', 'referee']
    recipients: tuple[int, ...] = ()

class PureGameCore(Protocol):
    def snapshot(self) -> bytes: ...
    def restore(self, data: bytes) -> None: ...
    def legal_commands(self, player: int) -> tuple[GameCommand, ...]: ...
    def apply_command(self, command: GameCommand) -> tuple[GameEvent, ...]: ...
    def apply_chance(self, chance_id: int) -> tuple[GameEvent, ...]: ...
    def chance_outcomes(self) -> tuple[tuple[int, float], ...]: ...
    def current_node(self) -> 'DecisionNode': ...
    def is_terminal(self) -> bool: ...
    def returns(self) -> tuple[float, ...]: ...
    def observe(self, player: int) -> 'PlayerView': ...
    def information_state(self, player: int) -> 'PlayerHistory': ...
```

### GameIR 不等于第二套规则引擎

例如 `GameCommand(kind='vote',actor=1,target=4)` 的唯一路径应是：

```text
OpenSpiel Action 37
  → ActionCodec.decode(37) → GameCommand('vote', seat=1, target=4)
  → PureGameCore.apply_command(command)
  → 复用 Game.cast_vote(1,4)
  → Game 更新 votes
  → 生成「仅本人可见的投票确认」事件
  → 全员完成投票后复用 Game.resolve_vote()
  → 生成公开票型、放逐事件
```

OpenSpiel 只负责整数动作及状态图，**绝不自行累加票数或计算淘汰**。

### 状态划分：`Authoritative / Visible / Feature`

- **Authoritative State**：实际角色、真实资源、狼刀点子、尚未结算的选票、随机状态；仅裁判核心可读。
- **Player Observation**：该玩家依法可见的最新状态。含本人身份、狼队友/验人/药剂等合法私有数据，和已公布的投票/发言。
- **Perfect-recall Information State**：该玩家此前看到的每条相关事件、本人动作、当时公开的历史顺序。可序列化为完整事件历史，用于抽象博弈算法。
- **Neural Features**：`GameObserver + LanguageEmbedding + Memory`，允许压缩；**不是**完整信息集的无损表示。

信息可见性属于 **EventSpec**，不能仅靠 LLM prompt 的“不要泄密”约束。

## 3. 规则阶段编译：从已有表驱动逻辑中提取阶段图

阶段数据建议如下；真实技能执行由 Core 完成：

```python
@dataclass(frozen=True)
class PhaseSpec:
    id: str
    after: tuple[str, ...]
    requires_role: str | None = None
    actor_selector: str = ''    # 受信任的函数注册名
    legal_action_selector: str = ''
    settle_handler: str = ''
    next_selector: str = ''
    timeout_policy: str | None = None
```

以现有顺序为准，示意图：

```mermaid
flowchart TD
    A[ROLE_DEAL: Chance] --> B[START_NIGHT]
    B --> C{存在守卫?}
    C -->|是| D[GUARD_SELECT]
    C -->|否| E[WOLF_PROPOSE/CONFIRM]
    D --> E
    E --> F[SETTLE_WOLF]
    F --> G{存在女巫?}
    G -->|是| H[WITCH_HEAL]
    H --> I[WITCH_POISON]
    G -->|否| J{存在预言家?}
    I --> J
    J -->|是| K[SEER_SELECT/CONFIRM]
    J -->|否| L[RESOLVE_NIGHT]
    K --> L
    L --> M{猎人开枪?}
    M -->|是| N[HUNTER_SHOOT]
    M -->|否| O[LASTWORD / DAWN]
    N --> O
    O --> P[DISCUSS / STRUCTURED_SPEECH]
    P --> Q[VOTE_COLLECT hidden]
    Q --> R[RESOLVE_VOTE]
    R --> S{首次平票?}
    S -->|是| T[RUNOFF_SPEECH]
    T --> U[RUNOFF_VOTE]
    U --> V[RESOLVE_RUNOFF]
    S -->|否| W[EXILE / HUNTER / LASTWORD]
    V --> W
    W --> X{TERMINAL?}
    X -->|否| B
    X -->|是| Y[RETURNS]
```

**注意**：图表示逻辑分支，精确次序、遗言条件与复投判据必须从原项目调用方及 `Game` 的结算函数核对，不能凭图自动实现。

编译器的工作清单：

1. 加载 `GameSpec + ModeSpec + RoleSpec + PhaseSpec`；校验角色数量、人数、胜利条件冲突、插件依赖。
2. 注册带名称/版本的 `ActionSpec` 和 `EventSpec`；校验动作 ID 唯一、目标参数与受信任方法匹配。
3. 构造阶段依赖图；检测不可达节点、循环依赖和无终止条件。平票加时应是显式有界循环。
4. 校验 Chance 概率和是否存在策略不可见的隐含随机调用。
5. 计算 `rules_hash`（对实际规则函数版本/插件版本/规则配置共同哈希，不只哈希 YAML）。
6. 产生 `CompiledGame`：包含工厂、调度器、Codec、Observer、奖励接口，可被 Native/OpenSpiel/PettingZoo 包装。
7. 不执行角色技能规则代码生成；技能仍调用注册的 `engine.Game` 方法。

### UI 时间窗口特别处理

分出 `LogicalWindow` 和 `PresentationWindow`：

- `LogicalWindow`：允许哪些玩家提交或修改决定、何时锁定与执行 `settle_*`。
- `PresentationWindow`：音频何时读完、屏幕倒计时、客户端已播放游标等。

若计时策略、先后手或撤回本身会影响信息/行动机会，则必须在逻辑规则中建模为离散决策（如 `EDIT/LOCK/TIMEOUT`）或定义正式的时间协议。否则“只保留最终一次投票”应标记为**压缩的研究 ruleset**，不可声称与真人原规则严格等价。

## 4. 新角色、新模式如何扩展而不改编译器

建议游戏插件提供有限且稳定的扩展点：

```python
class RolePlugin(Protocol):
    id: str
    team: str
    def phases(self) -> tuple[PhaseSpec, ...]: ...
    def actions(self) -> tuple['ActionSpec', ...]: ...
    def private_view(self, core, seat: int) -> dict: ...
    def validate(self, mode) -> None: ...

class ModePlugin(Protocol):
    id: str
    def role_counts(self) -> dict[str, int]: ...
    def rules(self) -> dict: ...
    def phase_overrides(self) -> tuple[PhaseSpec, ...]: ...
    def reward_scheme(self) -> 'RewardSpec': ...
```

例如加入 `Detective`：`RolePlugin` 注册 `INVESTIGATE_PAIR(a,b)`、对应夜间节点、结果私有事件 `detective_result`，并调用原 `Game` 新增的一次技能实现。编译器自动看到动作类型和阶段，但**不会试图推导技能细节**。

为保证可迁移性：

- GameIR 不导入狼人杀职业 Enum；只保存字符串 ID、引用和中立接口。
- `GameType` 的 `dynamics/chance_mode/information/utility` 对编译后固定规则集确定。若模式改变顺序/同时行动性质，需要产生新 GameType/注册名。
- `num_distinct_actions` 是**游戏实例的有限动作词汇大小**；带目标的动作编码为整数 ID；新角色/人数可能需要重新注册一个有更大词汇空间的 game variant。
- 所有训练产物绑定 `rules_hash / action_schema_version / observation_schema_version`，变化时不能盲目加载旧模型。可提供旧策略 action ID 映射及嵌入层迁移工具，但必须验证。
- 新游戏（Avalon/Coup/Liar's Dice）通过同一 `PureGameCore` 协议注册，不依赖狼人杀代码。

## 5. Chance 节点：不能只用随机种子冒充显式随机

当前真实项目的下列随机来源必须清点并显式化：

| 随机源 | 现有来源 | 处理方案 |
|---|---|---|
| 身份分配 | `Game.__init__.rng.shuffle` | 逐人抽剩余角色的 Chance 节点，或直接合法分配均匀采样 |
| 发言起点与顺/逆时针 | `_day_speech_plan()` | 随机节点 + 公共结果 |
| 狼刀意见平票 | `_settle_wolf_kill()` | 依原规则采样等概率并列目标 |
| 特殊投票随机平票选项 | `resolve_vote()` | 仅开启该规则时插入 Chance |
| 超时动作 | `night_driver` 的默认/等待 | 明确 `timeout_policy`；实验模式固定模拟时钟 |
| 文本生成 | LLM Decoder | 真实文本模式属于可选外部语言过程，不伪装成有限精确 Chance |

一个角色数量为 `n_r` 的逐人抽签过程应满足：

\[
P(r_i=r\mid r_{<i})=\frac{n_r^{\rm remaining}}{\sum_qn_q^{\rm remaining}}.
\]

**不要**先在 `Game.__init__` 内偷偷洗牌，再给 OpenSpiel 声明另一个随机分牌节点：这样相当于重复抽签，可能改变概率/状态。

正确改造是让原 `Game` 构造器支持注入受控身份分配，例如 `role_assignment` 或 `role_rng`，以兼容默认旧行为；OpenSpiel 从相同源头提供显式 Chance 结果。其余随机调用也要逐一替换为可控的随机决策请求。

## 6. `pyspiel.State` 的编译适配器（目标设计）

遵循官方 OpenSpiel Game/State/Observer 协议：

```python
class CompiledSpielState(pyspiel.State):
    def __init__(self, spiel_game):
        super().__init__(spiel_game)
        self.ir = spiel_game.compiled_ir
        self.core = self.ir.new_core()
        self.node = self.ir.scheduler.advance_to_decision(self.core)

    def current_player(self):
        if self.core.is_terminal():
            return pyspiel.PlayerId.TERMINAL
        if self.node.kind == 'chance':
            return pyspiel.PlayerId.CHANCE
        if self.node.kind == 'simultaneous':
            return pyspiel.PlayerId.SIMULTANEOUS
        return self.node.actor

    def chance_outcomes(self):
        return self.ir.chance_outcomes(self.core, self.node)

    def _legal_actions(self, player):
        return [self.ir.codec.encode(c) for c in
                self.core.legal_commands(player)]

    def _apply_action(self, action):
        if self.node.kind == 'chance':
            self.core.apply_chance(action)
        else:
            command = self.ir.codec.decode(self.node, action)
            self.core.apply_command(command)
        self.node = self.ir.scheduler.advance_to_decision(self.core)

    def _apply_actions(self, actions):
        # 真正同时行动游戏的联合动作；不要泄露中途提交记录
        self.ir.apply_joint_actions(self.core, actions)
        self.node = self.ir.scheduler.advance_to_decision(self.core)

    def is_terminal(self):
        return self.core.is_terminal()

    def returns(self):
        return self.core.returns()

    def _action_to_string(self, player, action):
        return self.ir.codec.describe(player, action)
```

这是目标接口伪代码，不是可直接运行的全部 `pyspiel.State` 实现。必须另行实现 `pyspiel.Game` 的 `new_initial_state()`、`GameType/GameInfo` 元数据、`make_py_observer()`、克隆/序列化及编译器测试。**OpenSpiel 的 state 对象供可信算法环境使用，不得直接交给未受信任的外部 Agent。**

### 关于状态克隆

- `clone()` 应克隆：原规则状态、已提交但尚未公布的动作、阶段游标、事件历史、Chance 状态。
- `clone()` 不复制：FastAPI Session、真实计时器、线程锁、LLM 客户端或大模型权重。
- 语义缓存可通过不可变内容哈希或引用共享；不能因为 `clone()` 导致一个分支的未来信息进入另一个分支。
- `State.__str__()` 在可信内部调试可能包含全知信息；绝对不能作为参赛 Agent 的观测接口。

### 阵营与收益

以实际 `Game.check_winner()` 为唯一胜负规则。`returns()` 可定义每个玩家所属阵营胜 +1、负 -1，但对 3 好 1 狼或 4 好 2 狼等局面，它是玩家层面的 `GENERAL_SUM`，不是二人零和。若引入个人任务/排名模式，再由 `RewardSpec` 版本化定义。

## 7. 完整信息隔离与语言通道

### 事件可见性

```text
PublicEvent:       发言、公开死亡、已公布票型、翻牌
ActorPrivateEvent: 本人身份、预言家验人、个人药剂
TeamPrivateEvent:  狼队身份/合法狼队协商
RefereeOnlyEvent:   完整身份、未公开投票、内部随机、所有夜间真值
```

每位玩家的 `InformationState(player)` 应从**该玩家可见的事件 + 本人已采取的行动**构建，确保 perfect recall。不同隐藏世界若产生相同可见历史，玩家不能区分。切勿直接导出 `State.history()` 或无过滤的内部调试 JSON：它可能包含隐藏的 action ID。

### 暗投与同时行动

- 简化方式：顺序收集私有 `VOTE` 选择，直到所有人完成再统一调用 `Game.resolve_vote()`；必须禁止观察未公布的提交信息，包括票数、目标、对手行动顺序等。
- 严格语义方式：若票序、时间、改票和额外信息规则要求同时选择，则用 OpenSpiel `SIMULTANEOUS` 节点和 `_apply_actions()`，由 `Game` 一次性处理联合命令。
- 同时行动转顺序行动的 OpenSpiel transform 可作为参考，但其语义是否保留需差分验证，不能仅靠类型声明。

### LLM 语言通道

不放进 `State` 的热循环。设计为：

```text
真实玩家文本
  → Encoder(text, visible_history) 生成：语义事件 + embedding + source_id
  → 事件进入可见历史 / 语义特征缓存
  → Policy/Belief/Value 从 Observer 读取合法特征
  → 搜索产生 SpeechPlan(intent,target,evidence,style)
  → Decoder(SpeechPlan, permitted_context) 输出台词
  → 对输出做语义一致性/权限校验并记录实际文本
```

训练 `symbolic` 模式可以使用 `TemplateDecoder` 和 `RuleEncoder`，从而不在搜索树节点上调用 LLM；真实语言模式由可插拔 LLM 服务完成。保留原文与动态暗语映射，不能把 16 维均值 Embedding 当成完整历史。

## 8. 多训练后端：统一只读观测 + 统一动作 + 统一奖励

一个 `CompiledGame` 提供三个适配器：

```python
# Native PPO / REINFORCE：直接读取 GameIRRuntime
native = compiled.make_native_env(seed=42)
obs = native.observe(seat)
allowed = native.legal_actions(seat)
native.step(action_id)

# OpenSpiel：pyspiel Game/State/Observer
spiel_game = compiled.make_openspiel_game()
state = spiel_game.new_initial_state()

# PettingZoo：下一阶段
pz_env = compiled.make_pettingzoo_env()
```

三个后端都**通过原 Game Core**完成状态转移；不得自己再次解释角色技能或计算投票。规范中须有：

- `game_id / rules_hash / observer_schema_version / action_schema_version`；
- `reset(seed)`、`snapshot()`、`clone()`、`legal_actions()`、`apply()`、`observe(player)`、`terminal_returns()`；
- `episode_event_log`（服务差分验证，不得混入公开观察）；
- `max_rounds / max_actions / timeout_policy`，消除训练死循环；
- 训练框架通过自己的 `train()` 驱动游戏；`pyspiel` 本身不定义神经网络。

首版训练用 PyTorch REINFORCE；有稳定收益曲线后再加 PPO、自博弈对手池、MCCFR/ISMCTS。多玩家隐藏信息博弈**不能直接套用双人零和 Minimax/CFR 的均衡保证**。

## 9. 差分验证：无损性验收比训练成绩更优先

### 核心定义

原游戏与编译游戏若在玩家决策边界有映射 `φ`、动作映射 `ψ`，需验证：

\[
A_G(s,i)\cong A_{IR}(\phi(s),i),\quad
P_G(s'\mid s,a)=P_{IR}(\phi(s')\mid\phi(s),\psi(a)),
\]
\[
O^G_i(s,h)\equiv O^{IR}_i(\phi(s),\phi(h)),\qquad
R_G(s_T)=R_{IR}(\phi(s_T)).
\]

这是**目标等价关系**。有限差分测试无法替代对所有状态的证明；可以在小局穷举、其余局用随机/属性测试提高信心。

### 测试顺序

| 检验 | 内容 | 失败后的处理 |
|---|---|---|
| `test_rule_parity` | 原 Game 与 IR 在相同可控随机事件/动作下状态相同 | 阻止合并；定位执行入口 |
| `test_actions` | 候选 `legal_commands` 完全一致，且每个命令实际可执行 | 规则资格校验回归 |
| `test_chance` | 全部概率为非负、求和 1、事件取值与原 RNG 一致 | 拆出隐含 RNG |
| `test_visibility` | 改变未知身份不影响某玩家可见状态 | 改 EventSpec/Observer |
| `test_ballot` | 进行中的私有选票不会泄漏 | 修读路径及信息集 |
| `test_perfect_recall` | 当前信息集保留玩家过往合法所见/所做 | 增加可见事件历史 |
| `test_clone` | 分叉后互不污染；同输入得到相同行为 | 修快照与缓存 |
| `test_role_plugins` | 新角色只改插件，不改 IR/Spiel 适配器 | 抽离硬编码职业分支 |
| `test_web_parity` | Web 与纯规则 Runner 给定相同指令生成同一事实结果 | 抽离 Session 驱动逻辑 |
| `test_terminates` | 无死循环/非法随机，最大回合可控 | 修边界条件 |

重点场景：守卫与女巫同救导致“奶穿”、女巫一晚最多用一瓶药、狼人协商优先级、夜晚死亡后猎人开枪、白痴翻牌后的投票资格、第一轮平票进入加时/加时再平票、遗言、预言家私有验人、没有活狼时提前结束。以上均以**本仓库的真实规则与规则版本**为准。

### 建议的差分测试伪代码

```python
for rule_version in SUPPORTED_RULES:
    for seed in SEEDS:
        native = make_original_core(rule_version, seed)
        compiled = compile_to_ir(rule_version).new_core(seed)
        while not native.terminal():
            assert native.current_node() == compiled.current_node()
            for p in range(native.num_players):
                assert normalize(native.observe(p)) == normalize(compiled.observe(p))
            commands = native.legal_commands_for_current_node()
            assert commands == compiled.legal_commands_for_current_node()
            action = select_shared_action(commands, seed)
            # 对两边注入**同一个**明确随机 outcome，不仅是相同 seed
            native.apply(action)
            compiled.apply(action)
        assert native.returns() == compiled.returns()
```

若真实 `Game` 还未提供以上方法，先实现协议端点，再进行差分测试；**不要先让“新核心”自行维护另一份独立规则来凑接口**。

## 10. 已实现的最小可执行 GameIR + 初步训练实验

附件 `werewolf_gameir_mvp.zip` 在此前的 `werewolf_openspiel_llm_mvp` 原型上新增以下模块，全部独立于原 `engine.py`：

```text
backend/gameir_mvp/
├── ir.py                 # GameSpec + 契约校验型 compile_game + IRState
├── werewolf.py           # 注册已有 Werewolf4Bridge（不重写游戏规则）
├── openspiel_adapter.py  # 可选 pyspiel State/Observer 包装
├── train.py              # Native IR 上的受控单座位 REINFORCE
└── __init__.py

tests/test_gameir_mvp.py  # 编译、克隆、信息隔离、Spiel 结构测试
```

**原型的真实边界**：旧 `Werewolf4Bridge` 本身仍是一个**研究用四人特殊板子**（1 狼 + 3 民，无职业技能，有限发言，固定发言起点），并不对应原项目 `make_board(0, 4)`，也不对应正式六人局。当前 `compile_game` 做的是**契约校验、包装与路由**；还未实现自动职业插件发现、通用阶段图编译、原生产规则完整 Chance 抽取。不要误认为已完成正式 GameIR 编译器。

### 本次实际运行

环境：Python、PyTorch CPU；使用此前代码包中的 `tests/stub_engine/engine.py` 作为**仅测试替身**。真实项目 `engine.Game` 不在当前文件系统，`pyspiel` 也未安装；因此仅在测试替身上跑 Native 训练，并用 `tests/stub_pyspiel` 验证了 OpenSpiel 适配器的基本调用形状。

命令（在附件解压根目录运行）：

```bash
# 仅 TEST：加入 stub 路径是为了没有原仓库时做接口烟测
PYTHONPATH="tests/stub_engine:tests/stub_pyspiel:backend" \
  python -m unittest discover -s tests -p 'test_*.py' -v

PYTHONPATH="tests/stub_engine:backend" \
  python -m gameir_mvp.train \
    --episodes 400 --eval-games 600 --seed 42 \
    --engine-source test_stub \
    --output gameir_train_result.json \
    --checkpoint gameir_policy_smoke.pt
```

**测试结果：** 9/9 单元测试通过（含旧 MVP 的测试）；单控制座位 `seat=0` 对抗另外三名随机策略，训练 400 局；训练前后各评估 600 局，按位置 0 为狼人/好人进行**等数量角色分配与固定每局对手随机种子**。四人局中位置 0 为狼人 150 局，村民 450 局。

| 控制座位身份 | 训练前胜率 | 400 局训练后胜率 | 评测局数 |
|---|---:|---:|---:|
| 村民 | 49.56% (223/450) | 55.56% (250/450) | 450 |
| 狼人 | 46.67% (70/150) | 90.67% (136/150) | 150 |

其他记录：训练中平均回报 `+0.235`，训练前平均动作数 `8.40`，训练后 `8.02`。见附件 `results/gameir_train_result.json` 与 `results/gameir_policy_smoke.pt`。

**结果解释（非常重要）**：

- 说明动作掩码、观察向量、终局奖励和参数梯度在 GameIR 包装器下可以跑通并产生策略变化。
- **不证明完整狼人杀策略在进步**。这是简化四人测试替身，且仅一个种子、一种随机对手池；狼人胜率大幅上升可能高度依赖简化规则、基线偏差和角色优势，不能外推。
- 评测尽量对齐角色和每局对手随机数，但当两种策略诱导不同局长、动作数量时，随机数消耗仍会不同；不是严格的配对概率实验。
- **不证明 OpenSpiel 官方运行可用**；真 `pyspiel` 的 GameType、Observer、State 注册及 `pyspiel` API 需在安装 OpenSpiel 的机器上重新验证。
- 真正的下一项验收必须在原仓库实际 `engine.py` 上复跑全部测试及训练，且对比本地原生 Runner 与 OpenSpiel Runner 的事件/奖励等价性。

### 真实仓库上的运行步骤（目标）

```bash
# 在原项目根目录，把附件 backend/gameir_mvp 与 backend/spiel_mvp 复制到 backend/
cd backend
python -m pip install numpy torch open_spiel

# 先用真实 engine.py 跑 native GameIR（不在 PYTHONPATH 注入测试替身）
python -m gameir_mvp.train \
  --episodes 400 --eval-games 600 --engine-source real

# pyspiel 路径的基础结构测试（先升级 production Observer）
python -c 'import pyspiel; import gameir_mvp.openspiel_adapter; g=pyspiel.load_game("werewolf_symbolic4_ir_mvp"); print(g.new_initial_state())'
```

注意：最后这一步仅是计划中的官方 OpenSpiel 冒烟测试，附件没有在真实 `pyspiel` 安装上执行。运行正式 CFR 等算法之前还需要补充完美回忆 Observer、真实 Chance、完整游戏长度上界和 OpenSpiel 官方 `pyspiel` 测试。

## 11. 正式生产化的六个开发阶段与明确验收门槛

### T0：冻结规则并添加规则签名（不动对局行为）

- 记录 `classic`/`ranked` 两套语义；已有真实规则的回归集作为 Golden Oracle。
- 标准化无 UI 的 `Game` 构造和终局 API。
- **验收**：原网页与旧自动脚本行为不变，同 seed 同命令序列输出一致。

### T1：唯一规则核心动作与显式随机（最重要）

- `engine.Game.legal_commands()` / `apply_command()` / `snapshot()` / `restore()`。
- 修复直接 API 访问时投票资格绕过及动作参数校验。
- `role_assignment` 注入及随机事件接口；不改变默认原有随机概率。
- **验收**：现有所有主要角色/边界判例通过，动作合法性与结算方法一致。

### T2：抽离纯阶段调度器（不复制规则）

- `PhaseScheduler.advance_to_decision(core)` 只调现有 `settle_* / resolve_*`。
- `night_driver` 用同一调度器但仍管理现有 UI 时钟；实验用离散模拟时钟。
- **验收**：6/9 人全角色组合能自动完成整局，不依赖网页、声音或外部模型。

### T3：GameIR 编译与 OpenSpiel / Native 双后端

- 加入插件注册、静态配置校验、Chance、动态合法动作、Observer。
- 两个后端共享相同 `GameIR`；`GameType` 由编译时固定参数推导。
- **验收**：同一明确 Chance 结果、同一行动序列，Native 与 Spiel 的全部玩家观察、状态摘要和终局奖励一致；通过官方 OpenSpiel 的 API 检验。

### T4：最小可训练竞技引擎

- 使用 `symbolic` 发言；先对固定座位 vs Random/RuleAgent 训练 100、500、1000 局。
- 接入 REINFORCE 或 PPO，固定 Encoder 版本；保存日志与策略模型。
- **验收**：角色分层、座位轮换、至少 3–5 个训练种子的胜率曲线、对不同对手池验证；升级比基线更好才 promote。

### T5：语言、角色和模式扩展

- 接入真实 LLM Encoder/Decoder，但不要在每个搜索节点调用 LLM。
- 用 `Detective` 等新角色验证**不改 GameIR/Spiel 适配器**即可注册技能。
- 再用 Avalon 或 Liar's Dice 的新游戏插件测试迁移性。
- **验收**：新角色规则的差分测试、非干扰信息隔离测试、训练后端复用测试全部通过。

## 12. 关键设计取舍与禁止事项

1. **不能双重实现规则**：`ActionCodec` 只管理 Action ID，不能另外计算票数；`PhaseScheduler` 只调用原 `settle_*`，不重新决定谁被毒死。
2. **不能把“修正竞技规则”当成“忠实编译”**：取消真人狼优先须另立 `ruleset`，前后不可互称等价。
3. **不能宣称有限符号语言无损**：策略空间变化必须独立列入 `communication_mode`。
4. **不能依赖 seed 伪造显式 Chance**：精确搜索要保存概率分布和已选中的随机分支。
5. **不能把 Observation 近似成 Information State**：压缩 Embedding 不符合完美回忆要求。
6. **不能让未受信任 Agent 持有真实 Game/Spiel State**：所有外部接口只能提供认证过的玩家合法视图。
7. **不能在未检查无限循环/超时动作上界前启用大规模 CFR/MCTS**：训练跑不完并不是算力不足，而可能是数学模型定义有缺口。
8. **不要把小样本随机对手胜率当成超人类结果**：必须多 seed、平衡座位/阵营、对强历史策略及人类进行对抗评测。

## 13. 官方参考源码与文档

1. OpenSpiel [`social_deduction.cc`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/games/social_deduction/social_deduction.cc)：近似狼人杀的隐藏阵营、消息、投票、随机节点和 `State` 范本。尤其注意其公开历史的投票处理不能直接照搬本项目的暗投。
2. OpenSpiel [`social_deduction.h`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/games/social_deduction/social_deduction.h)：`SocialDeductionState/Game` 字段和接口定义。
3. OpenSpiel [`social_deduction_test.cc`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/games/social_deduction/social_deduction_test.cc)：参考测试模式。
4. OpenSpiel [`kuhn_poker.py`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/python/games/kuhn_poker.py)：最小 Python 随机/隐藏信息博弈与 Observer。
5. OpenSpiel [`liars_dice.h`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/games/liars_dice/liars_dice.h)：信息集、随机事件、行动与观察张量。
6. OpenSpiel [`chat_game.py`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/python/games/chat_game.py)：自然语言/向量化观察整合。
7. OpenSpiel [`turn_based_simultaneous_game.cc`](https://github.com/google-deepmind/open_spiel/blob/master/open_spiel/game_transforms/turn_based_simultaneous_game.cc)：同时行动转顺序行动的参考实现。
8. OpenSpiel [官方文档](https://openspiel.readthedocs.io/en/latest/)。

---

**最终验收定义**：在原真实 `Game` 不被重写的条件下，改变一个规则/角色插件后，Native、OpenSpiel、PettingZoo 三个后端可以加载同一规则版本；通过合法动作、可见信息、随机转移和收益的差分测试；并能训练、评估、保存一个策略模型。达到这个标准，才算真正实现了可迁移的 `Game → GameIR → pyspiel.State` 框架。
