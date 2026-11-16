# 通用决策模型与迁移

新设计使用 `schemaVersion: 2`。轴名、取值、数量和角色含义全部来自当前来源；允许零轴。`decision_model.py` 校验结构化提取结果，不从字段名推断业务语义。旧 v1 决策表和已有冻结 run 保持原校验含义。

## 从 PRD 到模型

1. 按 source-inputs 提取每块的规则、条件、异常和 `candidateDimensions`。候选记录 key、values、reason，来源合并器写入实际 sourceExcerpt 和 sourceRefs，并强制原始提议为 unresolved、confidence=0。手工准备候选也必须带实际 sourceExcerpt。不要把代码扫描命中的单词直接提升为轴。`decision_variants.py` 只交接观察材料。
2. 合并同义候选前核对原文。相同 key 的不同版本保留供复核，不按先后顺序覆盖。把候选、约束、原始场景和独立 required 清单装入 `cases/decision-model.json`。
3. 运行 `axis_candidates.py questions <候选或模型JSON>`，把输出的 state 和 questions 原样交给一次原生 `jev_ask`。按该脚本的规范保存带校准概率的 answers，再运行 `axis_candidates.py apply <相同输入> --answers <回执> --out <新模型JSON>`。题目、分类选项和阈值在 `axis-questions.json`。低置信度、未校准或缺失答案保留 unresolved；不能改成数据字段来绕过。
4. 把核对后的完整 v2 模型写入 `cases/decision-model.json`，保留原 `cases/scenarios.json`。运行 `decision_table.py build <runDir>`，再运行 `decision_table.py check <runDir>`。build 保存原场景指纹；已冻结生成计划的 run 拒绝重建，变更必须使用新 run。

来源快照、提取回执、Jev 回执和模型都属于设计证据。来源之外的业务含义需澄清；校准概率不是来源真实性的证明。结构校验通过也不代表自然语言提取已经完整，仍需逐来源义务核对及人工用例评审。

## 模型字段

`candidateDimensions` 中每项包含：

- `key`、`classification`、`reason`、`sourceRefs`、`confidence`。
- `classification` 可为 global_axis、conditional_axis、precondition、action、data、assertion、unresolved。同一名称在不同需求中可有不同分类。
- 选中轴的 `values` 为至少两个不同的非空字符串，并有 `admission: {input: true, changesBehavior: true, discrete: true}`。保留概率及判定依据；引擎不采用缺证据的轴。
- 条件轴有 `appliesIf`，可选 `dependsOn`；依赖按拓扑顺序求值，循环或不存在的轴引用阻断。
- `equivalentTo` 只记录有证据支持的重复候选提示，不会自动删除轴或覆盖义务。

谓词仅支持下面的 JSON 结构，禁止把 PRD 字符串作为代码执行：

```json
{"all": [true, {"axis": "<候选key>", "in": ["<来源取值>"]},
         {"not": {"context": "<场景事实key>", "in": ["<来源取值>"]}}]}
```

也支持 `any`；context 值来自场景显式事实，缺失或 null 表示未知。条件为假时省略局部轴并记入 `notApplicableAxes`；依赖已不适用轴的比较继续传递不适用，取反也不会重新激活该分支。真正未知时记录 INSUFFICIENT_EVIDENCE 并阻断。不会以某个业务值或 N/A 字符串冒充未知。

`constraints` 每项为 `{constraintId, when, requires, reason, sourceRefs}` 或用 excludes 替换 requires。两者不能同时写。when 默认为 true，约束违反时记录 INVALID_COMBINATION 和来源。涉及条件轴的约束应显式写适用条件；不能假设缺失字段等于 false。

`scenarios` 保留完整原始记录，并追加：

- `axisConstraints: {key: [允许值]}` 限定本场景可用的配置域，未限定的轴取全部来源值。
- `context` 提供分支、状态等作用域事实。
- `stages: [{stageId, assignments: [{key, value, sourceRefs}]}]` 保存阶段赋值。过程变量应分类为 action、data 或前置，避免被当成固定全局配置。
- `ruleRefs`、`stateRefs`、`transitionRefs`、`assertionRefs` 保存本场景要求验证的目标。
- `fixtureClasses` 保存数据等价类，`pathRefs` 保存关键路径。

