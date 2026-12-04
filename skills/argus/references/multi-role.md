# Web 多角色用例编排

审批、会签、通知这类跨角色业务链的设计、生成与执行约定。scheduler 只调度用例任务，不执行用例内部的步骤 DAG；生成 Agent 把依赖编译成测试代码，由 Playwright 执行。

## 术语

| 名称 | 职责与边界 |
|---|---|
| Runner | Playwright Test 运行器，启动 worker 并汇总结果；不是 Argus Agent，不为单个用例专门启动 |
| Playwright worker | Runner 的测试进程；一条跨角色业务链作为一个完整 test 交给一个 worker |
| Browser Context | worker 内的独立会话；每个角色实例独占 Context 和登录态，生命周期限于当前用例 |
| Page | 角色 Context 内的标签页；同一 Context 的多个 Page 共享身份 |
| Agent / 生成 worker | 生成、校验脚本的智能体；与 Playwright worker 区分 |

**一条链一个 test。** 完整链保留一个 caseId；每个必需 matrixId、attempt 对应一个 test 和一个结果，不按角色拆测试、队列任务或结果。各角色用 `browser.newContext()` 建 Context 和 Page，切换时保留各自登录态，不退出重登。不同用例不复用角色 Context、认证状态或可变业务数据。

## 步骤计划与依赖

1. **写步骤表。** 脚本生成前在任务 notesFile 中按 caseId 记录：节点 ID、原步骤 ID 或断言位置、角色实例（脱敏别名）、操作或断言、所需/产生的业务状态、dependsOn、读写资源、batchId、并行安全依据或待确认原因。节点 ID 在用例内唯一，每个节点都能追溯到批准用例。
2. **核依赖。** 依赖必须存在、无自依赖或环、覆盖全部批准步骤与断言。依赖不确定就按批准顺序串行并写明原因；业务预期不明确回用例评审。等待用可观察业务状态，不用固定 sleep。
3. **排批次。** 按拓扑序分批。只有全部前置 passed、彼此无依赖、不争用同一 Page、可变数据或互斥资源，且业务允许同时操作的节点才同批。`Promise.all` 只用于独立动作；需要完整记录分支失败时用 `Promise.allSettled`，等已启动分支全部结束再进下一批或 teardown。
4. **失败只阻断后继。** 一个分支失败时保留无关分支结果，阻断依赖它的后继，不自动重试。

| 节点 | 角色 | 操作/断言 | dependsOn | 批次 |
|---|---|---|---|---|
| submit | 申请人 | 创建并提交申请 | 无 | B1 |
| pending | 申请人 | 确认待审批，保存单号 | submit | B2 |
| approve | 审批人 | 按单号打开并通过 | pending | B3 |
| approved | 审批人 | 确认已通过 | approve | B4 |
| applicant-result | 申请人 | 查看通过结果 | approved | B5 |
| copied-notice | 抄送人 | 查看审批通知 | approved | B5 |

最后两项只在互不修改状态时同批；查看会改共享已读状态就串行，通知检查改为 B6。单号在 test 内存中传递。

## 账号、证据与收尾

- **账号。** accountRequirements 按角色实例列全；同角色多账号重复列相同 role/tenant，按顺序映射 `binding.accountRefs`。各实例身份互异由 `execution.py` 冻结和 runner 内存核对保证，以脚本输出为准；重复绑定就阻断交协调者，不直接运行。同角色账号少于实例数时按 [账号池](execution-planning.md#账号池) 补账号；没有完整可用组合就 blocked 或等待，不共享账号抢会话。
- **租约。** 建 Context 前确认 binding 覆盖全部角色账号及资源。租约持有到全部 Context 关闭。用例内并行不扩大冻结资源或授权，Context 数不计 worker 槽位。
- **步骤明细。** 每个 attempt 的步骤明细存隔离证据目录，由 results.json 的 evidence 引用。每节点记录 caseId、matrixId、attempt、脱敏角色、Context 别名、节点 ID、原步骤引用、dependsOn、batchId、起止时间、状态、脱敏错误和证据。blocked 节点时间为 null 并列出阻断前置；已启动后取消记 cancelled。
- **脱敏。** 凭据、Cookie、Authorization、token、storageState 不进日志、报告或附件。登录阶段关闭截图、trace 和网络正文采集；已认证 trace 只在确认移除认证信息后保留，否则记 evidence_missing。
- **判定。** 全部必需节点及断言 passed 且证据齐全，整条才 passed。断言失败记 failed，基础设施故障记 error，前置缺失记 blocked，取消记 cancelled。步骤数、角色数不进通过分母。
- **收尾。** 正常、失败、取消都先安全采证，再在 test 级 finally 或 fixture teardown 关闭所有已建 Context（含部分初始化失败），逐项记录关闭失败。业务数据按登记的精确 ID 回收；会话未证实停止不释放租约。

计划沿用 notesFile，运行明细沿用 evidence，不给 cases.json、脚本 plan/result 或 execution-cases.json 加必填字段。通用门禁不自动证明 DAG、并行安全或脱敏有效，须核对实际脚本和执行证据。

## 验收检查

交付多角色脚本时核对。业务验收通过只来自真实执行，discovery 和模拟调度不算。

1. 完整链只发现一个测试入口；同一 worker 的两个 Context 同时保留登录态。
2. 提交、待审批确认、审批、通过确认、申请人核对严格按依赖执行，断言不提前。
3. 独立角色检查同批执行，证据时间区间实际重叠；加依赖后按序执行。
4. 注入前置失败后，后继 blocked，无关分支结果保留，整条不通过。
5. 附件不含凭据；成功、失败、取消及部分初始化失败都关闭已建 Context，数据清理及缺口有记录。
6. 增加角色不增加 worker 或结果条数。
