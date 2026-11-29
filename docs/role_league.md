# V5 Role League Management：按职业的版本化自博弈

## 1. 实现范围

V5 在原始 V4 Headless/OpenSpiel 训练框架上增加职业联赛层，**不重写 Game**。所有职业技能、投票、死亡及胜负仍由原始 Game 处理。上游基准仍为 `15a8ebb63f80b4270d7f66679da48d3ae9f8f112`。这是支持角色独立架构和版本迭代的最小可执行研究版本，不是已经训练出强引擎的宣称。正式训练前仍应完成独立的上游逐事件规则/信息隔离验收（任务书的 Gate A）。

每个角色拥有自己的不可覆盖版本 ID（如 `wolf:v2`、`seer:v3`），可以选择不同 Encoder、Policy、Decoder 和权重。不同人数的板子各自建立联赛目录；V4 的动作 ID、Encoder 维度和 checkpoint 与板子绑定，不能把 6 人局 checkpoint 直接当作 15 人局引擎使用。

当前环境协议为 `headless_no_retract_v1`。预言家一次提交即确认，狼人先交换提议再提交最终选择。使用新协议训练时请初始化新的 league root。旧协议的 checkpoint 与配对比分不能直接用于新协议的评测或晋升。见 [无撤回协议与首批模型对照](headless_verification/no_retract_report.md)。

```text
engine.Game / night_script                     原规则
         ↓
FullWerewolfEnv → pyspiel.State                  原 Headless / OpenSpiel
         ↓ current-player PlayerObservation
RoleEngine (Encoder → Policy → action ID)       独立职业及版本
         ↓ per-seat deterministic Decoder
State.apply_action → Game.log_speech / 技能 / 投票
         ↓ terminal returns
Role League
  Registry / champion roster / history pool
  Matchmaking → one-role PPO → candidate
  paired evaluation → promotion → release roster
```

| 模块 | 路径和职责 |
|---|---|
| 版本池及发行 | `backend/role_league/registry.py`：持久化职业版本、champion、规则指纹、checkpoint SHA-256、历史发行阵容 |
| 引擎统一入口 | `engine.py`：Rule/Random/PPO/custom 适配，按座位创建独立决策实例和随机数流；PPO 模型只读加载 |
| 角色调度 | `matchmaking.py`：显式 chance 分发身份，内部按角色挑选独立引擎；单席位/全职业控制；复用 V4 的 play |
| 训练与评测 | `manager.py`：定向 PPO 训练、配对评测、自动门槛和连续多代协调更新 |
| CLI | `cli.py`、`train_headless.py league` |
| Decoder | `backend/full_train/speech.py`：固定版本确定性文本渲染，实际提交原始 Game 的公开发言 |

## 2. 快速运行

在仓库根目录使用 Python 3.12 环境，安装 V4 headless 依赖（无需 Web、ASR、TTS、外部 LLM）。

```bash
# CPU 环境；CUDA 用户按本机要求安装 PyTorch
python -m pip install torch==2.6.0 --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r backend/requirements-headless.txt
python -m pytest -q

# 6 人局初始版本：每个存在的职业都注册 RuleAgent V1
python train_headless.py league init --root results/league6 --players 6
python train_headless.py league status --root results/league6

# 只训练预言家，使用可训练序列 Encoder；其他职业从冻结池中抽样
python train_headless.py league train --root results/league6 --role seer \
  --encoder example-sequence --encoder-config '{"dim":32}' \
  --decoder template-v2 --hidden 64 --iterations 2 --games-per-iter 12

# 新版本会注册为 seer:v2，但不会自动替换 champion
# 小样本仅用于 smoke，--promote 不会越过至少 200 对的硬门槛
python train_headless.py league evaluate --root results/league6 \
  --candidate seer:v2 --pairs 8 --seed 10001 --promote

# 正式评测（独立种子与充分样本；200 对只是门槛，不代表足够统计精度）
python train_headless.py league evaluate --root results/league6 \
  --candidate seer:v2 --pairs 1000 --seed 20001 --promote

# 连续两代，每代依次训练狼人、预言家；各自生成候选、比赛、验收
python train_headless.py league iterate --root results/league6 \
  --roles wolf seer --generations 2 --iterations 3 --games-per-iter 30 \
  --pairs 200 --seed 314 --eval-seed 20001 --encoder baseline
# 省略 --roles 时训练板子中的每个职业。可选 9/12/15 人创建新 root。
```

历史版本不被覆盖；晋升只更新对应职业 champion 指针。未晋升的候选也留在历史池。相同模型架构可使用 `--warm-start` 从 champion 神经网络权重继续学习；不同 Encoder 结构默认重新训练。warm-start 不是精确优化器/RNG 断点续训。

