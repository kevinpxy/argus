---
name: decision-router
description: Host-side routing rules for Argus semantic judgments - platform selection, on-demand formal verification, run config changes, and failure classification. Use when Argus or a sub-skill needs one of these routing decisions.
---

# 路由判断

## 输入与必读规则

读 [共享契约](../argus/references/contracts.md)。平台选择按 [平台路由](references/platform-routing.md)，形式化适用性按 [形式化路由](references/formal-routing.md)，已有 run 的配置调整按 [配置变更路由](references/config-changes.md)。所有判断由当前宿主完成，不调用外部判断服务。

## 判断规则

- 先用确定性证据：用户明确范围、直接调用的技能、项目工程与产物、脚本校验结果。能由代码、比较或断言得出的结论不做语义判断。
- 每个判断绑定明确的 AC/场景/用例 ID 与可定位证据；缺证据写 unknown，不猜测。
- 证据不足或冲突时补充针对性证据；仍不明确写 `needs_clarification` 并只阻塞依赖该判断的步骤。
- 判断不能扩大授权、豁免 P0、替代人工审批或业务断言。

## 失败归因

按 product / test / environment / data / flaky / unknown 分类。先复现，再看设备、会话、服务、数据和失败步骤；分类必须引用复现证据。同一输入重跑结果不一致才归 flaky。

## 记录

关键路由写入 run：结论、依据证据引用、未决项和后续动作。

## 完成条件

每个判断都有证据支撑的结论，或明确的 unknown / needs_clarification 状态。
