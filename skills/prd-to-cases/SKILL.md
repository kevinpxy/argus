---
name: prd-to-cases
description: Turns a PRD into human-review test cases (Excel, XMind or CSV, plus Markdown) in one short pass: list the rules, settle ambiguities, write cases, run an independent review, render. Use when someone wants test cases from requirements, or when argus reaches its design stage.
---

# PRD 到用例

目标只有一个：交付一张**评审人愿意逐行看、测试人员拿来就能执行**的用例表。流程是手段，只产出会被阅读和执行的文件。

产出写到用户指定目录；由 argus 调用时写 `<runDir>/cases/`；都没有时写 `~/.local/state/argus/cases/<功能名称>/`。不写项目仓库，不改源码。

## 1. 读懂需求，列出规则清单

完整阅读 PRD 及其引用的原型、附件（PDF/DOCX 用宿主读取能力；读不了时用 `pdftotext -layout`）。缺失但被引用的材料，记进待确认事项，不当作不存在。

把需要验证的内容拆成**规则清单**，写进 `cases.json` 的 `rules`：

- 一条规则 = 一个可独立判定的业务结论。`ref` 写 PRD 章节或条款号（如 `4.3-6`），让评审人能翻回原文。
- 覆盖功能规则、交互规则、校验/提示文案、权限、状态流转、数据影响、编号规则。背景和目标里重复的表述不单列。
- 保留原文的量词和条件（「任意一人」「仅当…时」），不改写成更宽或更窄的说法。
- PRD 明确不做的条款也列出，后面放进 `outOfScope`，让评审人看到它被有意排除。

## 2. 源码摸底

能读到源码时，基于生产基线（默认 `main`）从 PRD 触及的前后端入口沿调用链只读追查：入口校验与权限、核心流转的既有枚举/开关/分支、读写同一字段或状态的上下游与并发控制、存量/在途数据兼容及隐性限制。摸底只为补全测试覆盖：既有状态、分支与边界写成用例；与 PRD 冲突且改变测试预期的，按 PRD 编写，并用业务话术写进 `questions`。实现方式、接口与联调留给开发阶段，只作为 `findings` 证据。

完成条件：`cases.json` 写入 `codeSurvey` 并通过 lint（多仓可在单条 finding 覆盖 `repo`、`baseline`）；仅无本地源码，或经检索确认独立新模块且未涉及既有状态/表/权限/开关时，写 `skipped` 与依据。

## 3. 先定口径，再写用例

把会改变用例预期的歧义、冲突和留白整理成 `questions`，写完用例后回填 `cases`。

- 读者是产品和测试：一条只问一个改变测试预期的业务决策，写成能用「对」或「改成 X」回答的一句话，控制在 3~8 条；开发阶段问题与篇幅以 lint 为准。
- 用户在对话中时，把问题一次性列给用户，每条附上推荐口径，请用户确认或修正，再开始写用例。用户不在或要求直接生成时，按推荐口径写，问题留在待确认表里。
- 用例正文写**明确可判定**的预期，以 lint 检查为准。

## 4. 写用例

先读 [用例写法与示例](references/examples.md)，照着示例的颗粒度和语气写。

- **按业务链路分组和排序**：配置 → 入口与校验 → 主流程 → 分支与特殊角色 → 边界与异常 → 记录与展示。`group` 用 2~8 字的业务名称。
- **一条用例只验证一个结论**。前置、主体、路径或副作用不同，就分开写；换入口但触发同一逻辑且结果相同时合并成一条。
- **标题写「类型-结论」**，类型取正向、异常、边界，如「异常-名称为空时提示输入」。
- **预期只写测试人员能观察到的业务结果**，一句一个结论，多个结论用分号串起；省略「面板展开」「页面加载成功」这类过程动作和括注理由。步骤与预期无需一一对应，一条用例可以只有一条关键预期。
- **前置条件写具体的数据状态**，例如「节点审批方式为会签，审批人 A、B」，而不是「存在一条数据」。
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

规则或用例超过约 60 条时，可以按 `group` 分给子 Agent 并行写，每个子 Agent 拿到完整规则清单、questions 和示例文档，只写自己负责的分组；主 Agent 合并后统一编号。

## 5. 独立评审，修一轮

用例写完后跑 `python3 <本目录>/scripts/cases_tool.py lint <cases.json>`，修到通过。

然后派一个**全新的子 Agent** 做评审（宿主不支持子 Agent 时自己按同样清单逐条过一遍）。只给它 PRD 原文、`cases.json` 和下面这段提示：

> 你是测试评审人。对照 PRD 原文检查这份用例，只报告以下问题，每条给出用例编号或 PRD 条款号和修改建议：
> 1. 遗漏：PRD 中会影响验收的规则、分支或异常，没有用例覆盖。
> 2. 重复：两条用例验证的是同一个结论。
> 3. 凑数：预期不验证任何需求（如「页面打开」「面板展开」），或整条用例没有业务价值。
> 4. 不可判定：预期含糊，测试人员无法判断通过还是失败。
> 5. 口径错误：预期与 PRD 原文矛盾，或与 questions 中声明的口径不一致；需求改动既有行为却跳过 `codeSurvey`，或摸底发现的既有分支、副作用与约束未体现在用例中。
> 6. 冗长或越界：一句话能说清却写成段落，或用例、待确认里出现开发阶段的实现细节。
> 只按以上 6 项输出；没有问题就回答「无」。

逐条处理评审意见：成立的直接改 `cases.json`；不成立的忽略；涉及业务口径的写进 `questions`。只修一轮，不反复评审。

## 6. 出表并交付

由 argus 调用时取 ensure-run 报告的 `effective.caseFormat`（项目级保存，见 [问答顺序](../setup-argus/references/interaction.md#问答顺序)），直接出表。单独使用时，出表前按 [工具选择](../setup-argus/references/interaction.md#工具选择) 用宿主的选择工具问一次，三选一：

| 选项 | `--format` | 产出「功能名称用例(V版本).<扩展名>」 |
| --- | --- | --- |
| Excel（推荐） | `xlsx` | 用例主表与待确认事项，隐藏编号与条款列供回表追溯 |
| XMind | `xmind` | 场景 → 用例 → 前置/步骤/预期，优先级为标记，编号与条款为标签 |
| CSV | `csv` | 与 Excel 用例主表同列，便于导入用例管理平台 |

用户不在或要求直接生成时用 `xlsx`。

```bash
python3 <本目录>/scripts/cases_tool.py render <cases.json> --format <xlsx|xmind|csv>
```

render 输出的交付摘要是条数、分组、摸底和文件路径的唯一来源，交付消息照它转述，再补充最需要拍板的 1~2 条待确认事项和评审子 Agent 发现并修复了什么。没有交付摘要就如实报告卡在哪一步。交付评审表即本技能结束；需要执行时，由人工评审通过后再交给执行技能。
