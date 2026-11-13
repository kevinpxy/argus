---
name: web-e2e-test
description: Executes supplied test cases or an existing Argus baseline on Web, H5 and APIs with Playwright; callable directly or in a composed Argus workflow.
---

# Playwright 执行

## 输入与必读规则

读 [共享契约](../argus/references/contracts.md)、[私有工作区](../setup-argus/references/storage.md)。

输入：已批准用例、目标/账户/租户/版本、矩阵、预算及 workspacePath。测试脚本、适配层和所有输出只写本机仓库外目录；默认不产生任何项目 Git 改动。

直接调用先按 [工作流组合](../argus/references/workflows.md) 补齐必要前置：完整 run 验证后复用，只有 Excel/Markdown/JSON 用例时交给 [外部用例接入](../prd-to-cases/references/existing-cases.md)，缺配置走 setup 按需分支。先完成本轮人工评审，再探索/生成。人工评审通过即接受执行。不要求重新提供 PRD 或从 Argus 第 1 步重跑。用户只请求探针时仍走下方专用探针边界。

## 1. 创建隔离的测试环境

- 只读发现项目页面/API 和业务规则。
- 执行前确认 [Playwright 安装引导](../setup-argus/references/playwright.md) 所需依赖状态为 READY；缺失时先按引导安装并验证，不在被测仓库安装依赖。
- 在 workspacePath/harness 创建本 run 专用 Playwright 配置、脚本和依赖。显式设置 outputDir、reporter、trace、认证状态、缓存与浏览器 profile。
- 运行时只指定这份配置，不导入项目 Playwright 配置、fixtures、globalSetup、环境文件、认证状态或浏览器会话。需要复用的断言逻辑复制到私有 harness 并审查其依赖。
- 记录源码版本，不修改项目配置/fixture/package.json/锁文件。
- 大批量用 runner，浏览器探索不算批量通过。

## ego 辅助（按需）

仅当冻结配置 execution.webAssistant=ego、本机为 macOS 且 [依赖检查](../setup-argus/references/ego.md) READY 时使用。调用前读取当前 ego-browser skill 并执行其 `ego-browser skill` 指引。未选时直接执行 Playwright。冻结配置选了 ego 时，必须把适用性判定与理由（`applicable` / `not_applicable` 及原因）写入 `manifest.execution.webAssistant`，不静默跳过；受保护页面固定由隔离 Playwright 执行。

- 陌生页面才做只读结构探索，输出页面结构、稳定语义定位线索和观察证据供 harness 使用；snapshot ref 不写入长期测试脚本。熟悉页面不重复探索。
- 遵守相同目标白名单与人工评审门禁；门禁前仅只读准备，业务验证和有副作用的交互等待评审通过。
- 不复用用户登录态或从 Ego 向 Playwright 导出 Cookie/认证。TaskSpace 不等于认证隔离；未验证专用测试身份与隔离前，ego 只可访问无需认证、无敏感会话的公开页面，受保护页面由隔离 Playwright 操作。
- 失败先检查 runner 输出与 trace，证据不足再用 ego 调查；调查结论由 Playwright 原路径重放验证。ego 的截图、动作回执和模型判断不计 passed，不替换 caseId/matrixId/attempt 或覆盖分母。
- 不在 ego nodejs 内导入 Playwright 或启动额外浏览器；二者独立执行，仅传递脱敏观察事实。ego 故障记录辅助能力缺口，继续可执行的 Playwright 测试，不跳过断言或改变原结果。

## 2. 核对私有配置与授权目标

- 按 [私有工作区](../setup-argus/references/storage.md) 使用 `projectDir/web-private.json`，由执行进程读取 base URL 及每个角色/租户的专用账号。测试范围从本 run 已登记的用户授权获取；直接调用同样建立 run，不要求先经过 argus 主入口。首次目标操作前冻结目标指纹、探测证据和预算并通过 target 门禁。
- 不从项目配置、环境变量文件或共享账号推断。
- 不得为测试启动或复刻目标环境；目标不可达时按 error/BLOCKED 处理，不降级到本地服务。
- 缺少必需字段只告知文件绝对路径与字段名，等待用户自行编辑。聊天和工具输出不索取或回显账号密码，未补齐则 blocked。
- 未配置 allowedHosts 时只允许 base URL 的精确主机。配置后按显式白名单校验 base URL 和每跳重定向，且均需在授权目标内。
- 确认真实登录角色、租户、服务健康、构建版本。
- 超出已授权目标停止。启动/网络故障 error。

## 3. 隔离认证与测试数据

