# 结构化设置问答

本文是 Argus 阻塞问答的唯一规则来源。问题集合由脚本给出：新 run 用 `host_config.py ensure-run`，完整 setup 修改已保存设置时按下方问答顺序。Agent 只负责调用宿主的真实问答工具并等待回答，不让用户手写 JSON、内部 ID 或 CLI 参数。只读 doctor 不进入问答。

## 问题去重与恢复

每个设置有稳定问题 ID（`model_mapping`、`human_case_review`、`parallel_enabled`、`web_assistant` 和 [bug-questions.json](bug-questions.json) 中的 ID）。去重由 ensure-run 负责：持久配置中已明确保存的值（包括 `false`）视为已回答，不再返回；默认值和推荐项不算回答。

回答通过 `--answers` 回传，值可以是选项标签、选项值或自定义原文。确认完整的答案立即写入 `argus-model.json`；依赖后续回答的部分（如 Bug 问卷的中间轮）暂存在 `projectDir/setup-answers.json`（0600）。中断、切换会话或部分回答后重跑 ensure-run 即可恢复，只返回仍缺的问题。用户主动要求修改已保存设置时走 [完整 setup](full-setup.md) 或 [配置变更路由](../../decision-router/references/config-changes.md)。

## 每轮选择必须停住

每轮提问都是阻塞检查点。提出问题后立即等待实际回答，暂停 setup 和调用它的主流程；未回答期间不继续探测、不生成后续方案或测试代码、不写配置、不运行测试或发布，也不输出「配置完成」。

推荐项只是可选答案，用户明确选择或已经接受「全部采用默认」才可应用。未提交、工具空结果、超时或取消都不算回答，不按等待时长自动选择。回答冲突或无法验证所选模型时只问冲突项。用户取消时保留旧配置并结束本轮。

## 工具选择

1. 以本轮实际暴露的工具和最高优先级模式限制为准。先检查 `request_user_input`、`AskUserQuestion` 或宿主提供的等价工具的真实 Schema 与使用条件。不要因当前是 Default 模式、工具名称不同或以往会话不可用而推断本轮不可用。工具存在但当前策略不允许用于本问题时，按不可用处理。
   Codex 当前两种工具的参数不同：同步 `request_user_input` 的问题使用 `header`、`id`、`question` 和对象形式的 `options`；异步 `request_user_input_async` 的问题使用 `title` 和可选的字符串数组 `options`。实际调用始终以本轮工具 Schema 为准，不混用字段。
2. 本轮允许同步选择工具时，直接调用它并等待真实回答。Codex 用 `request_user_input`，Claude Code 用 `AskUserQuestion`，二者是宿主替代关系。脚本返回的 `header`、`question`、`options` 可直接映射；推荐项已排在第一。每轮最多三个问题，或遵守更低的宿主限制。没有多选能力时分步选择。
3. 同步工具不存在或当前策略不允许本问题时，才调用允许的 `request_user_input_async` 或宿主等价工具。完整问题放入 `title`，选项用字符串数组。`accepted: true` 只表示请求已接受，不证明用户已回答。宿主支持等待时留在当前轮（每次最多 60 秒），等待期间不探测、不写配置、不重复派发；只有宿主无法保持等待时才交回控制，说明「问题已提交，等待你的回复」。
4. 工具因参数校验失败时，保留已有回答和当前问题，读取错误与实际 Schema，修正参数并重试，不把参数错误归因于工具不可用。
5. 只有所有适用的结构化工具都不存在、被策略禁止或修正后仍无法呈现时，才在最终答复中列出本轮简短编号选项，说明「setup 已暂停，等待你的选择」，并结束本轮。不得虚构工具不可用原因，不打印仿工具 JSON。
6. 读取实际回答，只补问缺项。名称、链接等自由文本也用真实输入工具收集。

## 问答顺序

ensure-run 按下列顺序返回本阶段缺的问题，每轮最多三个，依赖上一轮的问题后置：

| 问题 ID | 适用阶段 | 推荐项 | 保存位置 |
| --- | --- | --- | --- |
| `model_mapping` | cases、explore、scripts、execute | 全部继承当前会话 | `roles`、`defaultEffort` |
| `human_case_review` | explore、scripts、execute | 是 | 项目 `execution.requireHumanCaseReview` |
| `parallel_enabled` | execute | 否 | 项目 `execution.parallelEnabled` |
| `web_assistant` | explore、execute（仅 macOS 的 Web/both） | 仅 Playwright | 项目 `execution.webAssistant` |
| Bug 问卷 | execute、publish | 视通道能力 | 项目 `delivery`、`bugPublisher` |

仅用例设计不问人工评审、目标、账号、并行和 Bug 通道；人工评审未明确时运行值保持 `true`。

**模型自定义分支。** 选择「逐角色自定义」后，ensure-run 返回 `guides`。按 [模型与强度规范](models.md) 展示完整映射表，依次问映射方案、默认推理强度、是否逐角色覆盖强度；映射变化会改变强度候选时先等映射回答。额外输入的模型先验证再接受。确认后用 `host_config.py --init --config-only --overrides '<roles/defaultEffort JSON>'` 保存，再重跑 ensure-run。

**Bug 记录通道。** 问卷由 [bug-questions.json](bug-questions.json) 定义，按 [通道规范](../../bug-reporter/references/channels.md) 逐层展开：先问记录到在线表格、本地表格还是两者；选在线后下一轮问飞书表格或企业微信表格、新建/复用/导入和失败策略；本地分支问 CSV 或 Excel。面向用户显示表格平台名称，技术通道留在内部配置。问卷完成只表示选项收集完成，通道能力仍为 NOT_VERIFIED，发布阶段才检查所选 CLI 的安装、身份、权限与读回。选择飞书只检测飞书路径，选择企微只检测企微路径。

**不进入问答的内容。** 测试目标、角色/租户账号与密码不进入问答。按 [存储规则](storage.md) 告知 `web-private.json` 等私有文件的绝对路径和缺失字段名，由用户本机编辑；只问是否已填好，不读取或回显具体值。项目的 Playwright 配置、`.env` 和共享账号不能充当默认答案。子 Agent 调用继承宿主现有认证。

## 回复后的恢复

用户回复后，按问题 ID 回传答案并重跑 ensure-run，只执行该选择允许的分支；不把一项回答推断为其他未回答问题的选择。已存在 manifest 时，暂停期间标 awaiting_user 并保存当前问题与阶段；单纯等待不创建新 run 或重跑已完成步骤。尚在等回答时只展示当前问题，不输出最终配置或完成报告。
