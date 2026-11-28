# 结构化设置问答

本文是 Argus 阻塞问答的唯一规则来源。`host_config.py ensure-run` 返回的设置问题，以及测试中缺失必需信息或产物时，均用宿主的真实问答工具向用户询问并等待提供；用户只选选项或用自然语言回答，JSON、问题 ID 和 CLI 参数由 Agent 处理。doctor 只读，不提问。

## 问题去重与恢复

去重和暂存由 ensure-run 负责：已明确保存的值（包括 `false`）不再提问，推荐项和默认值仍需回答；依赖后续轮次的中间回答暂存在 `projectDir/setup-answers.json`。中断或部分回答后重跑 ensure-run，它只返回仍缺的问题。修改已保存的设置走 [完整 setup](full-setup.md) 或 [配置变更路由](../../decision-router/references/config-changes.md)。

## 每轮等待实际回答

每轮提问都是阻塞检查点：setup 和调用它的主流程一起暂停，实际回答到达后再继续探测、写配置、运行或发布。回答只来自用户实际提交的内容；未提交、空结果、超时和取消都算未回答。推荐项在用户明确选择或已接受「全部采用默认」时才应用。回答冲突或所选模型无法验证时只问冲突项；用户取消时保留旧配置并结束本轮。

## 工具选择

可用性以本轮实际暴露的工具 Schema 和当前模式限制为准，策略不允许用于本问题的工具按不可用处理。

1. **同步选择工具优先。** 即能展示选项并在本轮返回所选项的工具，按本轮工具 Schema 识别：Codex 是 `request_user_input`（`header`、`id`、`question`、对象形式的 `options`），Claude Code 是 `AskUserQuestion`；其他宿主暴露同类工具时同样优先用。ensure-run 返回的 `header`、`question`、`options` 按该工具的 Schema 映射，推荐项已排第一。每轮最多三个问题，宿主限制更低时从其限制；没有多选时分步问。
2. **异步工具兜底。** 同步工具不可用时才用 `request_user_input_async` 或宿主等价工具：问题放 `title`，选项用字符串数组。`accepted: true` 只表示已提交，回答需另行读取；宿主支持等待时留在当前轮（每次最多 60 秒），否则交回控制并说明「问题已提交，等待你的回复」。
3. **参数校验失败。** 保留已有回答，按报错和实际 Schema 修正参数后重试；工具仍视为可用。
4. **文本兜底。** 所有结构化工具都不可用时，才在最终答复列出编号选项，写明真实的不可用原因和「setup 已暂停，等待你的选择」，然后结束本轮。

名称、链接等自由文本同样用真实输入工具收集。

## 问答顺序

ensure-run 只返回当前阶段缺的问题，依赖上一轮的问题放到后面的轮次：

| 问题 ID | 适用阶段 | 保存位置 |
| --- | --- | --- |
| `model_mapping` | cases、explore、scripts、execute | `roles`、`defaultEffort` |
| `case_format` | cases | 项目 `caseFormat` |
| `human_case_review` | explore、scripts、execute | 项目 `execution.requireHumanCaseReview` |
| `parallel_enabled` | execute | 项目 `execution.parallelEnabled` |
| Bug 问卷 | execute、publish | 项目 `delivery`、`bugPublisher` |

**模型自定义。** 选「逐角色自定义」后 ensure-run 返回 `guides`，按 [自定义映射](models.md#自定义映射) 提问，用 `host_config.py save --overrides` 保存后重跑 ensure-run。

**Bug 记录通道。** 复用 setup 已选格式；首次需要本地表格且缺格式时，请用户单选。问卷由 [bug-questions.json](bug-questions.json) 定义、`bug_questions.py` 逐层展开，含义见 [通道规范](../../bug-reporter/references/channels.md)。向用户显示表格平台名，技术通道留在内部配置。问卷完成只代表选项已收集，通道仍为 NOT_VERIFIED，发布阶段才检查所选平台的 CLI、身份、权限与读回。

**私有文件。** 测试目标和账号密码由用户在 [Web 私有配置](storage.md#web-私有配置) 等本机文件中填写，只问是否已填好。默认答案只来自 Argus 保存的配置，项目的 Playwright 配置、`.env` 和共享账号都不算。

## 回复后的恢复

每项回答只作用于自己的问题。已有 manifest 时，暂停期间标 awaiting_user 并保存当前问题与阶段，恢复后沿用原 run 和已完成的步骤。