- 每个角色实例/租户/worker/case 独立认证和 Context，可变资源按 runId+worker+attempt+caseId 隔离。同一用例角色会话可同时保留，账号选择、生命周期及脱敏按 [多角色用例编排](../argus/references/scheduling.md#多角色用例编排)；不同用例不复用角色会话。
- 优先业务 API 创建 fixtures，创建成功即登记精确资源 ID。
- 测试级 fixture 管可变对象，worker 级只共享安全连接/只读资源。

## 4. 接收脚本与执行断言

直接调用本技能时，先按 [脚本生成子技能](../argus/skills/script-generation/SKILL.md) 取得已发布脚本、discovery 与 scripts 门禁结果；UI 地图准备或缺口补探交给 [页面探索子技能](../argus/skills/page-exploration/SKILL.md)。从 Argus 进入时复用相同哈希的已完成交接，不重复生成。

- UI 断言验证真实行为；API 验证 HTTP、业务码、契约和后置状态。可组合 API 造数、UI 操作、API/授权只读 DB 核对。
- 每条用例执行前才判断是否需要 MySQL 配合；需要时由主 Agent 按 [数据库核验规则](../argus/references/mysql.md) 调度独立 SQL agent 并汇总回执，业务 runner 不兼任 SQL 核实。不需要时不连接数据库。
- 依据业务规则审查生成代码后执行。mock 依赖单独标注。
- 多角色用例先核对 [步骤计划与依赖](../argus/references/scheduling.md#步骤计划与依赖) 与批准用例一致，完整链在一个 test/Playwright worker 内执行；等待前置业务状态，只并行经确认独立的批次。前置失败阻断后继，收齐已启动独立分支结果后汇总一个用例结果，必需断言未完成不能 passed。

### 页面探针

以探针身份调用时仅完成平台准备和本节操作，返回观察回执；不进入脚本交接、业务执行或整套完成条件。

供页面探索子技能调用；先完成本技能第 1–3 节的隔离、配置与授权检查。平台只操作浏览器并返回脱敏观察回执，计划、预算、共享地图和生成任务放行归探索协调者。

- 优先 getByRole/getByLabel/getByTestId，其后稳定 CSS，XPath 兜底；按稳定性、唯一性和真实可用性验证候选。已验证候选先定点查询，不为单个元素重新 snapshot 整页。按 frame/弹窗/容器限定结构读取，相关状态未变时共享同次结构证据。
- 探索截图默认关闭，仅视觉断言、歧义或必要证据启用；优先相关区域，全页截图需明确理由。用目标元素/业务状态等待及 Playwright actionability，避免固定 sleep 或对每步使用 networkidle。
- 导航、结构读取、locator 查询、截图分别计时，失败也记；每次调用使用协调者按 allow 返回的剩余预算和 timeout，不能用外层计时器伪装强制超时。地图不保存 ElementHandle。
- 执行时局部验证当前状态与必要定位器；定位错误按 [诊断契约](../argus/references/page-diagnostics.md) 分类后，向页面探索子技能提交定点补探请求。保留必需截图及首次失败 trace/screenshot。

## 5. 冻结执行清单并分片

按 [资源规划契约](../argus/references/scheduling.md#新-run-执行规划必需) 冻结新 run 并领取 binding。当前每个执行任务使用 workers=1，可在单个用例内创建多个角色 Context，完整预约角色/租户账号组合；runner 在内存解析凭据并核对组内角色实例身份互异，退出且确认全部会话停止后才释放租约。增加角色不增加任务或 worker；外层独立用例仍按冻结并发与资源限制并行。

- 从 runner 真实发现数据生成 caseId+matrixId+automationRef 清单。
- 冻结用例、矩阵、预期分片、输入哈希，再按 suite/ID/标签/目录分片。资源无法隔离时串行。
- 默认不重试：runner `retries=0`。失败后先出诊断包 `evidence/diagnosis/<caseId>-<attempt>.md`，再定向重跑该用例（文件名+行号或 `-g`），禁止重跑整个规格文件。
- 每个 caseId 最多一次有证据的修复与修复后重跑；仍失败则停止自动修改并记录新旧错误。

## 6. 保存每次尝试的证据

- teardown 前采集安全的失败截图、trace、相关 console/network，API 保存脱敏请求/响应/correlation ID。多角色按 [账号、证据与收尾](../argus/references/scheduling.md#账号证据与收尾) 记录步骤/批次、失败角色与前置结果，明细由 TestResult.evidence 引用；认证信息不得进入附件，无法安全留存的证据标 evidence_missing。
- 每个 attempt 记录时间、duration、环境、断言和 error。
- 缺截图明确 evidence_missing。API 截图 N/A。
- 原始 reporter 无法适配为契约时 UNSUPPORTED，不能空结果通过。
- 具体截图检查按 [图片协议](../decision-router/references/protocol.md#图片请求与并行复核) 准备清晰原图或局部图、批量判断并由冻结 vision 复核；业务状态仍由 runner、API 和必要 DB 断言。

## 7. 复现失败并核查根因

- 按 [页面探索与失败诊断](../argus/references/page-diagnostics.md) 选择证据、限制修复并记录用量。
- 原始错误 -> 前置数据 -> 调用链 -> 服务日志 -> 必要视觉分析。
- 读 decision-router 分类，再由宿主复现归因。
- 产品/测试/环境/数据/flaky/unknown 分开。未知根因是待证实假设。
- 仅在已有修复授权下修改产品。

## 8. 清理资源并检查执行门禁

- 按本 run 资源清单幂等清理并读回；正常、失败、取消均在用例级 finally/fixture teardown 关闭全部角色 Context，部分创建失败也清理已创建会话，未确认停止的会话保留租约并登记待清理项。
- 取消时停止派发/子进程，留结果和待清理项。
- 进程中断后继续精确清理，不能宽泛按前缀删数据。
- 分片写独立文件，核对完整性后跑 `phase_gate.py --phase execution`。

## 完成条件

- 完成：批准范围内的用例有真实断言；失败证据完整，重试仍 flaky，矩阵完整且无污染。仅执行外部用例时结论限于该基线，保留关联缺口与 partial 状态。
- 检查 Git 状态与仓库生成文件未新增本次变化。
- 确认产品缺陷与运行汇总交 bug-reporter 按已选 local/online/both 记录并读回；在线交付的证据上传后可由协作者访问。本地正式交付不强制在线发布。
- 未执行/发布未完成明确阻断。
- 临时认证状态仅在个人受保护目录按生命周期清理；日志、报告及证据附件须移除凭据和认证信息，不能以目录权限代替脱敏。

两阶段脚本生成时，执行使用 `cases/execution-cases.json` 中已发布入口；人工评审与原始计划仍绑定不可变的 `cases/cases.json`。先按 [产物生命周期](../argus/references/lifecycle.md) 完成 bind 和 scripts 门禁，不能手工改写审批文件来匹配 runner。
