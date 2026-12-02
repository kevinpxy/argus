---
name: setup-argus
description: Prepares Argus for a project once, then readies each new run by asking only for the settings its stage still lacks. Use when argus starts a new run or stage, or when someone asks for Argus setup, doctor, a default-model change or a reset.
---

# 初始化与诊断

目标只有一个：**每个项目只配置一次，之后每个新 run 只补当前阶段缺的设置，然后直接进入下一阶段。** 配置保存在当前 Agent 原生目录的 `argus-model.json`，run 快照和证据在仓库外的个人工作区；项目 Git 状态保持原样，凭据由用户在本机私有文件里填写。

| 请求 | 入口 |
| --- | --- |
| 新任务：完整验收、独立阶段、缺陷回归 | 下方四步 |
| 恢复已有任务、切换模型或跨 Agent 接管 | [Argus 恢复入口](../argus/references/resume.md)，直接读原快照 |
| 已有 run 的配置调整 | [配置变更路由](../decision-router/references/config-changes.md) |
| 显式要求 setup、重配、切换默认模型、reset 或 doctor | [完整 setup 与诊断](references/full-setup.md) |
| 仅配置或测试 MySQL | [MySQL 项目配置](../argus/references/mysql.md#mysql-项目配置) |

## 1. 确定项目

优先复用用户指定或已有测试上下文中的 projectId，作为 `--project-id` 传入；没有上下文时按 [存储规则](references/storage.md) 用当前目录匹配。用户提到的已有项目与当前目录不同时，先只读查找该项目的非敏感身份，有多个候选时只问项目选择。源码路径可以省略。

完成条件：得到一个 projectId，或确认按当前目录建立项目身份。

## 2. 调用 ensure-run

需先汇总偏好、私有文件与依赖缺口（含 `--skills performance,security`）时，只读运行 `host_config.py preflight --host <当前宿主> --stage <阶段> [--platform <平台>] [--skills <技能>]` 并按 `recommendedAction` 处理。登记或复用 run 运行：

```bash
python3 <本目录>/scripts/host_config.py ensure-run --host <当前宿主> --stage <阶段> \
  --suite <用例方案> [--platform web|mobile|api|both] [--device android|ios] [--mode full|regression] [--skills <技能>] [--case-format xlsx|xmind|csv] [--project-id <ID>] [--session-id <ID> | --run-id <ID>] [--new-task] [--answers '<JSON>']
```

`--suite` 取需求或功能名，同一需求的用例设计、各端执行和回归都用同一个名称，新建 run 时必填，续接已有 run 时可省略。阶段取调用方的下一步：用例设计或导入 `cases`，页面探索 `explore`，仅生成脚本 `scripts`，执行 `execute`，仅发布缺陷 `publish`。`explore` 和 `execute` 带上 `--platform`；移动端指定具体端时加 `--device android|ios`，缺陷回归加 `--mode regression` 供产物视图归组。单次改格式加 `--case-format`（仅作用于新 run）。同一任务的各阶段复用同一个 run：Codex 自动读取会话 ID；其他宿主能拿到可验证的会话 ID 时传 `--session-id`，否则首次调用后把返回的 runId 作为 `--run-id` 传给后续阶段。同一会话开始独立新任务时加 `--new-task`（不与 `--run-id` 同用）。非 Codex 宿主能从会话信息确认本轮模型与强度时加 `--session-model`/`--session-effort`，未传记为 unknown。

返回的 `status` 决定下一步：`NEEDS_INPUT` 进第 3 步，`READY` 进第 4 步，`BLOCKED` 时按返回的 stage 与 reason 排查本地配置。

## 3. 补齐缺项

按 [本机配置页优先](references/interaction.md#本机配置页优先默认) 分流：存在阻断型私有文件缺口或用户选本机配置页时运行 `configUi.webFormCommand`；仅缺非敏感设置时把 `questions` 交给宿主真实问答工具，带 `--answers '{"<问题id>": "<所选标签或自定义原文>"}'`（不便内联时传私有 JSON 文件路径）回到第 2 步。`guides` 中的项完成后回到第 2 步。

完成条件：ensure-run 返回 READY。

## 4. 交付 run

ensure-run 已在 `manifestPath` 写好 run 身份（runId、projectId、runConfigHash，带 `--platform` 时含 platforms），已有 manifest 保持原样；`sessionRunReused: true` 表示复用了已有 run，以返回的 runId 为准。`suiteRuns` 列出同方案下已有用例的 run（新到旧），换端或回归时从中选来源 run 写入 `manifest.source.reusedFrom`。`strayEntries` 列出 projectDir 根目录下约定之外的条目，产物只写进 run 目录，这些条目交给用户处理。`privateFiles` 中 `blocking: true` 且状态不是 `FILLED` 的文件，按 [本机配置页优先](references/interaction.md#本机配置页优先默认) 补齐并校验通过；MySQL 只影响需要查库的用例。

向用户简要展示项目、runId、快照位置和「沿用已保存配置」，并列出本轮新保存的选择，然后直接进入调用方的下一阶段。Playwright、Appium、TLC 等依赖在首次实际使用时按 [Playwright](../web-e2e-test/references/playwright.md)、[Appium](../mobile-e2e-test/references/appium.md)、[TLC](../argus/skills/formal-verification/SKILL.md) 引导检查，只补缺的那一项，安装前取得授权。

完成条件：阻断型私有文件已确认填好，调用方已进入下一阶段。

## 保存与清理

- 配置只经 host_config.py 写入：run 由 ensure-run 创建，只保存设置而暂不启动测试时用 `save`，参数见 [配置规范](references/config.md#结构与保存)。
- 新 run 自动清理同项目超过 7 天的零收益空壳 run 与孤立会话映射（`ARGUS_AUTO_PRUNE_HOURS` 调整时长，`ARGUS_AUTO_PRUNE=0` 关闭）。手动清理先运行 `python3 <本目录>/scripts/prune_runs.py --format markdown` 预览，确认后加 `--apply`。
- 旧版平铺的 `runs/<runId>` 按 [布局迁移](references/storage.md#布局迁移) 归入用例方案。
