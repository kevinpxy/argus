# 独立语义去重

全部生成分片合并、遗漏补齐后，评审表生成前，由独立去重 Agent 判断业务等价性。沿用冻结的 reasoning 角色配置启动独立会话，生成 Agent 不兼任本轮去重判断；协调者独占计划、最终用例和报告的写入。标题和场景相同用于定位关联，不足以证明可合并。

## 1. 冻结并分片

协调者运行 `python3 <prd-to-cases>/scripts/dedup_cases.py plan <runDir> --batch-size 40`。脚本不创建模型进程，实际 Agent 由宿主调度。计划写入 `cases/dedup/plan.json`，冻结 `sourceCases`、`sourceHash`、集中题目、阈值与版本化 `screeningPolicy`，自动封存 `planHash`。所有无序用例对（包括跨生成分片）恰好属于 `screenedPairs`、`reusedPairs` 或 `tasks[].casePairs` 之一；遗漏、重复、未知对或封存内容变化均阻断 apply/check。`counts` 同时记录总对数、预筛保留数、复用数和本轮模型候选数。

确定性预筛只复用现有无损合并约束：suite 或其他不可合并的元数据冲突、步骤数量/kind 不兼容、已评审状态等。每对做无副作用的结构检查；只有现有合并器确定不能无损合并时才省略模型判断，原用例保留，记录 `disposition: uncertain` 和结构原因，明确“未判断语义等价”。`review` 中的展示文案及来源映射不参与预筛，避免仅因 caseId/步骤 ID 不同而排除候选。标题、场景 ID、优先级、动作字面相似度和低相似度分数均不能证明业务不同；这些条件不排除不同表达的重复项。调整合并约束时同步递增脚本中的 `screeningPolicy.version`，使旧判断失效。零条或一条用例同样运行 plan 和 apply，生成完整记录。

有任务时，用 `scheduler.py <runDir>/cases/dedup/queue/plan.json <runDir>/cases/dedup/queue/state.json prepare --source <runDir>/cases/dedup/plan.json --run-id <runId> --host-slots <实测可用槽位数>` 建立持久队列，遵守冻结预算上限；零任务直接 apply。随后按[共享调度](../../argus/references/scheduling.md#所有子-agent-的派发规则)在等待前派满实际可用槽位，完成即补位。taskId、输入哈希、独占输出、真实开始/结束和重派结果由协调者登记；不受执行阶段 parallelEnabled 限制。并行只分配判断，不允许多个 worker 写 cases.json。审计仍覆盖平方规模的全部用例对，只有待判断候选进入 worker；batch-size 控制单次判断包大小。规划前先用 `timing.py <runDir> stamp --stage dedup --event start` 打开阶段，apply/check 完成后用 `stamp --stage dedup --event end` 关闭；队列子区间不会覆盖这个外层区间。用 `timing.py <runDir> run --stage dedup --exec python3 <prd-to-cases>/scripts/dedup_cases.py apply <runDir>` 记录实际汇总命令耗时，模型任务的真实起止仍由持久队列登记；不能将汇总命令耗时冒充整个语义判断墙钟。记录实际候选数与耗时，不承诺固定提速比例。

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

全部 worker 停止写入后运行 `python3 <prd-to-cases>/scripts/dedup_cases.py apply <runDir>`。脚本核对任务、完整概率及真实响应引用，只合并业务等价且结构可安全保留的用例；组内成员必须两两等价，不能仅凭 A≈B、B≈C 推断 A≈C。同 suite、步骤数及步骤 kind 兼容后按位置映射断言，迁移全部场景、instance、AC、前置、断言及证据；其他业务字段冲突或无法无损迁移时保留为不确定。用例附带 `review` 时，仅在展示文案兼容且来源映射可完整迁移时合并：步骤映射到合并后的 ID，断言映射到最终索引，合并后的展示来源、禁用词和行数预算重新检查；展示文案不兼容时保留独立用例，不丢弃或擅自重写摘要。

协调者不手工删除 ID。脚本保留 sourceCases 与 sourceHash，写入 `cases/dedup-report.json` 的 `mergedInto`、逐对 decisions、理由及 finalHash，并以校验通过的结果更新 cases.json。冻结生成计划和分片回执保持原样，旧 ID 通过映射追踪；合并不改变业务批准状态。输入、题目、阈值和策略均未变化时，plan 原样返回已有计划，不创建新任务、不重写回执；已有模型回执仍会校验，已应用结果还需 check 通过。继续使用同一持久队列恢复已完成任务，不再次派发。

输入变化后，plan 自动将旧计划与报告保存在 `cases/dedup/history/<原计划内容哈希>.*.json`（计划为 `<哈希>.json`，报告为 `<哈希>.report.json`），保留旧任务和原始模型回执。每对复用键包含双方完整用例内容、集中题目、阈值和预筛策略；只有通过校验且带真实概率的原任务判断可复用，模型失败记录不复用。只修改一条用例时，其余未变化用例之间的判断复用；新增用例仅产生与新增项有关的候选，删除用例不会留下未知对。顺序变化可复用同一无序对。

`reusedPairs` 只引用原冻结计划及原任务，不复制概率作为可信缓存。计划封存原快照、任务回执和原始模型响应的内容哈希；plan/apply/check 每次重新核对来源、双方内容、题目、阈值、策略、完整概率与原始模型回执，并拒绝出界路径或指向 run 外的软链接。原始回执缺失、变更或概率不一致均阻断，不降级为“已判断”。本轮任务 ID 包含输入、策略和候选分片修订，避免覆盖旧回执。增量计划需使用新的持久队列路径，旧队列及已完成记录保留。

如果当前 cases.json 已是合并结果，编辑前先从上轮 `sourceCases` 恢复合并前用例再应用新增修改，保留历轮旧 ID 的追踪依据。题目、阈值或策略变化且仍使用合并结果时，脚本阻断并要求恢复 sourceCases；不能把已丢失独立 ID 的合并结果当作原始输入重新判断。

## 4. 覆盖与交付

合并后运行 `python3 <prd-to-cases>/scripts/decision_table.py expand <runDir>`，再运行 `verify_all.py <runDir> --cases`。去重报告缺失、过期、未应用或合并丢失引用时阻断出表；生成 dispatch 仅用校验通过且指向现存用例的旧 ID 映射解释 ID 减少。覆盖检查仍核对原始义务、AC、场景与断言，不因合并减少覆盖分母。

评审表渲染器读取有效报告，不确定项保留原用例。带 `screeningRule` 的结构预筛记录只在 `dedup-report.json` 留档。其余不确定关系在主表较靠前的标题上标浅黄，有模型概率的显示「疑似重复项」，缺少模型概率的显示「语义判重未完成」。同一标题的批注按提示类型汇总全部对应行号。人工按批注处理待确认关系，再按原流程批准评审材料。后续用例增补或修改使报告失效，重新完成本流程后出表。
