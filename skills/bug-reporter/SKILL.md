---
name: bug-reporter
description: Publishes test summaries and confirmed bugs to a local CSV or Excel table. Use when an E2E run finishes, a bug table needs creation, bugs need triage or deduplication, or publication needs recovery.
---

# Bug 记录与交付

目标是把确认的产品缺陷和每次测试汇总写进本地表格（默认 Excel），并读回证明已落表。通用规则在 [共享契约](../argus/references/contracts.md)，文件位置在 [私有工作区](../setup-argus/references/storage.md)，表格列与本地交付在 [本地表格](references/channels.md)，用到哪条读哪节。

执行后读取本 run 的结果和来源版本。单独登记缺陷时带上相关 attempt 和复现证据。移动端同时读取 `gates/interaction-review.json` 中的发现与限制。用例全部通过且无附带发现时，从第 3 步开始。配置、表格和恢复记录都在仓库外。

## 1. 分类并复现失败

- 复现后按 decision-router 失败归因分类。
- 产品缺陷建立 Bug。环境/数据问题和 unknown 单独保留，只有产品缺陷进 Bug 表。
- 测试脚本问题按[重试纪律](../argus/references/gates.md#重试纪律第-5-阶段每次失败后)修复并重跑，按重跑结果记状态；修复额度用完仍是脚本问题时记 error 并写明原因。
- 每条最终失败的用例定一个归因：产品缺陷关联 bugId，环境/数据/待复现写一句复测要点（现象与卡在哪一步），供测试人员人工复测。
- 附带发现关联观察到它的用例、操作顺序与现场证据。能复现且能说明对用户的具体影响时，写清依据（例如控件承诺的行为与实际结果），即使 PRD 未提及也单独建 Bug。保留原用例结论，缺证据的发现按[报告要求](../argus/references/report.md#reportmd-内容)披露。
- severity 表示影响，priority 表示安排。

## 2. 记录缺陷信息与指纹

- Bug 内部记录项目/模块、版本/环境、AC/场景/用例、前置/复现、预期/实际、首次/最近时间、频率、证据和根因状态。面向用户的 Bug 表只展示 [本地表格](references/channels.md#表格列) 指定的列。
- 指纹为项目+环境类别+场景/接口+归一化错误/断言的 SHA-256，不含 runId 或动态订单号。语义近似只作候选，核查后合并。

## 3. 生成并验证本地表格

- 按[本地交付脚本](references/channels.md#本地交付脚本)生成 Bug 明细与测试汇总，向用户提供回执里的本次交付路径。
- 每次测试都写一行测试汇总，零 Bug 时提交空缺陷列表。完整 JSON/报告仍保留范围/版本、覆盖/P0、状态计数、未测项和清理。

完成条件：脚本返回 `LOCAL_COMPLETED`，且 `phase_gate.py <runDir> --phase delivery` 通过。
