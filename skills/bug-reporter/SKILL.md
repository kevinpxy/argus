---
name: bug-reporter
description: Publishes test summaries and confirmed bugs to the selected table. Use when an E2E run finishes, a bug table needs creation, bugs need triage or deduplication, or publication needs recovery.
---

# Bug 记录与交付

目标是把确认的产品缺陷和每次测试汇总写进用户选定的在线或本地表格，并读回证明已落表。通用规则在 [共享契约](../argus/references/contracts.md)，文件位置在 [私有工作区](../setup-argus/references/storage.md)，表格列、通道与回退在 [表格通道与回退](references/channels.md)，用到哪条读哪节。

执行后读取本 run 的结果和来源版本。单独登记缺陷时带上相关 attempt 和复现证据。移动端同时读取 `evidence/interaction-review.json` 中的发现与限制。用例全部通过且无附带发现时，从第 3 步开始。配置、表格和恢复记录都在仓库外；本地表格是正式交付选项，与在线同级。

## 1. 分类并复现失败

- 复现后按 decision-router 失败归因分类。
- 产品缺陷建立 Bug。环境/数据问题和 unknown 单独保留，只有产品缺陷进 Bug 表。
- 测试脚本问题按[重试纪律](../argus/references/gates.md#重试纪律第-5-阶段每次失败后)修复并重跑，按重跑结果记状态；修复额度用完仍是脚本问题时记 error 并写明原因。
- 每条最终失败的用例定一个归因：产品缺陷关联 bugId，环境/数据/待复现写一句复测要点（现象与卡在哪一步），供测试人员人工复测。
- 附带发现关联观察到它的用例、操作顺序与现场证据。能复现且能说明对用户的具体影响时，写清依据（例如控件承诺的行为与实际结果），即使 PRD 未提及也单独建 Bug。保留原用例结论，缺证据的发现按[报告要求](../argus/references/report.md#reportmd-内容)披露。
- severity 表示影响，priority 表示安排。

## 2. 记录缺陷信息与指纹

- Bug 内部记录项目/模块、版本/环境、AC/场景/用例、前置/复现、预期/实际、首次/最近时间、频率、证据和根因状态。面向用户的 Bug 表只展示 [表格通道与回退](references/channels.md) 指定的列。
- 指纹为项目+环境类别+场景/接口+归一化错误/断言的 SHA-256，不含 runId 或动态订单号。语义近似只作候选，核查后合并。

## 3. 复用或收集交付选择

- 已有选择直接复用。缺项按 [设置问答](../setup-argus/references/interaction.md) 收集目标、操作和回退方式。
- 本地交付不依赖 CLI 或云端权限。

## 4. 准备目标表格

- 新建在授权空间创建 Bug 明细与测试汇总，回读结构和真实链接。现有表读列/枚举/人员/附件并保留人工信息。
- 导入先生成本地表，再执行导入或标 IMPORT_PENDING。
- 创建、保存与读回前不宣称成功。

## 5. 串行写入并读回

- 按目标+指纹单写入者串行查重、增改、上传附件、回读。
- CLI 用参数数组及受保护输入，API 按真实协议，浏览器用本人真实权限。
- 超时先查再重试。Webhook 接受请求/机器人消息不算落表。
- 在线写入后按[发布回执](references/channels.md#执行后的发布回执)保存读回证据，向用户提供表格链接。

## 6. 按所选策略处理权限失败

- 权限失败按 onFailure=ask/local/stop 处理。默认问答选择本地正式交付、换可用在线方式或停止。
- 替代通道不扩大授权，保留私有证据与远端待处理状态，不丢 Bug、不重跑测试。

## 7. 生成并验证本地表格

- 按[本地交付脚本](references/channels.md#本地交付脚本)生成所选表格，向用户提供回执里的本次交付路径。
- 保留人工状态/优先级。表头变更先报告，不清空重建。

## 8. 写入每次测试的汇总

- 每次测试都按 [表格通道与回退](references/channels.md) 的 8 列模板写所选目标的测试汇总。完整 JSON/报告仍保留范围/版本、覆盖/P0、状态计数、未测项、Bug 链接和清理。
- 零 Bug 时提交空缺陷列表。
- 在线写远端汇总，本地写 runs 表。证据真实可访问，私有路径不当共享 URL。

## 完成条件

- 完成：按用户接受的范围验证表格、汇总、证据与回执。
- online 需在线回读，local 可独立正式完成，both 需两边完成。
- 回退本地时单列在线未同步。
- 仍要求在线的任务保持部分完成，LOCAL_COMPLETED 只代表本地。
- 后续仅恢复发布并查重。
