---
name: argus-script-generation
description: 按批准用例和已验证地图生成、发布测试脚本并绑定执行入口，支持恢复未完成任务。用于 Argus 脚本阶段，或用户只要求生成测试脚本时；只生成脚本时交付即结束。
---

# 脚本生成

目标是让**真实 runner 发现的测试标题与批准用例逐字一致**，每条用例绑定一个已发布的执行入口。生成或 discovery 成功不代表测试通过。

任务切分见 [脚本模块维护契约](../../references/script-modules.md)，派发见 [调度](../../references/scheduling.md)，发布与路径见 [产物生命周期](../../references/lifecycle.md)，通用规则在 [共享契约](../../references/contracts.md)，用到哪条读哪节。协调者负责队列、派发、回执校验、发布、discovery 和绑定。generation worker 只实现分配的文件，不访问业务目标、不自行探索、不改用例期望值。独立调用时按 [工作流组合](../../references/workflows.md) 补齐前置；只要脚本时完成门禁即结束，不进入业务执行。

## 步骤

1. **确认已评审。** `phase_gate.py <runDir> --phase review` 必须 PASSED。未批准就写脚本，等于对着会被改的用例写。
2. **写计划。** `cases/scripts/plan.json` 为 `{schemaVersion, runId, approvedCasesHash, tasks:[{taskId, caseIds, specFile, notesFile}]}`。一个任务一个独占文件；共享模块任务 `caseIds=[]`，先发布，消费者用 dependsOn 和 `dependencyHashes` 依赖它。用例再变，`approvedCasesHash` 失配，计划作废。
3. **等地图。** UI spec 要等 [页面探索](../page-exploration/SKILL.md) 交付该 spec 全部 caseIds 的 PASSED 回执和固定快照。依赖就绪即派发，其他页面继续探索。纯 API 没有页面依赖。
4. **派发。** 按调度契约领取任务。worker 输入只含本任务的批准用例、必要契约、依赖和地图证据。未配置预算时每任务默认 10 分钟、复杂组 15 分钟、shell 最多 6 次。缺定位信息找探索协调者；用例本身有误回 prd-to-cases 重新评审。
5. **收回执并发布。** 每任务写 `cases/scripts/<taskId>/result.json`，含 `runId`、`planHash`、`taskId`、`specFileHash`、`caseIds`、`discoveredTitles`。完成一个就按生命周期 publish 一个，源 spec 和回执保留。
6. **绑定并核对。** 全部发布后用 `lifecycle.py bind` 生成 `cases/execution-cases.json`，再用 runner `--list` 写 discovery，然后运行：
   ```bash
   python3 <argus>/scripts/phase_gate.py <runDir> --phase scripts
   ```

完成标准是 scripts 门禁 PASSED。它要求回执齐全、`approvedCasesHash` 与当前用例一致、discovery 不多不少覆盖全部批准用例，并且脚本生成时间晚于人工批准。UI 用例还要 cases 门禁的全量地图 check 通过。

## 多角色业务链

用例涉及多个登录角色时，先按 [多角色用例编排](../../references/multi-role.md) 写步骤 DAG、批次和账号核查到 notesFile。一个 caseId 生成一个 Playwright test，各角色在 test 内持有独立 Context 和 Page。依赖编译成 `await` 和独立批次，不交 scheduler 按角色派发。代码必须覆盖前置失败的 blocked 记录、分支结果收齐、失败传播和所有 Context 的 finally 清理；不能捕获错误后正常返回让 runner 报 passed。发布前按该文档的验收检查审查。

## 失效与恢复

- 用例、输入或相关地图失效时，停止受影响 worker，保留旧产物，按新计划重新校验和生成。无关且仍有效的产物复用。
- 恢复先核对输入哈希、队列和真实 worker 状态，不因超时重复派发。
- 生成代码不连业务数据库；公共 DB 断言 helper 可作共享任务生成，实际核验留到执行阶段。
- 记录生成、等待、重试和发布的真实耗时；清理只走生命周期入口。
