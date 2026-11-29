# Headless 无撤回协议与首批模型对照

2026-11-29，`headless_no_retract_v1` 的无撤回验收通过。撤回归属真人界面交互。Headless 提交最终决策，保留原规则引擎的结算、死亡和胜负判定。

## 规则与验收

- 预言家每个夜间窗口可提交一次查验或不验。查验和确认在同一动作中完成，结果只写入该预言家的私有观察。次夜不验会保留此前已取得的查验记录。
- 多狼局保留各狼的提议与最终选择；同队可见协商进度。结算沿用原引擎的多数决、平票随机与空刀规则。单狼直接选择。白天发言、弃票及各职业原有技能窗口保持原有路径。
- 动作 ID 和观察张量维度保持兼容，旧 `retarget` ID 和 `seer_finalize` 特征位置保留为占位。环境签名、联赛配置和 checkpoint 记录新协议。旧联赛的比分和旧策略权重需要独立处理，新联赛加载会拒绝旧协议的配置或 checkpoint。

74 项 pytest 通过。原引擎、规则、指标和 Agent 回归分别通过 147、16、29 和 129 项。12 个独立上游差分场景没有未接受的差异；查验场景保留已确认的上游 API 可见时点差异。这次验收覆盖无撤回协议，完整上游 Gate A 的其他覆盖项见原验收记录。

| 板子 | `smoke` | 官方 OpenSpiel API 验收 `gate` |
| --- | ---: | ---: |
| 6 人 | 20/20 | 20/20 |
| 9 人 | 20/20 | 20/20 |
| 12 人 | 20/20 | 20/20 |
| 15 人 | 20/20 | 20/20 |

八个批次均无截断。`smoke` 使用基础 seed `0`，`gate` 使用 `101`，每局递增 `7919`。官方 `random_sim_test` 每板子另运行 2 局。原始结果见 [OpenSpiel 门禁](no_retract_gate.json) 和 [上游差分](no_retract_differential.json)。

## 模型设计

| 模块 | 候选 | 接口与输入 |
| --- | --- | --- |
| Encoder | `speech-gru` | 将有序公开发言转成词元及相邻词元对的哈希 ID，训练词元和发言席位 embedding。GRU 结合讲话轮次，融合从当前玩家观察提取的结构化事实。每次决策重新编码合法历史，模型实例无需保存跨席位记忆。 |
| Decoder | `intent-zh-v1` | 以已有动作和 `DecodeRequest` 为输入，确定性表达质疑、支持、身份声明或过话。发言由原 Game 公开，声明可诈称。 |
| Policy | `residual-v1` | Actor-Critic 在输入投影上加一个层归一化残差块，分别预测动作 logits 和价值。rollout 与 PPO 保持原合法动作掩码。默认 `mlp-v1` 可单独对照。 |

## 9 人预言家集成实验

五个独立联赛从相同规则阵容出发，候选 ID 均为 `seer:v2`。CPU 上每组执行 2 轮、每轮 6 局完整对局，隐藏层宽度 32，每批最多 64 个样本、每轮 1 个 PPO epoch。训练 seed 为 `41117`，评测 seed 为 `82319`。GRU 组用 `{"dim":32}`，其他 Encoder 参数取默认值。核对了五组配对的牌局 seed、角色、评测上下文、目标席位和非目标阵容。训练与配对实验期间禁用了网络连接，并拦截外部模型客户端导入。

| 方案 | 策略参数 | 训练样本 | 有效配对 | 配对胜率差 |
| --- | ---: | ---: | ---: | ---: |
| `baseline` + `inline-v1` + `mlp-v1` | 10,100 | 63 | 8 | 0 个百分点 |
| 只换 `speech-gru` | 54,772 | 65 | 8 | 0 个百分点 |
| 只换 `intent-zh-v1` | 10,100 | 63 | 8 | 0 个百分点 |
| 只换 `residual-v1` | 11,220 | 66 | 8 | 0 个百分点 |
| 三项一起换 | 55,892 | 64 | 8 | 0 个百分点 |

五组各完成 12 局训练和 16 局评测，没有失败配对。每组候选和对应规则基线均为 1 胜 7 负。五个 checkpoint 均通过联赛加载检查，两组 GRU 的 Encoder 权重均发生更新。8 对仅用于端到端验证，强度结论仍需更大样本与独立训练种子。本次无晋升。逐轮日志、配对记录、checkpoint 路径及 SHA-256 见 [试验汇总](../../examples/role_league_no_retract9/summary.json)。

从仓库根目录运行下列命令可复现联合候选的训练链路。为每个对照使用新建的联赛目录。

```powershell
python train_headless.py league init --root results/headless/no-retract-demo --players 9
python train_headless.py league train --root results/headless/no-retract-demo --role seer --encoder speech-gru --decoder intent-zh-v1 --network residual-v1 --hidden 32 --iterations 2 --games-per-iter 6 --ppo-epochs 1 --batch-size 64 --seed 41117
python train_headless.py league evaluate --root results/headless/no-retract-demo --candidate seer:v2 --pairs 8 --seed 82319
```
