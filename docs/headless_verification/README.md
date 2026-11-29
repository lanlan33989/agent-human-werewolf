# V4 真实环境验收记录

基于原始仓库 commit:

`15a8ebb63f80b4270d7f66679da48d3ae9f8f112`

原规则文件未改动：
- engine.py Git blob SHA: d294a3fdd1df0ec327ce945d6d27a9298f7aa8e1
- night_script.py Git blob SHA: 14f0045fb8361808f704186f689778f616575117
- metrics.py Git blob SHA: f1ad156afd4f61efe5b18207a811b5d8225384e5

环境：Linux CPU，Python 3.12，OpenSpiel 2.0.2（真实 pyspiel extension），
PyTorch 2.6.0+cpu，NumPy 2.5.5。未使用规则或 pyspiel 测试替身。

## 真实环境结果

| 检查 | 结果 |
|---|---|
| pytest（OpenSpiel + Encoder + Language V2 + V4 集成） | 40 项通过 |
| 原引擎 regression tests/_smoke-engine.py | 147 项通过 |
| 原规则对照 tests/_smoke-rules.py | 16/16 一致 |
| 原测量层 tests/_smoke-metrics.py | 29 项通过 |
| 原 AI 玩家 tests/_smoke-agents.py | 129 项通过 |
| gate --episodes 12 --api-check | 4 种人数各 12 局，48 局无截断，random_sim_test 通过 |
| 训练矩阵 | 72 局全部正常完成，5,101 条 on-policy 样本 |
| 独立对抗 | 18 局跨 Encoder 策略对抗 + 12 局规则对手，全部正常完成 |

## 训练矩阵

每项 2 次 PPO 迭代、每轮 3 局、自博弈 seed=42。
Language V2 是现有 RuleEncoder + lexical embedding_dim=16 + V3 baseline。
example-sequence 的 output_dim=21，仅测试变长输入、反向传播；不是拟议的战略 Encoder。

| 人数 | Encoder | 输出维数 | 样本 | PPO 参数更新 | Encoder 参数更新 |
|---|---|---:|---:|---|---|
| 6 | baseline | 126 | 147 | 是 | 不适用（冻结） |
| 6 | language-v2 | 330 | 99 | 是 | 不适用（冻结） |
| 6 | example-sequence | 21 | 98 | 是 | 是 |
| 9 | baseline | 162 | 264 | 是 | 不适用（冻结） |
| 9 | language-v2 | 468 | 240 | 是 | 不适用（冻结） |
| 9 | example-sequence | 21 | 313 | 是 | 是 |
| 12 | baseline | 198 | 554 | 是 | 不适用（冻结） |
| 12 | language-v2 | 606 | 460 | 是 | 不适用（冻结） |
| 12 | example-sequence | 21 | 464 | 是 | 是 |
| 15 | baseline | 234 | 804 | 是 | 不适用（冻结） |
| 15 | language-v2 | 744 | 826 | 是 | 不适用（冻结） |
| 15 | example-sequence | 21 | 832 | 是 | 是 |

原始数据：gate.json、matrix_summary.json、cross_encoder_eval.json、rule_eval.json。
这是小规模可运行性与兼容性验收，而不是足够统计功效的强度评估。外部在线 LLM
仅使用 mock 注入校验调用接口和公开文本权限；未请求真实在线模型。GPU 路径未实测。