顶层 `required` 分别列出 `scenarioIds`、ruleRefs、stateRefs、transitionRefs、assertionRefs 的来源全集。它独立于轴选择。引擎还合并原始场景中的目标；缺场景、丢来源或丢原有目标均阻断。没有提取出来的业务状态不会凭空出现在清单中，来源核对仍须检查这一缺口。

## 合法配置、实例与预算

模型按每个原始场景的域和作用域枚举，条件不成立的局部轴不参与组合。零轴场景仍生成空配置实例。相同有效配置的格子可关联多个场景和实例；同场景的不同合法配置各有稳定 instanceId。

实例 ID 绑定原 scenarioId、规范化配置、阶段配置及 stageOrder、数据等价类和有序关键路径，不包含环境路径或时间。阶段不能给固定配置赋相反值，也不能给已不适用的轴赋值；真正顺序变化使用过程变量。实例保留 sourceRefs 和全部目标引用。报告分类包括 TRUE_CONFLICT、VALID_MULTI_CONFIG、SEQUENTIAL_VALUE_CHANGE、OUT_OF_SCOPE、INVALID_COMBINATION、OVERLAPPING_OR_REDUNDANT_AXES、INSUFFICIENT_EVIDENCE。每项有位置、来源和建议动作；无法从结构证明的语义冲突由来源复核处理。

`budget.maxInstances` 默认 400，`budget.maxCandidates` 默认 10000，均为可配置正整数。先给每个场景保留一个代表，再分配其余实例。输出预算不足时列出 unselected 并阻断全量设计；搜索预算不足时 enumerationComplete=false，legalCombinations=null，给出已发现下界。不会用截断后的分母计算 100%。当前策略为有界穷举；尚未实现 pairwise 或风险加权抽样，不能在报告中声称采用这些策略。

## 用例生成与覆盖

v2 生成计划及每项任务都写 `instanceIds`，独占分配全部模型实例。不同配置可共享原 scenarioId 并分到不同任务。计划必须冻结 `frozen/decision-table.json`，任务包附上本任务实例、候选和约束。每个 case 保留原 TestCase schemaVersion=1、scenarioIds、fixtures、steps、assertions，并写 instanceIds 和 configuration。实例中的非空 stageConfigurations、stageOrder、fixtureClasses、pathRefs 也必须保留。不同配置使用不同用例；只有有效配置及阶段等身份字段一致的实例可以共同绑定同一用例。

配置落实到 fixtures，过程变化落实到步骤；对应断言写 ruleRefs、stateRefs、transitionRefs、assertionRefs。仅关联场景不算配置覆盖，只有正确绑定且有步骤关联断言的用例才计入。生成 seal、合并和覆盖检查都核对实例全集，不能借用别的配置。

运行 `decision_table.py expand <runDir>` 生成 `coverage-matrix.json` 与 `decision-model-report.json`。`coverage_check.py` 复用同一合法分母和绑定规则，拒绝矩阵漂移。报告分列场景、规则、状态、转移、轴值、合法组合、断言及实例覆盖；未执行结果不会被当成已执行。原 AC→场景→用例→断言、规则义务与历史差集门禁继续生效。

Playwright 和 Appium 继续消费原有用例结构。`lifecycle.py` 的执行绑定保留 instanceIds 和断言来源，只追加真实 automationRef。人工批准、runner discovery、设备授权和真实业务断言门禁保持原流程；结构兼容测试不能代替真实浏览器或真机验证。

## 迁移旧 run

不要原地修改已经冻结或批准的材料。复制完整来源及原场景到新 run，从原规则和状态清单建立 required，再按新契约分类旧维度。v1 的 covered 场景映射不能直接视为 v2 已执行实例；为每个合法实例生成独立用例或显式参数化绑定，重新经过设计及人工评审。原始审批故障缺少实际 PRD 时只能使用标为模拟的回归夹具。
