# 脚本速查

调用 prd-to-cases 的脚本前读这一页。命令顺序在 [SKILL](../SKILL.md) 和对应契约里。这里只记录会让脚本退出的格式，以及一行修法。

路径里的 `<本技能>` 是本 SKILL.md 所在目录。

## 命令

| 何时 | 命令 |
|---|---|
| 输入规范化与分片 | `python3 <本技能>/scripts/source_inputs.py prepare --input <冻结来源> --source-id <ID> --out-dir <runDir>/cases/source-collection/<ID> [--slots <C>]` |
| 输入全文覆盖与引用核验 | `python3 <本技能>/scripts/source_inputs.py merge --out-dir <runDir>/cases/source-collection/<ID> --run <runDir>`；只合并计划中完整且同指纹的回执 |
| 来源单元 | `python3 <本技能>/scripts/source_units.py <units.tsv> -o <runDir>/cases/sources/units.json` |
| 表行 | `python3 <本技能>/scripts/assemble_baseline.py rows --run <runDir> --prd <相对路径>` |
| 绑定 AC | `python3 <本技能>/scripts/assemble_baseline.py ac --run <runDir> --prd <相对路径> --source-id <ID> --bindings <tsv>` |
| 覆盖 | `python3 <本技能>/scripts/assemble_baseline.py cover --run <runDir> --prd <相对路径> --acs cases/acs.json` |
| 影响分析 | `python3 <本技能>/scripts/assemble_baseline.py impact --run <runDir> --prd <相对路径> --source-id <ID> --candidates <merged.json> --check`；完整校验通过后去掉 `--check` 发布 |
| 存量枚举与分支探针 | `python3 <本技能>/scripts/subtype_probe.py <runDir> --scan`（扫描引用源码中的分支枚举）与 `--verify`（对照 `<runDir>/baseline` 核验 `subtypes.json`） |
| 决策表（分母门禁） | `python3 <本技能>/scripts/decision_table.py check <runDir>`，探索完成后、场景冻结前跑，不通过不冻结场景 |
| 决策表展开组合矩阵 | `python3 <本技能>/scripts/decision_table.py expand <runDir>`，用例合并后跑，写出 `coverage-matrix.json` 和 `assumptions.md` |
| 探索任务包 | `python3 <本技能>/scripts/generation.py packet --task <taskId> --plan <plan.json> --baseline <基线工作树> --run <runDir> --prd <相对路径> --source-id <ID> --out cases/exploration/packets/<taskId>.json` |
| 探索回执自检 | 任务包里的 `checkCommand`（`merge_impact_candidates.py --task <taskId> --check <回执> --packet <任务包>`） |
| 探索回执是否落盘 | `python3 <本技能>/scripts/merge_impact_candidates.py --stat --plan <plan.json> --run <runDir>` |
| 探索回执合并 | `python3 <本技能>/scripts/merge_impact_candidates.py <plan.json> <回执.json>...` |
| 证据真实性 | `python3 <本技能>/scripts/verify_evidence.py <merged.json> --baseline <基线工作树> --run <runDir>` |
| 生成计划初始化（推荐） | `python3 <本技能>/scripts/generation.py init-plan --run <runDir> --init-queue [--host-slots <agentSlots.value>] [--spec <分组.json>]`；自动建 `plan.json`、`state.json`、`inputs/*.md` 与队列 |
| 基线变更增量重冻 | `python3 <本技能>/scripts/generation.py refreeze --run <runDir> --from <旧plan.json> --init-queue`；自动复用未变分片回执，只重派受影响分片 |
| 用例正文与原子封印（推荐） | `python3 <本技能>/scripts/emit_cases.py --tsv <taskId>.rows.tsv --ac-ids <本任务AC> [--group <场景大类>] --notes <taskId>.notes.md --root <generation目录> --seal <taskId>`；一条命令完成校验、写入 `<taskId>/<attempt>/` 与封存回执 |
| 用例正文（分步） | `python3 <本技能>/scripts/emit_cases.py --tsv <taskId>.rows.tsv --ac-ids <本任务AC> [--group <场景大类>] --check`，通过后加 `--out <attempt>/cases.json` |
| 封印（分步） | `python3 <本技能>/scripts/generation.py <plan.json> <state.json> --root <generation目录> --seal <taskId> --gaps '[]'` |
| 展示直出（推荐） | `python3 <本技能>/scripts/render_review_table.py <runDir> --from-cases`；直接基于已过 `review_check` 的 `cases.json` 渲染 Excel/MD/mapping/receipt，无需二次派发子 Agent |
| 展示分片（按需） | `python3 <本技能>/scripts/render_review_table.py <runDir> --plan-slices [--slots <C>]`。仅当 `--from-cases` 存在超密度或需润色条目时使用；派发前跑每片 `probeCommand`，收回后跑 `--stat-slices` |
| 分片输入 | `python3 <本技能>/scripts/slice_inputs.py <runDir> --plan <plan.json>`。评审计划写出 `slices/<name>/input.md`，生成计划写出 `inputs/<taskId>.md`。生成任务超过 7 条会拒绝 |
| 冻结前一次写对 | `python3 <本技能>/scripts/verify_all.py <runDir> --draft`。证据跨度、义务 acIds、路径锚点、决策表、版本 |
| 合并后门禁 | `python3 <本技能>/scripts/verify_all.py <runDir> --cases [--baseline <基线工作树>]`。一次跑完本轮覆盖、断言、待确认 |
| 历史对比（按用户请求） | 合并后门禁追加 `--previous <历史评审表.xlsx>` 或 `--latest-approved`，读取 `historyDiff` 作为标题提示，按 [历史对比规则](../SKILL.md#5-一次补齐遗漏并审查) 核对业务内容 |
| 评审表核验 | `python3 <本技能>/scripts/verify_all.py <runDir> [--round 1] --feature <功能名称>`。表头、合并、行高、下拉、默认值、mapping、产物哈希、发布前检查。不发布 |
| 阶段计时 | 宿主命令用 `python3 <argus>/scripts/timing.py <runDir> run --stage <阶段> --exec <命令>`；异步 Agent 走 `scheduler.py` 的 claim/finish 自动计时；纯区间用 `stamp --event start\|end`。看耗时用 `timing.py <runDir> summary [--json]`。手写或事后回填的时间戳无 `source`，门禁直接拦下 |
| 断言质量 | `verify_all.py --cases` 核对断言非空和步骤关联；不按固定措辞、节点名格式或记录条数判定业务质量 |
| 待确认事项 | `verify_all.py --cases` 调用 `notes_check.py`，保留业务问题、已查证据和用例影响；分类及旧追踪字段可选 |

`baselineHash` 和 `inputHash` 是 64 位小写 hex。基线哈希用 `generation.digest`：`sort_keys=True`、`ensure_ascii=False`、`separators=(",", ":")` 的 UTF-8 SHA-256。文件字节哈希不能填进 `baselineHash`。

## 表头

来源单元 TSV，制表符分隔：

`unitId	sourceIds	sourceExcerpt	evidenceRef	disposition	obligationIds	reason	reviewRef`

`sourceIds` 和 `obligationIds` 用 `|` 分隔。

AC 绑定 TSV，制表符分隔：

`rowRef	acId	requirementId	text	priority	scenarioId	title	expected`

一个 `acId` 只对应一个 `requirementId`、一个 `scenarioId`、一个 `priority`、一个 `title`、一个 `expected`、一份 `text`。多行只为盖住多条 `rowRef`。同一个 `requirementId` 的 `text` 逐字相同。

用例步骤 TSV 写在 generation 根目录的 `<taskId>.rows.tsv`。attempt 目录只放计划里的 outputFiles。一行一个步骤，同一 `caseId` 按顺序接成一条用例。制表符分隔：

`caseId	scenarioId	title	priority	suite	spec	fixtures	stepId	kind	action	expected	exemption	evidence	assertionEvidence`

`scenarioId` 和 `fixtures` 用 `|` 分隔。`suite` 是 `ui`、`api`、`performance`、`security`。`kind` 空着就是 `action`。`spec` 在设计阶段可留空；脚本阶段再确定文件和入口。

先写这一条的各步骤并 `--check`。通过后再写本任务其余行，然后 `--out`。`action` 步骤写 `expected`。`setup` 或 `cleanup` 可以不写 `expected`，这时 `exemption` 说明它为什么不是待测行为。

## 报错

| 原文 | 修法 |
|---|---|
| `invalid baselineHash` | 改成 64 位小写 hex，用 `generation.digest` |
| 来源证据 | 使用可解析的 `文件:起始-结束`；数量和跨度按来源复杂度确定 |
| `义务要当场写 acIds` | 从任务包 `acCatalog` 选已有 acId。只有 needs_clarification 且 expected 为空才能留空 |
| `没有 coveredBy 字段` | 决策表覆盖关系写 `scenarios`，值是场景 ID |
| `生成任务超过 7 条` | 先拆任务，再跑 `slice_inputs.py`，然后才冻结计划 |
| `evidenceRef 必须是分号拼接的字符串` | 写成 `文件:起-止`，两条用 `;` 连接。不要写成 JSON 数组 |
| `sources 必须原样复制` | 使用任务包 `copyVerbatim.sources`，三个任务写同一份 |
| `缺少 sourceIds` / `缺少 reason` / `missing schemaVersion` | 按任务包 `requiredFields` 和 `sample` 补字段。reviewRef、approvalRef 留空字符串 |
| 候选路径字段 | 使用任务包的非空路径样例；`scenarioIds`、`caseIds` 必须是数组，待确认路径可为空。`covered` 必须绑定场景；`needs_confirmation` 必须写 question |
| 候选合并结构错误 | `--candidates` 使用 `merge_impact_candidates.py` 的完整输出，结构为 `candidates[group][id] = [{value, tasks}]`，不手写裸列表 |
| `publication conflicts with existing artifact` | 先用 `impact --check` 修完结构再发布。相同内容可重跑；已发布内容变化时使用新 run，保留原产物与引用，不通过删除文件绕过冲突 |
| `六维留空 24/36 超过三分之一` | 先把变更对象查完再登记空格。允许的空格会自动写成 `impact-gaps.json` 的 `GAP-<obj>-<dim>` |
| `交接项 X-H1 缺少 producer` / `交接项 X-H1: evidence span > 3 lines` | handoff 按任务包 `sample` 写全 `handoffId`、`producer`、`receiver`、`path`、`evidenceRef`、`question`；无接收任务时 `receiver` 留空字符串 |
| `六维结论不成立 … 理由不足` | `not_applicable`/`out_of_scope` 的理由不能只写“不适用/无”；写清该维度为何不被本次变更触及 |
| `impact-gaps.json 与实际六维空格不一致` | 手改过 `impact-analysis.json`。重跑 `assemble_baseline.py impact` 重新生成登记表 |
| `六维未核查项必须写进待确认事项：GAP-…` | 在 `content.json` 的 notes 里补一条，`sourceRefs` 写 `impact-gaps.json:<gapId>` |
| `决策表组合未裁定` | 这一格没有任何行或 `defaults` 命中。非 covered 可以少写轴管住一整片；covered 必须每个取值有自己的场景 |
| `同时覆盖互斥取值` | 同一个场景被拿去覆盖同一轴的两个取值。拆成每个取值一个场景，用例里做该取值的操作和结果 |
| `展开项` | `expansions` 按实际发现填写，类别可省略，理由不设字数门槛 |
| `决策表组合有多个同级口径` | 两条限定的轴一样多、又同时命中这一格。把其中一条写得更具体，或合并成一条 |
| `决策表行重复` | 两行的 `values` 完全一样，包括只写了部分轴的写法 |
| `决策表标 covered 的场景没有用例` | `covered` 行的 `scenarios` 必须是用例真正引用的 `scenarioId`，不能直接写 caseId |
| `unknown 必须写 risk` / `affectsAcceptance=false 必须写 assumption` | 按实际风险填写 `risk`。有证据表明不影响验收时填写 `affectsAcceptance: false` 和 `assumption`；其他未知项按 `check` 返回的 `pendingReview.sourceRef` 登记到待确认事项 |
| `决策表与组合矩阵的维度或取值不一致` | 矩阵必须是决策表的展开。改决策表后重跑 `expand`，不要手改矩阵 |
| `决策表没有登记该格` | 矩阵里这一格的结论表里没有。补一行，或删掉手写的格子 |
| `组合矩阵单元未定论` | 该格 `unknown` 但决策表没登记。要么补这一行（`unknown` + `risk`），要么写清本轮真实处置 |
| `data 不能和别的维度合并` / `一次最多 3 个` || 扩展维度不能重复或覆盖基线六维 | `extraDimensions[].key` 不能叫 `data` 等基线名，也不能重复 || `扩展维度 … 要写清它回答什么问题` | `question` 至少 10 字，写清这个维度要验证什么 || `维度不能少于或替换基线六维` | `impact-analysis.json` 或 plan 的分母被删减/改名；只能往后追加 | `dimensions: [...]` 批量豁免不允许包含 `data`、`permission`，且每对象最多 3 维 |
| 索引窗口 | 依据来源复杂度填写 `windows: [{objectId, refs}]`；简短来源可用一个完整窗口，无适用来源时明确未知或不适用 |
| `窗口跨度超过 3 行` | 窗口最多 3 行；跨多段就拆成多个窗口 |
| `文件不存在` / `行号越界`（verify_evidence） | `evidenceRef` 的路径相对基线工作树，行号必须落在真实文件内；拼错或靠 PRD 反推都会被拦 |
| `同一 AC 的场景或优先级不一致` | 一个 acId 只保留一套 requirementId、scenarioId、priority、title、expected、text |
| `同一需求的正文不一致` | 同一个 requirementId 的 text 改成同一份原文 |
| `绑定表表头必须是` | 绑定表改成上面的 AC 表头，制表符、列序不变 |
| `TSV header must be unitId,sourceIds` | 来源单元改成上面的单元表头。报错用逗号连接列名，文件本身用制表符 |
| `TSV header must be caseId` | 用例步骤表改成上面的步骤表头 |
| `input overlaps worker directory` | inputArtifacts 放在 `frozen/` 或 `inputs/`，路径不以 taskId 开头 |
| 自动化入口 | 设计阶段可省略 automationRef；脚本阶段再绑定真实文件与入口，旧 planned 输入继续兼容 |
| `missing assertion or explained setup/cleanup exemption` | 给该 stepId 补 expected，或把 kind 改成 setup/cleanup 并写 exemption。整条用例没有断言时报 `missing assertions`，同样补上 expected |

`--check` 同时拦住常量前置（`status=已驳回` 这种赋值）、断言里的「记录保留」、以及没有基线步骤的增量断言。传入 `--ac-ids` 时，步骤里出现的 `AC-…` 必须属于本任务。

展示片的条数、`lineBudgets`、`checkCommand` 和 `probeCommand` 以 `render_review_table.py --plan-slices` 写出的 plan.json 为准。业务片条数上限随有效槽位 C 在 4~10 之间变化，待确认事项单独成片。代码定位方式在 [探索调度](impact-exploration.md)。
