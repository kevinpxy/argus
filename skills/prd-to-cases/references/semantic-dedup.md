# 独立语义去重

全部生成分片合并、遗漏补齐后，评审表生成前，由独立去重 Agent 判断业务等价性。沿用冻结的 reasoning 角色配置启动独立会话，生成 Agent 不兼任本轮去重判断；协调者独占计划、最终用例和报告的写入。标题和场景相同用于定位关联，不足以证明可合并。

## 1. 冻结并分片

协调者运行 `python3 <prd-to-cases>/scripts/dedup_cases.py plan <runDir> --batch-size 40`。脚本不创建模型进程，实际 Agent 由宿主调度。计划写入 `cases/dedup/plan.json`，冻结 `sourceCases`、`sourceHash`、集中题目与阈值，并将所有无序用例对分配给 `tasks[].casePairs`。包括跨生成分片的比较；每对只属于一个任务，不先用标题、场景或字面相似度排除不同表达的重复项。零条或一条用例同样运行 plan 和 apply，生成完整记录。

有任务时，用 `scheduler.py <runDir>/cases/dedup/queue/plan.json <runDir>/cases/dedup/queue/state.json prepare --source <runDir>/cases/dedup/plan.json --run-id <runId> --host-slots <实测可用槽位数>` 建立持久队列，遵守冻结预算上限；零任务直接 apply。随后按[共享调度](../../argus/references/scheduling.md#所有子-agent-的派发规则)在等待前派满实际可用槽位，完成即补位。taskId、输入哈希、独占输出、真实开始/结束和重派结果由协调者登记；不受执行阶段 parallelEnabled 限制。并行只分配判断，不允许多个 worker 写 cases.json。全量比较为平方规模，batch-size 控制单次判断包大小，不缩减覆盖；记录真实耗时，不承诺固定提速比例。

## 2. 独立去重 Agent 任务包

每个 worker 只读冻结计划、本任务涉及的完整用例及其可定位 AC、场景、instance 和来源证据。任务包提供这些证据的精确路径、实际工具和 120 秒单命令硬超时。按计划中的 question 和 thresholds 构造结构化 state；每对完整给出前置、角色、顺序操作、决策条件、状态变化、断言、副作用及来源，证据未知明确标 unknown。关联 ID 不同本身不证明业务不同。

对本片全部独立用例对批量调用 `jev_ask`，每对独立判断 `equivalent`、`distinct`、`uncertain`。每道题的 instructions 必须明确指向 state 中该对的路径或双方 ID，不能只靠 questionId 绑定主体；其完整 state 带双方按位置对应的步骤与断言及来源证据。只有每个对应步骤业务含义等价才选择 equivalent。题目、选项和阈值只在 decision-router 的 `references/questions.json` 维护，以本轮计划快照为准。读取完整概率分布；等价概率至少为 0.95 才可自动合并，不同概率严格大于 0.5 时保留为独立用例；合并门槛尚未用本项目标注样本校准，模型概率不等于实测准确率。只有达到等价阈值且证据充分的判断允许进入自动合并，独立业务结果保留，低置信或证据冲突保留为不确定。

worker 仅写 `cases/dedup/results/<taskId>.json` 和任务独占的真实模型响应。回执格式：

```json
{
  "taskId": "以计划为准",
  "sourceHash": "原样复制冻结输入哈希",
  "decisions": [{
    "caseIds": ["CASE-A", "CASE-B"],
    "reason": "对应业务条件及可观察结果的等价或差异依据",
    "probabilities": {"equivalent": 0.99, "distinct": 0.005, "uncertain": 0.005},
    "questionId": "本用例对在原始 answers 中的题目 ID",
    "rawEvidenceRef": "cases/dedup/results/任务ID.raw.json"
  }]
}
```

示例概率仅解释格式，实际回执必须来自该对的真实响应。保存包含题目与用例对关联的原始响应，禁止推断、抄用或手填模型概率。缺工具、传输失败或协议错误时保留真实错误，填写 `probabilities: null`、`error`，最终降级为不确定并保留原用例；这表示去重未能判断，不代表业务等价或不同。任务缺片、遗漏用例对、重复对或输入变更阻断汇总，不用错误降级掩盖未执行任务。

## 3. 唯一协调者自动合并

全部 worker 停止写入后运行 `python3 <prd-to-cases>/scripts/dedup_cases.py apply <runDir>`。脚本核对任务、完整概率及真实响应引用，只合并业务等价且结构可安全保留的用例；组内成员必须两两等价，不能仅凭 A≈B、B≈C 推断 A≈C。同 suite、步骤数及步骤 kind 兼容后按位置映射断言，迁移全部场景、instance、AC、前置、断言及证据；其他业务字段冲突或无法无损迁移时保留为不确定。

协调者不手工删除 ID。脚本保留 sourceCases 与 sourceHash，写入 `cases/dedup-report.json` 的 `mergedInto`、逐对 decisions、理由及 finalHash，并以校验通过的结果更新 cases.json。冻结生成计划和分片回执保持原样，旧 ID 通过映射追踪；合并不改变业务批准状态。重复运行只接受相同输入及结果，输入变化时先归档本轮计划、回执和报告，以 sourceCases 恢复合并前用例并应用新增修改，再重新计划和判断，保留历轮旧 ID 的追踪依据。

## 4. 覆盖与交付

合并后运行 `python3 <prd-to-cases>/scripts/decision_table.py expand <runDir>`，再运行 `verify_all.py <runDir> --cases`。去重报告缺失、过期、未应用或合并丢失引用时阻断出表；生成 dispatch 仅用校验通过且指向现存用例的旧 ID 映射解释 ID 减少。覆盖检查仍核对原始义务、AC、场景与断言，不因合并减少覆盖分母。

评审表渲染器读取有效报告，不确定项保留原用例，主表中编号靠前的用例标题浅黄高亮，批注只标出编号靠后的对应行号。合并记录保存在 dedup-report.json，不增加工作表。人工只需处理不确定项，仍按原流程批准最终评审材料。后续用例增补或修改使报告失效，重新完成本流程后出表。
