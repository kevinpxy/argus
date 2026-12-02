---
name: prd-to-cases
description: "Turns a PRD into human-review test cases (Excel, XMind or CSV) in one short pass: list the rules, settle ambiguities, write cases, run an independent review, render. Use when someone wants test cases from requirements, or when argus reaches its design stage."
---

# PRD 到用例

目标只有一个：交付一张**评审人愿意逐行看、测试人员拿来就能执行**的用例表。流程是手段，只产出会被阅读和执行的文件。

产出写到用户指定目录；由 argus 调用时写 `<runDir>/cases/`；都没有时写 `~/.local/state/argus/cases/<功能名称>/`。不写项目仓库，不改源码。

## 1. 读懂需求，列出规则清单

完整阅读 PRD 及其引用的原型、附件（PDF/DOCX 用宿主读取能力；读不了时用 `pdftotext -layout`）。缺失但被引用的材料，记进待确认事项，不当作不存在。

把需要验证的内容拆成**规则清单**，写进 `cases.json` 的 `rules`：

- 一条规则 = 一个可独立判定的业务结论。`ref` 写 PRD 章节或条款号（如 `4.3-6`），让评审人能翻回原文。
- 覆盖功能规则、交互规则、校验/提示文案、权限、状态流转、数据影响、编号规则。背景和目标里重复的表述不单列。
- 逐字保留明确指定的展示文案、空值占位和标点。保留原文的量词和条件（「任意一人」「仅当…时」），不改写成更宽或更窄的说法。
- PRD 明确不做的条款也列出，后面放进 `outOfScope`，让评审人看到它被有意排除。规则 `text` 写清具体不测的功能点（出表时作为「不测内容」展示），`reason` 只写不测的理由。

## 2. 源码摸底

能读到源码时，由主 Agent 基于最新生产基线（优先 `origin/main`，无远端用 `main`）从 PRD 触及的前后端入口沿调用链只读追查到具体实现类、数据访问与前端组件：入口校验与权限、核心流转的既有枚举/开关/分支、读写同一字段或状态的上下游与并发控制、存量/在途数据兼容及隐性限制。摸底只为补全测试覆盖：既有状态、分支与边界写成用例；与 PRD 冲突且改变测试预期的，按 PRD 编写，并用业务话术写进 `questions`。实现方式、接口与联调留给开发阶段，只作为 `findings` 证据。

完成条件：`cases.json` 写入 `codeSurvey` 并通过 lint（多仓可在单条 finding 覆盖 `repo`、`baseline`）；仅无本地源码，或经检索确认独立新模块且未涉及既有状态/表/权限/开关时，写 `skipped` 与依据。

## 3. 先定口径，再写用例

把会改变用例预期的歧义、冲突和留白整理成 `questions`，写完用例后回填 `cases`。

- 读者是产品和测试：一条只问一个改变测试预期的业务决策，写成能用「对」或「改成 X」回答的一句话，控制在 3~8 条；开发阶段问题与篇幅以 lint 为准。
- 用户在对话中时，把问题一次性列给用户，每条附上推荐口径，请用户确认或修正，再开始写用例。用户不在或要求直接生成时，按推荐口径写，问题留在待确认表里。
- 用例正文写**明确可判定**的预期，以 lint 检查为准。口径定下后，把结论写成具体核对对象，例如把「按 APP 端超出规则展示」写成「超出两行截断为省略号」。

## 4. 写用例

先读 [用例写法与示例](references/examples.md)，照着示例的颗粒度和语气写。

- **按业务链路分组和排序**：配置 → 入口与校验 → 主流程 → 分支与特殊角色 → 边界与异常 → 记录与展示。`group` 用 2~8 字的业务名称。
- **一条用例只验证一个结论**。前置、主体、筛选/排除条件、边界上限、双向状态切换、路径或副作用不同，就分开写；换入口但触发同一逻辑且结果相同时合并成一条。一条用例的数据和预期完整覆盖另一条时，保留覆盖更全的那条。
- **标题写「类型-可观察的业务结论」**，类型取正向、异常、边界，如「异常-名称为空时提示输入」；涉及内部上限或配置时，正文写测试数据与页面结果，技术背景留在 `codeSurvey`。
- **预期写评审员能直接判定的核对对象和通过条件**，一句一个结论，多个结论用分号串起；前置已列明空字段等数据状态时直接概括结果，省略逐项复述、「面板展开」类过程动作和括注理由。步骤与预期无需一一对应，一条用例可以只有一条关键预期。
- **前置条件只写必要的数据状态，步骤只写测试员要做的动作**，例如前置写「节点审批方式为会签，审批人 A、B」，而不是「存在一条数据」。预期要核对某个状态（如「仍显示尚未查重」），前置或步骤就先造出这个状态。
- 移动端按用户完成任务的自然顺序选前置状态和边界数据。对设计已约定的交互或布局关系，写清在哪个动作之后观察什么；会改变通过条件的歧义交评审确认。
- 核心流程、资金与关键数据、权限边界定为 P0；规则覆盖与排除由 lint 核对。
- 适用时覆盖：正常、异常、边界值、权限、重复提交、并发（同一对象被两人同时操作）、配置变更前后已存在的数据。不适用就不写，不用为每一类凑用例。

