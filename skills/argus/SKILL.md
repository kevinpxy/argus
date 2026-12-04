---
name: argus
description: Runs PRD acceptance testing end to end or stage by stage, from reviewed cases through execution, bug records and the report, with script-enforced gates. Use when someone wants a PRD tested, test cases written or executed, a bug fix verified, or an earlier Argus run resumed.
---

# Argus 测试主流程

目标是把一份 PRD 变成**经过人工评审的用例、真实执行结果、可追溯的 Bug 和报告**。本文件只管阶段顺序；每阶段的细节在链接的子技能或 reference 里，用到时再读。

## 开始之前

- **选入口。** 按 [工作流组合](references/workflows.md) 确定入口和终点。只要用例、只执行已有用例、只探索或只写脚本，就停在对应终点。验证 Bug 修复走 [缺陷修复回归](references/regression.md)。恢复或继续旧任务先走 [引导式恢复](references/resume.md)，用户无需记住 runId。
- **单步推进。** 创建或恢复 `runDir` 后，每完成一步运行 `python3 <本目录>/scripts/next_step.py <runDir>`，照它的 `nextCommand` 和 `readDoc` 做下一步。命令以它的输出为准，用例统一经 prd-to-cases 生成。
- **门禁不放行就停。** 每阶段结束运行 `phase_gate.py <runDir> --phase <阶段>`，BLOCKED 时按 gaps 返工产物后重跑。同一阶段连续 3 轮仍 BLOCKED 才向用户报告缺口。返工只改产物，门禁脚本和判定规则保持原样。规则见 [阶段门禁](references/gates.md)。
- **共享约束。** 各阶段共用的规则在 [共享契约](references/contracts.md)，用到哪条读哪节；只读边界、用户供包与缺项询问见 [文件与状态](references/contracts.md#文件与状态)。面向用户汇报进度、提问或交付结果时，遵循 [面向用户的表述](../setup-argus/references/interaction.md#面向用户的表述)。子 Agent 的任务、模型角色和提示词统一见 [角色绑定](references/agents.md)，按 [派发规则](references/scheduling.md#所有子-agent-的派发规则) 和 `dispatch.py` 派发卡调用。每阶段结束或等待用户前按 [恢复材料落盘](references/resume.md#恢复材料落盘) 存检查点。

## 1. 登记 run

按 [新 run 复用入口](../setup-argus/SKILL.md#2-调用-ensure-run) 调用 `host_config.py ensure-run --suite <用例方案> --stage <阶段>`，取得 runId、仓库外 workspacePath、冻结的 runConfigPath 和 manifestPath。脚本返回问题时提出选择并暂停等回答。READY 时 manifest 已含 run 身份，projectId 按当前目录自动分配，直接沿用。用户点名用例格式时加 `--case-format`；同一需求修订另起关联 run 且没点名时，传上一个 run 的 `caseFormat`，评审表格式保持一致。

在 manifest 补写 `source`：`{"prdHash": <PRD 原始字节 SHA-256>, "revision": <有源码写 origin/main@SHA 或 main@SHA，否则写应用版本>}`。

## 2. 写用例

按 [prd-to-cases](../prd-to-cases/SKILL.md) 在 `<runDir>/cases/` 写 `cases.json`，独立评审一轮并留存回执，然后：

```bash
python3 <prd-to-cases>/scripts/cases_tool.py render <runDir>/cases/cases.json --out <runDir>/cases --format <effective.caseFormat>
python3 <本目录>/scripts/phase_gate.py <runDir> --phase design --complete
```

- `cases.json` 是唯一来源。改用例只改它再重新渲染，表格由渲染生成。
- `suite` 默认 `ui`；纯接口、性能、安全分别标 `api`、`performance`、`security`。
- 本阶段按 [源码摸底](../prd-to-cases/SKILL.md#2-源码摸底) 只读查证源码；测试站探测、查库、页面地图和脚本留到第 4、5 阶段。
- 多事件交错、并发、重试难推演时，按 [按需形式化准则](../decision-router/references/formal-routing.md) 调用 [formal-verification](../formal-verification/SKILL.md)，反例写成用例后 `tlc_runner.py sync-cases` 绑定。

完成标准是门禁打印 `PASSED` 和交付摘要。交付消息以这段摘要为准；没有 PASSED 时如实报告未完成和 gaps。`state`、`gates` 由门禁脚本写入。

## 3. 人工评审

把评审表和 `questions` 里待拍板的事项交给用户，然后暂停。用户在线改表或交回附件时按 [评审交回](references/case-review.md) 同步；要求改业务内容就回第 2 阶段。人员明确通过后，把原始回复存进 run，再记录审批：

```bash
python3 <本目录>/scripts/lifecycle.py <runDir> approve --raw cases/review/<轮次>/raw.json \
  --actor <人员> --recorded-at <带时区时间> --source-ref <消息或审批记录引用> --round <轮次>
python3 <本目录>/scripts/phase_gate.py <runDir> --phase review
```

完成标准是 review 门禁 PASSED。什么算明确通过见 [人工用例评审门禁](references/contracts.md#人工用例评审门禁)；同基线追加平台见 [沿用历史审批](references/case-review.md#沿用历史审批)。

## 4. 探索页面并生成脚本

1. 按 [判断是否查库](references/mysql.md#1-判断是否查库) 写查库清单与造数计划，运行 `db_review.py` 核对，有例外时交人员处置。
2. 确定测试平台与矩阵：`manifest` 缺少 `platforms` 或 `requiredMatrix` 时，按 [平台路由](../decision-router/references/platform-routing.md) 补写 `platforms`（`["web"]`、`["mobile"]` 或两者，纯 API 用 `["web"]`）与 `requiredMatrix`。
3. 首次访问被测目标前按 [目标冻结](references/gates.md#目标冻结第-4-阶段首次访问目标前) 探测目标，运行 `phase_gate.py --phase target`。
4. 按 [新 run 执行规划](references/execution-planning.md#新-run-执行规划必需) 运行 `execution.py`，冻结串行执行计划与 bindings。
5. UI 用例先按 [轻量校验](references/page-diagnostics.md#探索前轻量校验) 核实环境，再用 [页面探索](references/page-exploration.md) 采集地图。纯 API 跳过。
6. 用 [脚本生成](references/script-generation.md) 按已就绪的 spec 分批生成、发布、discovery。探索与生成共享队列重叠进行。

完成标准是 target、scripts、cases 门禁都 PASSED；cases 门禁对 UI 用例重算全量地图 check。用例一改就回第 2 阶段。

## 5. 执行

按[执行前置](references/workflows.md#前置补齐与复用)复用本 run 的 setup，再按 `manifest.platforms` 读 [web-e2e-test](../web-e2e-test/SKILL.md) 或 [mobile-e2e-test](../mobile-e2e-test/SKILL.md) 执行。移动端只支持本地真机。

- 定位器只来自本 run 地图或当场探针。
- `retries=0`。首次失败即停，出诊断包，只定向重跑该用例。规则见 [重试纪律](references/gates.md#重试纪律第-5-阶段每次失败后)。
- `cases/db-checks.json` 标为 `required` 的用例，派独立 SQL agent 按 [数据库核验](references/mysql.md) 执行。

完成标准是 `phase_gate.py --phase execution` PASSED。

## 6. 记录 Bug

按 [bug-reporter](../bug-reporter/SKILL.md) 写入并读回 Bug 列表与本次测试汇总表；有产品缺陷时分类、查重并写入明细，零缺陷同样写测试汇总。发布失败只恢复发布。

完成标准是 `phase_gate.py --phase delivery` PASSED。

## 7. 非功能测试

范围含负载或安全测试需求时标 N/A，并在报告中说明本阶段只覆盖功能测试。

## 8. 报告与清理

1. 移动端 run 先按 [启动与运行](../mobile-e2e-test/references/harness.md#启动与运行) 运行 `cleanup.py`，再按 [报告要求](references/report.md) 更新执行结果表并写 report.md，阶段耗时取 `timing.py <runDir> summary`，最后运行 `phase_gate.py --phase report`。
2. 用 [产物生命周期](references/lifecycle.md) 的清理入口清掉临时浏览器 profile、认证状态和缓存。报告、证据和恢复材料保留原样。
3. 有源码仓库时核对工作区（含未跟踪文件与 `.gitignore` 忽略目录）无本次新增或修改。

完成标准是 report 门禁 PASSED 且表格读回成功。只完成脚本或只完成部分阶段时，如实报告「该阶段完成、业务测试未执行」或 partial。