训练默认混合：60% 当前 champion，25% 非 champion 历史版本（无历史则回退到该角色 champion），15% Rule/Random。**每局只有指定职业的一个随机座位（默认 `--scope single`）收集 PPO on-policy 信息。** 其他座位是冻结模型/规则/随机策略。狼队和村民支持 `--scope all` 训练同一种职业的多个席位，所有被训练席位共享该职业候选网络，但仍只获得各自观察。Trainer 会在截断时保存失败记录并报错，不将截断计作真实终局。

使用 `--device cpu/auto/cuda/cuda:N`；仅 CPU 路径在当前环境实测。

## 3. 版本输入、模块扩展

### 3.1 Encoder / PPO

复用 V4 的 `PolicyEncoder.prepare/collate/forward` 和 `module:factory` 工厂接口。不同角色的模型可用不同输入维度、输入数据结构和隐藏层尺寸。参考 `docs/headless_training.md`；例如：

```bash
python train_headless.py league train --root results/league6 --role witch \
  --encoder language-v2 --encoder-config '{"embedding_dim":16}' \
  --decoder inline-v1 --iterations 4 --games-per-iter 24
```

保留旧 V4 的共享角色条件模型，可导入与联赛板子/规则/动作 schema 匹配的本地 checkpoint，作为指定角色候选，不声称其已进行独立职业训练。

```bash
python train_headless.py league register --root results/league6 --role seer \
  --kind ppo --checkpoint results/headless/baseline6/policy_latest.pt --decoder inline-v1
```

### 3.2 自定义启发式或搜索引擎

可以直接新增本地可信 Python 工厂，不必采用神经网络或固定特征结构。工厂收到 `EncoderContext`（人数、角色词表、动作维数等公开结构）、JSON 配置、本职业和本座位随机数种子，返回具有 `decide(PlayerObservation) -> int` 的对象。每座位、每局独立创建。示例 `backend/role_league/examples.py`：

```bash
python train_headless.py league register --root results/league6 --role wolf \
  --kind custom --factory role_league.examples:build_policy \
  --engine-config '{}' --decoder role_league.examples:render_plan
```

自定义引擎参与对局、历史池及晋升；当前内置学习器只有 PPO，其他算法由研究者自行训练/构建后作为自定义候选注册。搜索只能自行使用合法观察构造信息集和隐藏身份假设，不能读取真实 State；尚未提供完整信息集重采样搜索器。

### 3.3 Decoder 真正接入原始对局

`inline-v1` 保持 V4 原有模板。新 `template-v2` 复用 Language V2 的 TemplateDecoder，使用所选动作构造 SpeechPlan/DecodeRequest，然后通过原 Game 提交文本。下一名 Agent 的 `public_speeches` 会收到实际文本。可通过可信的 `module:function` 注册新 Decoder，签名 `render(DecodeRequest) -> str`，只传递所选发言意图、公开座位与角色词表，不提供真实身份、私有资料或全局状态。发言声明允许诈称。

`intent-zh-v1` 使用同一发言动作目录，确定性生成中文质疑、支持、身份声明和过话。选择 `--encoder speech-gru`、`--decoder intent-zh-v1` 或 `--network residual-v1` 即可逐项对照。默认网络为 `mlp-v1`，网络 ID 记录在 checkpoint 和版本池中。

进阶候选包括 `player-attention-v1`、`event-attention-v1`、`belief-attention-v1`，以及 `concise-zh-v1` 和 `dialogue-zh-v1` 两种措辞。`belief-attention-v1` 可用 `--belief-coef`、`--count-coef` 启用赛后身份监督与公开职业人数约束。所有 Encoder 都可用 `--imitation-coef` 添加同一玩家视图下的规则策略模仿损失。默认系数均为 0。

狼人和预言家可用 `--prior-strength` 启用软启发偏置。范围为 `0` 到 `3`，`1` 为本次实测配置。`league register` 支持用同一 checkpoint 注册不同偏置强度的版本，`league train --init-from <版本>` 支持从同职业、同 Encoder 与网络结构的版本续训。省略强度时，新模型采用 `0`，续训沿用初始版本的强度。checkpoint 和联赛版本均记录偏置配置。见 [软启发偏置实验](soft_prior_results.md)。

将同职业版本注册到一个联赛后，可批量复用相同牌局与非目标席位阵容。`compare` 输出逐版本胜负、两两配对统计及可重放的 `scenarios.json`。

```powershell
python train_headless.py league compare --root results/headless/league9 --versions seer:v1 seer:v2 seer:v3 --pairs 200 --seed 91001
```

