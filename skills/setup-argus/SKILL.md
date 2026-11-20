---
name: setup-argus
description: Configures Argus once per project and reuses saved settings for new runs. Use for setup-argus, new-run preparation, Argus doctor, model changes or scoped reset.
---

# 初始化与诊断

先读 [共享契约](../argus/references/contracts.md) 和 [存储规则](references/storage.md)。配置保存在当前 Agent 原生目录的 `argus-model.json`，证据和 run 快照在仓库外个人工作区；setup 不产生项目 Git 改动，不在聊天收集凭据。

## 路由

| 请求 | 入口 |
| --- | --- |
| 新任务：完整验收、独立阶段、缺陷回归 | 下方新 run 复用入口 |
| 恢复已有任务、切换模型或跨 Agent 接管 | [Argus 恢复入口](../argus/references/resume.md)，直接读原快照 |
| 已有 run 的配置调整 | [配置变更路由](../decision-router/references/config-changes.md) |
| 用户显式要求 setup、重配、切换默认模型、reset 或 doctor | [完整 setup 与诊断](references/full-setup.md) |
| 仅配置或测试 MySQL | [MySQL 项目配置](references/storage.md#mysql-项目配置) |

## 新 run 复用入口

创建 run 不等于重新 setup。项目首次使用、当前阶段新增必需项时，由脚本只问缺的那几项；配置齐全时直接创建或复用 run。

1. **确定项目。** 优先复用用户指定或已有测试上下文中的 projectId，传 `--project-id`；无上下文时按存储规则用当前目录匹配。用户提到已有项目但当前目录不同，先只读查找已有项目的非敏感身份，多个候选只询问项目选择。源码路径不是必填。
2. **调用 ensure-run。**

   ```bash
   python3 <本目录>/scripts/host_config.py ensure-run --host <当前宿主> --stage <阶段> \
     [--platform web|mobile|api|both] [--project-id <ID>] [--session-id <ID>] [--new-task] [--answers '<JSON>']
   ```

   阶段取调用方的下一步：用例设计或导入用 `cases`，页面探索用 `explore`，仅生成脚本用 `scripts`，执行用 `execute`，仅缺陷发布用 `publish`。`explore` 和 `execute` 必须带 `--platform`。Codex 自动读取会话 ID，其他宿主传可验证的 `--session-id`；同会话确需独立新任务才加 `--new-task`。
3. **`NEEDS_INPUT`。** 把返回的 `questions` 原样交给 [阻塞问答](references/interaction.md#工具选择) 的真实问答工具，等待实际回答，再带 `--answers '{"<问题id>": "<所选标签或自定义原文>"}'` 重跑。每轮最多三个问题；确认的答案立即保存，部分回答也会保留。`guides` 中的项（如模型逐角色自定义）按所指文档完成并保存后重跑。
4. **`READY`。** 把返回的 runId 与 runConfigHash 写入 manifest，保存调用回执。`sessionRunReused: true` 表示同会话已有 run，以返回的 runId 为准。`privateFiles` 中 `blocking: true` 且非 `FILLED` 的文件，只告知绝对路径与缺失字段名，等用户确认已填好；MySQL 不阻断不查库的用例。然后直接进入调用方的下一阶段。
5. **`BLOCKED`。** 依据 stage 与 reason 排查本地配置，不把未知错误解释为缺少项目路径。

READY 之后不重复问卷、完整宿主扫描、MySQL 连接、浏览器 smoke 或表格探测。Playwright、Appium、ego、TLC 等依赖在首次实际使用时按 [Playwright](references/playwright.md)、[Appium](references/appium.md)、[ego](references/ego.md)、[TLC](references/tlc.md) 引导检查，缺失时只补该依赖，安装前取得授权。旧 run 的审批、执行结果和 READY 状态不复制为本轮证据；本轮人工用例评审照常执行。

复用成功只简要展示项目、runId、快照位置和「沿用已保存配置」；有新保存的选择再列出相关项。

## 通用规则

- 只通过 host_config.py 的锁与原子写入保存配置，不手写配置绕过校验；已有快照不可变。
- 保存已确认的设置但暂不启动测试时用 `--init --config-only --overrides/--project-overrides`，不预建空壳 run。
- 新 run 自动清理同项目超过 7 天的零收益空壳 run 与孤立会话映射（`ARGUS_AUTO_PRUNE_HOURS` 调整，`ARGUS_AUTO_PRUNE=0` 关闭）；手动清理先运行 `python3 <本目录>/scripts/prune_runs.py --format markdown` 预览，确认后加 `--apply`。
- 展示格式与 setup 可写产物见 [结果展示与产物边界](references/report.md)。
