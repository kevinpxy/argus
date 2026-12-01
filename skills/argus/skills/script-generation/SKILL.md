---
name: argus-script-generation
description: 按批准用例和已验证地图生成、发布测试脚本并绑定执行入口，支持恢复未完成任务。用于 Argus 脚本阶段，或用户只要求生成测试脚本时；只生成脚本时交付即结束。
---

# 脚本生成

目标是让**真实 runner 发现的测试标题与批准用例逐字一致**，每条用例绑定一个已发布的执行入口。生成或 discovery 成功不代表测试通过。

任务切分见 [脚本模块维护契约](../../references/script-modules.md)，派发见 [调度](../../references/scheduling.md)，发布与路径见 [产物生命周期](../../references/lifecycle.md)，通用规则在 [共享契约](../../references/contracts.md)，用到哪条读哪节。协调者负责队列、派发、回执校验、发布、discovery 和绑定。`script_generation` worker 只实现分配的文件，不访问业务目标、不自行探索、不改用例期望值。独立调用时按 [工作流组合](../../references/workflows.md) 补齐前置；只要脚本时完成门禁即结束，不进入业务执行。

## 步骤

1. **确认已评审。** `phase_gate.py <runDir> --phase review` 必须 PASSED。未批准就写脚本，等于对着会被改的用例写。
2. **写计划。** `cases/scripts/plan.json` 为 `{schemaVersion, runId, approvedCasesHash, tasks:[{taskId, caseIds, specFile, notesFile}]}`。一个任务一个独占文件；共享模块任务 `caseIds=[]`，先发布，消费者用 dependsOn 和 `dependencyHashes` 依赖它。用例再变，`approvedCasesHash` 失配，计划作废。有前置的用例在任务中写 `preconditionKinds`，如 `{"C1":["state","data"]}`，用法见 [数据条件断言](#数据条件断言)。
3. **等地图。** UI spec 要等 [页面探索](../page-exploration/SKILL.md) 交付该 spec 全部 caseIds 的 PASSED 回执和固定快照。依赖就绪即派发，其他页面继续探索。纯 API 没有页面依赖。
4. **派发。** 按调度契约领取任务，用 [脚本生成提示词](../../references/agents.md#脚本生成) 派 `script_generation`。worker 输入只含本任务的批准用例、必要契约、依赖和地图证据。未配置预算时每任务默认 10 分钟、复杂组 15 分钟、shell 最多 6 次。缺定位信息找探索协调者；用例本身有误回 prd-to-cases 重新评审。
5. **收回执并发布。** 每任务写 `cases/scripts/<taskId>/result.json`，含 `runId`、`planHash`、`taskId`、`specFileHash`、`caseIds`、`discoveredTitles`。移动端任务先做[发布前检查](#发布前检查)。完成一个就按生命周期 publish 一个，源 spec 和回执保留。
6. **绑定并核对。** 全部发布后用 `lifecycle.py bind` 生成 `cases/execution-cases.json`，再用 runner `--list` 写 discovery，然后运行：
   ```bash
   python3 <argus>/scripts/phase_gate.py <runDir> --phase scripts
   ```

完成标准是 scripts 门禁 PASSED。它要求回执齐全、`approvedCasesHash` 与当前用例一致、discovery 不多不少覆盖全部批准用例，并且脚本生成时间晚于人工批准。UI 用例还要 cases 门禁的全量地图 check 通过。

## 移动端脚本

- **就地准备。** 验证入口或首次进入时从入口进入；已在目标页或其子页/弹窗时只退回目标页并就地清空输入、恢复默认筛选（含单跑默认值）。
- **复用只读前置状态。** 连续只读用例用 `mobile_state.ensure(...)`（见[搭建与发现](../../../mobile-e2e-test/references/harness.md#搭建与发现)）复用同一账号/租户下已打开的结果页、详情页及稳定画面快照，并以原生定位器核对页面锚点；会改动页面状态的用例传 `keep=False`。依赖特定数据的用例优先由 `precondition_ids` 或已复用状态尽早判定。
- **执行验收动作。** 按批准用例执行搜索、刷新、失败重试或计时。通过本次请求的响应或对应的 UI 状态变化确认操作完成。计时用例从没有上次结果的页面开始（如重新进入的空态），或等本次请求的加载态出现再消失；时钟紧贴动作启动，定位控件、输入和收键盘放在计时之前。页面上残留旧列表时，「结果已出现」会立即成立，测得的是旧画面。
- **展示与交互断言。** 协调者派发前按批准预期把适用检查写入任务的 `mobileChecks`，例如 `{"C1":[{"index":0,"kind":"exact_text"}]}`，索引从 0 开始。worker 按计划顺序生成[展示断言](../../../mobile-e2e-test/references/assertions.md#文案遮挡与对齐)。先确认目标记录和触发状态，缺数据或无法观察时记 BLOCKED。
- **保留操作现场。** 保留用户的操作顺序。辅助函数需要绕行时，在额外动作前留截图或录屏时间点，供[主动观察](../../../mobile-e2e-test/references/assertions.md#主动观察用户操作)复核。
- **网络观测与故障用例。** 按 [搭建与发现](../../../mobile-e2e-test/references/harness.md#搭建与发现) 编写完整步骤、断言和能力标记，并按 [网络规则](../../../mobile-e2e-test/references/network.md#1-写规则) 写出 `<runDir>/network-rules.json`。

页面切换、弹窗关闭、值变化与收键盘用[定位、输入与列表](../../../mobile-e2e-test/references/harness.md#定位输入与列表)中的 `mobile_kit` 工具，固定 sleep 与循环轮询 `page_source` 以 `discover.py` 输出为准。滚动等待可见项标识变化或到达列表末尾。优先用地图中的原生定位器，确需完整层级时，同一稳定画面取一次并复用。途经页入口（如登录后切到「工作台」Tab）同样取地图中验证过唯一的定位器：同一文字常同时出现在标题、Tab 和卡片里，入口失败会让用例止步于被测页之前。

### 发布前检查

协调者逐项核对展示断言。用替身 driver 跑实际测试入口，保持前置状态和操作顺序，只改变被检查的值或位置。正确样本通过、对应反例失败后再发布。同类断言可复用反例，在 `notesFile` 记录入口和结果。

对复用前置状态的脚本，用替身 driver 验证单跑和连续执行。在 `notesFile` 记录命令与结果，确认可复用时省掉重复动作、失效时重建前置状态、验收动作照常执行。真机复测时，用 Appium 命令或网络证据核对实际点击和请求。

## 数据条件断言

协调者按 [前置数据证据](../../references/contracts.md#前置数据证据) 标注前置类型，标为 `data` 的用例这样生成断言：

- 脚本读取 `evidence/preconditions/<caseId>.json` 的记录 ID（移动端见[搭建与发现](../../../mobile-e2e-test/references/harness.md#搭建与发现)，Web 见[前置记录 ID](../../../web-e2e-test/references/harness.md#前置记录-id)），与结果中的业务 ID（如卡片 resource-id 中的主键、接口响应的 id）比较：应出现的逐个确认存在，应排除的逐个确认不存在。比对前收齐全部结果（滚动到列表末尾），只看首屏会漏掉排在后面的记录。
- 涉及新增、提交、审批或状态流转且需只读数据库核验时，脚本保存本次产生的业务 ID 与页面展示状态，供 SQL agent 核对落库数据与页面状态一致。
- 断言要在预期被违反时失败。检查页面从不展示的字样，或前一步已保证为真的 `assert a or b`，在违规时照样通过。
- 发布前用替身数据跑反例：把应排除的 ID 放进结果，或去掉应出现的 ID，测试都要失败，结果记入 notesFile。

## 多角色业务链

用例涉及多个登录角色时，按 [多角色用例编排](../../references/multi-role.md) 把步骤 DAG、批次和账号核查写进 notesFile，一个 caseId 生成一个 test，依赖编译成 `await` 和批次。分支失败要让 runner 报失败或 blocked，捕获错误后正常返回会被误报 passed。发布前按该文档的验收检查审查。

## 失效与恢复

- 用例、输入或相关地图失效时，停止受影响 worker，保留旧产物，按新计划重新校验和生成。无关且仍有效的产物复用。
- 恢复先核对输入哈希、队列和真实 worker 状态，不因超时重复派发。
- 生成代码不连业务数据库；公共 DB 断言 helper 可作共享任务生成，实际核验留到执行阶段。
- 记录生成、等待、重试和发布的真实耗时；清理只走生命周期入口。