后续版本用 `--scenario-file` 重放已保存的题库。各方案、预算和实测见 [引擎设计实验](engine_design_results.md)。

当前只支持有限的 pass/accuse/defend/claim 发言协议，保证固定动作 ID 与可重放状态转移；改变动作协议则须重新验收规则并建立新联赛。自定义 Decoder 必须纯函数、确定性、无网络、不以共享状态通信；它不决定技能、目标或胜负。自定义 Policy/Decoder 入口源文件哈希记录于版本元数据，变更文件需注册新版本并保留旧文件（传递依赖、外部权重等也应自行版本化）。任意 Python 插件是可信本地代码而非安全沙箱；不要使用含网络、私有数据或跨席位通信的插件。Encoder 自定义工厂应严格遵守 V4 的 schema 和无跨座位隐式记忆契约。

内置 league 拒绝 `language-v2` 的 `original-llm` 模式；Rule/Random/PPO 本地内置 Encoder、内置 Decoder 不调用 LLM。V4 的旧 `train` 命令保留原有可选外部模型行为。

## 4. 评测与晋升

每个 seed 先使用真实 OpenSpiel chance 生成角色分配；配对的两局使用完全相同的初始角色、目标席位和其他座位引擎版本，分别安装该职业当前 champion 或 candidate。同一 seat 的随机数流独立；分支之后的事件顺序可能不同，不强行令随机结果相同。所有角色分配与阵容只在调度层/赛后记录中使用，不交给 Agent。

固定四种环境：当前 champion 阵容、历史策略阵容、规则基线、随机基线；每种环境下均只替换目标席位。重复职业默认自动追加全职业替换评测。每对牌局为一个统计单位，多名同职业席位的相同阵营收益不重复计数。配对差 `I(candidate_win)-I(champion_win)` 按上下文分层 bootstrap，输出点估计、95% 区间及各上下文统计。

晋升默认规则：
- single 和（存在多个同职业席位时）all 各至少 200 有效独立牌局对，四种上下文各至少 50；
- 任意截断配对直接阻止晋升；
- single 胜率差至少 +2 个百分点，95% 区间下界 > 0；
- 各上下文点估计下降不得超过 5 个百分点；all 的配对差 95% 下界不低于 -5 个百分点；
- 仅在评测后 champion 阵容与评测快照一致时更新对应角色，否则拒绝。

`--min-pairs` 可升高但不可低于 200；`--min-delta`、`--max-regression` 可在实验开始前调整。默认门槛为研究初始配置，并非多重比较下的全局最优证明。多候选筛选应使用验证集，最后在全新 holdout 上确认，不要重复用同一评测 seed 调参或择机晋升。角色策略存在非传递性，本版本实现群体历史池与逐职业晋升，不求解完整 PSRO 元博弈，也不自动计算全局纳什均衡。

每次自动晋升保留旧版本并存档新 release roster；顺序更新时下一职业读取新的冻结阵容。没有全阵容同时替换的独立全局发布门槛，正式部署前还应进行各阵营及混合阵容回归评测。

## 5. 持久化文件布局

```text
results/league6/
  league.json                      board/action/rules + version registry + releases
  engines/seer/v2/policy.pt        复制的不可覆盖 checkpoint
  training/seer-<run-id>/
    experiment.json                encoder/decoder/config/seed/pool snapshot
    training_log.json              局数、目标职业样本、loss 和完整阵容
    policy.pt
  evaluation/seer-<run-id>/
    report.json                    每对牌局、统计、门槛、是否晋升
```

使用单进程/单写者管理一个 root。新 root 不覆盖旧联赛；版本号按职业递增。规则和状态适配源码指纹变化将阻止加载旧 root，须重新验收并建新联赛。赛后报告包含完整角色表用于复现；这些资料不得被策略读入。不要加载不信任的自定义工厂或 checkpoint。

## 6. 测试与当前限制

新增 `tests/test_role_league.py`：四种人数板子、角色路由、角色独立 PPO 梯度、版本持久化、跨版本配对、重复职业全体替换、Decoder 发言提交与 clone replay、同策略零差异、拒绝 LLM、checkpoint 完整性，以及门槛/晋升登记的合成统计单元测试。

真实运行记录见 `docs/role_league_verification/`。小规模训练与评估只证明框架能运行，不是引擎强度证明。真实上游完全对齐及完整反事实权限审计、足量训练和独立 holdout 评测仍是后续任务；GPU、大规模并行、全阵容发布审核、自适应对手采样、PSRO 均衡求解和精确断点续训未完成。