`cases.json` 结构：

```json
{
  "feature": "功能名称", "version": "V0.3", "source": "PRD 文件名",
  "rules":   [{"id": "R1", "ref": "6.1", "text": "更多设置新增开关，默认关闭"}],
  "cases":   [{"id": "TC-001", "group": "配置开关", "title": "…", "priority": "P1", "rules": ["R1"],
               "preconditions": ["…"], "steps": ["…"], "expected": ["…"], "suite": "ui"}],
  "questions": [{"topic": "…", "question": "…", "assumption": "…", "cases": ["TC-001"]}],
  "outOfScope": [{"rule": "R9", "reason": "PRD 1.3 明确本期不做"}],
  "codeSurvey": {"repo": "/abs/path/to/project", "baseline": "main@31afa52",
                 "findings": [{"file": "bpm/enums/BpmUserTaskRejectHandlerTypeEnum.java",
                               "symbol": "BpmUserTaskRejectHandlerTypeEnum",
                               "text": "驳回处理现有终止流程、驳回到指定节点两种",
                               "cases": ["TC-001"]}]}
}
```

`version` 取 PRD 版本历史里的最新版本，读不到就省略。`suite` 可选，取 `ui`（默认）、`api`、`performance`、`security`，只在后续要自动化执行时有用。

主 Agent 统一编写用例、去重并编号，保持跨组业务链路与预期口径一致。

## 5. 独立评审，修一轮

用例写完后跑 `python3 <本目录>/scripts/cases_tool.py lint <cases.json>`，修到通过。

然后按 [独立评审](../argus/references/agents.md#独立评审) 派全新的 `case_review` 子 Agent（派发与回执见 [派发与回收](../argus/references/agents.md#派发与回收)）。

逐条处理评审意见：成立的直接改 `cases.json`，已有用例覆盖的场景优先在原用例里补齐；不成立的写明理由；涉及业务口径的写进 `questions`。每条意见的处置按 [独立评审](../argus/references/agents.md#独立评审) 记入台账。只修一轮，不反复评审。

## 6. 出表并交付

格式按顺序取第一个可用的：

1. 用户本次请求点名的格式。
2. 由 argus 调用时取 ensure-run 报告的 `effective.caseFormat`（项目级保存，见 [问答顺序](../setup-argus/references/interaction.md#问答顺序)）。
3. 修订、重新评审或补充用例时，同一功能已交付过评审表：省略 `--format`，render 沿用出表目录已有的格式。原文件不在当前出表目录时，沿用对话里上次交付的格式，或把 `--out` 指回原出表目录。
4. 首次单独使用：优先经 `host_config.py preflight --stage cases` 复用当前项目已保存的 `caseFormat`；仍未设置时，出表前按 [工具选择](../setup-argus/references/interaction.md#工具选择) 用宿主的选择工具问一次并经 `ensure-run --stage cases --config-only --answers '{"case_format": "..."}'` 持久化，三选一：

| 选项 | `--format` | 产出「功能名称用例(V版本).<扩展名>」 |
| --- | --- | --- |
| Excel（推荐） | `xlsx` | 用例主表、待确认事项与本轮不测，隐藏编号与条款列供回表追溯 |
| XMind | `xmind` | 场景 → 用例 → 前置/步骤/预期（附待确认与本轮不测），编号与条款为标签；本轮不测展示条款、不测内容与原因 |
| CSV | `csv` | 与 Excel 用例主表同列，便于导入用例管理平台 |

用户不在或要求直接生成时用 `xlsx`。

```bash
python3 <本目录>/scripts/cases_tool.py render <cases.json> [--format <xlsx|xmind|csv>]
```

render 会按 `cases.json` 重写出表目录里本功能各格式的同名评审表，因此用户交回的修改版另存到 `review/` 子目录或另起文件名，先按 [评审交回](../argus/references/case-review.md#发出与交回) 用 `import` 比对并写回 `cases.json`，再 render。render 打印的 `WARN 旧版本评审文件` 要在交付消息里说明以新文件为准。

render 输出的交付摘要是条数、分组、摸底和文件路径的唯一来源，交付消息照它转述，再补充最需要拍板的 1~2 条待确认事项和评审子 Agent 发现并修复了什么。没有交付摘要就如实报告卡在哪一步。交付评审表即本技能结束；需要执行时，由人工评审通过后再交给执行技能。
