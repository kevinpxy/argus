# 用例生成共享契约

原样冻结到 `cases/generation/frozen/shared-contract.md`。任务包附上这份文件。

## 前置与预期

前置可以是清晰的业务状态或准备动作。步骤及断言须非空并保持关联，让测试者能据此判断操作结果；不要求特定句式、节点格式、条数或读取基线的固定步骤。

业务需要比较增量时，说明比较依据即可。用例是否符合来源、预期能否判断，由来源核对和人工评审确认。

## 分片归属

计划任务上的 `acIds` 是本片分配范围。步骤、断言和夹具里引用的 `AC-…` 必须属于本任务；此归属由 `generation.py` 检查。

## 决策实例

v2 决策模型按 [动态建模契约](decision-model.md) 生成实例。任务包中的 `instanceIds` 是配置归属，原 `scenarioIds` 保持追溯；同一场景可分到不同任务，但实例不能重复分配。用例必须写与实例一致的 `configuration`，零轴写 `{}`；实例具有非空 stageConfigurations、stageOrder、fixtureClasses、pathRefs 时，用例也必须原样保留。不同配置各生成用例，不能用通用用例同时声称覆盖。有效配置落实到 fixtures，阶段变化按 stageOrder 落实到步骤。对应断言写 `ruleRefs`、`stateRefs`、`transitionRefs`、`assertionRefs`，只填写实际验证的引用。仅关联场景或把引用写到场景上不算断言覆盖。

步骤 TSV 可在原表头后追加 instanceIds、ruleRefs、stateRefs、transitionRefs、assertionRefs，以及 configuration、stageConfigurations、stageOrder、fixtureClasses、pathRefs。configuration 和 stageConfigurations 写 JSON 对象；其余列用 `|` 分隔引用。用例配置及 instanceIds 在首行填写，后续行可留空；断言引用随每行的 expected 绑定。`emit_cases.py` 保留这些字段，Playwright/Appium 仍消费原有 fixtures、steps、assertions。
