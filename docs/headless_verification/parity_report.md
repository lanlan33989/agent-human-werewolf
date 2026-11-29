# V5 上游规则一致性验收

本文记录采用无撤回协议之前的验收结果。当前行动协议和验收见 [无撤回协议与首批模型对照](no_retract_report.md)。

**2026-11-29，Gate A 未通过。** 上游 `lanlan33989/agent-human-werewolf`、本地提交 `HEAD` 和私有仓库 `vanadiumD/agent-human-werewolf` 的 `main` 均为 `15a8ebb63f80b4270d7f66679da48d3ae9f8f112`。当前 V5 适配层仍在工作区，尚未推送。配对自博弈和晋升等待 Gate A 通过。

## 差分结果

差分脚本从固定 Git 对象解包上游后端，在独立进程运行 `Session.act`、上游夜间节点回调和白天驱动器。OpenSpiel 侧注入相同的发牌结果和指定的离散随机结果。

| 场景 | 结果 |
| --- | --- |
| 6/9/12/15 人完整局 | 第一轮平票、加时发言、复投、放逐、遗言、跨夜与终局一致。四个板子分别在第 2/3/4/5 轮结束，逐个公开决策、票型、死因、阵营和逐座位收益一致。 |
| 12 人守卫 | 穷举空守和全部座位。自守与连守开关的四种组合，合法目标、结算目标和上次守护记录均一致。 |
| 确认前查验 | 上游 `Session.seat_state` 在选择时已给预言家返回被选中玩家的查验结果。Headless 此时隐藏结果。两边均未向其他席位返回该玩家的私有查验记录。 |
| 改选与撤回 | 上游保留已写入的查验记录。Headless 的改选仅写入最终目标，撤回不写入本夜结果。四个用例的最终夜间目标结算相同。 |
| 已确认的权限差异 | 按用户确认采用任务书第 1.3 节，Headless 在确认或超时结算后才释放最终查验结果。差分只接受本次录得的精确差异，仍会拒绝任何其他席位读到私有结果。 |

全部差分用例使用 seed `17`。JSON 包含双方输出和差异字段，完整局包含逐步动作及结果。

## 实跑与回归

| 检查 | 6 人 | 9 人 | 12 人 | 15 人 |
| --- | ---: | ---: | ---: | ---: |
| 真实 OpenSpiel 纯随机完成 | 100/100 | 100/100 | 100/100 | 100/100 |
| 交替出刀脚本、随机、规则 Agent 混合完成 | 100/100 | 100/100 | 100/100 | 100/100 |
| 被动脚本、随机、规则 Agent 混合完成 | 100/100 | 100/100 | 100/100 | 98/100 |

OpenSpiel 官方 `random_sim_test` 通过。被动脚本的 `35261157` 和 `35261205` 进入第 15 轮时触及默认 14 轮上限。分别用 32 轮上限原样重放，前者进入第 33 轮仍截断。当时唯一的狼人由被动脚本控制，持续空刀和弃票，村民持续投已翻牌的白痴。后者在第 15 轮由好人获胜。两项原始失败保留。新增脚本在奇数夜主动选刀、偶数夜保留空刀，投票目标随局势和轮次变化，两套混合配置沿用相同种子与 14 轮上限。

本地 pytest 通过 71 项。上游规则回归为引擎 147 项、规则 16 项、度量 29 项、Agent 129 项。OpenSpiel 修复了非法负数发牌 ID 被 Python 当作倒序索引的问题，也将玩家行动历史的提交延后到随机结算完整之后。权限回归验证了秘密投票在公布前后、预言家反事实观察、合法动作和固定策略输出。既有 Role League registry 对适配层源文件计算指纹，旧联赛目录在新指纹下会按现有规则拒绝加载。

## 板子与余项

| 板子 | 狼人 | 村民 | 神职 |
| --- | ---: | ---: | --- |
| 6 人 | 2 | 2 | 女巫、预言家 |
| 9 人 | 3 | 3 | 女巫、预言家、猎人 |
| 12 人 | 4 | 4 | 女巫、预言家、猎人、守卫 |
| 15 人 | 5 | 5 | 女巫、预言家、猎人、守卫、白痴 |

上游公开设置提供猎人被毒能否开枪、守卫能否自守、守卫能否连守三个开关。随机平票处置和挑战式发言是引擎内部变体，公开配置入口采用无人出局与轮转发言。完整差分仍需覆盖猎人被毒开关、全职业定向与联动用例、多角色窗口内撤回和重复修改、人类狼优先以及更完整的各席位信息时序。当前 OpenSpiel 狼人只有提议、改选和确认，没有对应于上游 `night_clear` 的撤回动作。窗口仍采用有限步调度。

## 复现

从项目根目录运行。差分发现未接受的偏差、权限检查失败或混合验收出现截断时，相关命令返回非零状态。

```powershell
python -m pytest -q --basetemp=results/headless/pytest-parity-final
python tests/upstream_parity_trace.py --from-git --out results/headless/parity-seer-differential.json
python train_headless.py gate --episodes 100 --api-check --out results/headless/parity-open-spiel.json
python tests/headless_mixed_gate.py --episodes 100 --out results/headless/parity-mixed-alternating.json
python tests/headless_mixed_gate.py --episodes 100 --passive-script --out results/headless/parity-mixed.json
python tests/headless_mixed_gate.py --board 15 --start-index 28 --episodes 1 --max-rounds 32 --passive-script
python tests/headless_mixed_gate.py --board 15 --start-index 76 --episodes 1 --max-rounds 32 --passive-script
python tests/_smoke-engine.py
python tests/_smoke-rules.py
python tests/_smoke-metrics.py
python tests/_smoke-agents.py
```

机器可读结果和本次适配层指纹见 [parity_report.json](parity_report.json)。
