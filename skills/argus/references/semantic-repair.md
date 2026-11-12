# 低分语义增量修复

语义回执不是低分清单。`final < thresholds.noulYes` 的主体必须进入修复闭环：协调者先运行
`semantic_batch.py repair-plan`，再按计划把低分用例切成互斥分片，按[统一派发规则](scheduling.md#所有子-agent-的派发规则)并行派发 generation Agent；主会话仅用合并命令更新 `cases.json`。

## 分片规则

- 同一个 `caseId` 的 `cases`、`realization`、`ruleSupport` 低分项必须进入同一分片；一个分片最多 10 个用例，可按业务域继续拆分。
- `sources`、`impacts` 低分项进入独立 evidence 分片，不允许为了抬分修改无关用例。
- 每个分片只有一个写入者，输入使用计划生成的 `<shardId>.input.json`，输出写包内 `outputPath`（`<shardId>.result.json`）；遵守 `writePolicy`，运行 `checkCommand` 自检。输入哈希取 `plan.json` 对应分片的 `inputHash`，回执含 `shardId`、`inputHash`、`actions`。失败只重派同一分片的新 attempt，先确认旧 worker 停止写入。
- 所有互斥分片在槽位与预算内先派满，再等待任一完成并立即补位。worker 只返回所属 caseId 的补丁或误报证据，共享 `cases.json`、语义回执和计划只读；不能因最终修改同一汇总文件而串行派发，也不能创建让 worker 直接改共享文件的临时修复指引。二次及后续修补沿用同一隔离规则。
- Agent 必须逐条判断“确有遗漏 / 语义误报”。确有遗漏时只修改所属用例，补齐 Given/When/Then、步骤绑定断言和规则来源；疑似误报时不得修改用例，必须填写独立证据、理由和复核 Agent 标识。
- 结果由 `semantic_batch.py RUN repair-validate <shardId>` 校验；全部分片完成且停止写入后，由协调者执行 `repair-merge` 校验全部回执并统一合并。越权 caseId、重复写入、空理由、无证据或伪造低分复核均 BLOCKED。

## 二次语义复核

合并后只对受影响主体执行增量 Jev，不接受 Agent 自报分数：

```bash
python3 semantic_batch.py RUN repair-merge
python3 semantic_batch.py RUN repair-subjects RUN/cases/semantic-repair-subjects.json
python3 semantic_batch.py RUN repair-prepare RUN/cases/semantic-repair-subjects.json
# 对 cases/semantic-repair-batch/ 下独立 input 批量并行执行 repair-request/repair-record
python3 semantic_batch.py RUN repair-assemble
```

`repair-prepare` 只生成受影响主体的新题批，未受影响主体复用旧回执；不能整套重跑，也不能把原低分直接标为通过。`repair-assemble` 会把真实 Jev 回执中的新分数写回 `postFinal`，并同步到 `semantic-review.json`。修复项必须有新的 `postFinal >= threshold`；误报项必须有独立证据、证据哈希和复核标识。任何未闭环低分都会阻断 `semantic` 门禁。

产物：`cases/semantic-repair/plan.json`、各分片 `result.json`、`manifest.json`、增量回执以及修复前后 case 哈希。报告需分别统计 repaired、falsePositive、blocked 和重派次数。
