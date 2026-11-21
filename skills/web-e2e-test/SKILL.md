---
name: web-e2e-test
description: Executes supplied test cases or an existing Argus baseline on Web, H5 and APIs with Playwright. Use when cases need to run against a Web, H5 or API target, directly or as a stage of an Argus workflow.
---

# Playwright 执行

目标是让批准范围内的每条用例在授权目标上留下真实断言和可追溯证据，同时项目仓库零改动。通用规则在 [共享契约](../argus/references/contracts.md)，文件位置在 [私有工作区](../setup-argus/references/storage.md)，用到哪条读哪节。

输入是已批准用例、目标/账户/租户/版本、矩阵、预算及 workspacePath。测试脚本、适配层和所有输出写在本机仓库外目录。

直接调用时按 [工作流组合](../argus/references/workflows.md) 补齐前置：完整 run 验证后复用，只有 Excel/Markdown/JSON 用例时交给 [外部用例接入](../prd-to-cases/references/existing-cases.md)，缺配置走 setup 按需分支。本轮人工评审通过即接受执行，PRD 和 Argus 第 1 步都不必重来。只请求探针时走下方 [页面探针](#页面探针) 边界。

## 1. 创建隔离的测试环境

- 只读发现项目页面/API 和业务规则，记录源码版本。
- 确认 [Playwright 安装引导](references/playwright.md) 所需依赖为 READY；缺失时按引导装到私有目录并验证。
- 在 workspacePath/harness 创建本 run 专用 Playwright 配置、脚本和依赖，显式设置 outputDir、reporter、trace、认证状态、缓存与浏览器 profile。运行时只指定这份配置；项目的 Playwright 配置、fixtures、globalSetup、环境文件、认证状态和浏览器会话都留在项目里，需要复用的断言逻辑复制到私有 harness 并审查依赖。
- 批量通过只来自 runner，浏览器探索不计。

完成条件：私有 harness 可运行，项目配置/fixture/package.json/锁文件无变化。

## ego 辅助（按需）

冻结配置 execution.webAssistant=ego、本机为 macOS 且 [依赖检查](references/ego.md) READY 时使用，调用前读取当前 ego-browser skill 并按其 `ego-browser skill` 指引执行；未选时直接用 Playwright。选了 ego 时，把适用性判定与理由（`applicable` / `not_applicable` 及原因）写入 `manifest.execution.webAssistant`。

- 只对陌生页面做只读结构探索，输出页面结构、稳定语义定位线索和观察证据供 harness 使用；snapshot ref 只在当次会话有效，长期脚本用语义定位。
- 遵守相同目标白名单与人工评审门禁；门禁前只做只读准备。
- ego 只访问无需认证、无敏感会话的公开页面，受保护页面固定由隔离 Playwright 操作。TaskSpace 不等于认证隔离，用户登录态和 Cookie 不在两者间传递。
- 失败先看 runner 输出与 trace，证据不足再用 ego 调查，结论由 Playwright 原路径重放验证。ego 的截图、动作回执和模型判断只是线索，caseId/matrixId/attempt 和覆盖分母以 runner 为准。
- ego 与 Playwright 各自独立运行（ego nodejs 里不导入 Playwright、不启动额外浏览器），只传递脱敏观察事实。ego 故障记为辅助能力缺口，Playwright 测试和断言照常执行。

## 2. 核对私有配置与授权目标

- 按 [私有工作区](../setup-argus/references/storage.md) 使用 `projectDir/web-private.json`，由执行进程读取 base URL 及每个角色/租户的专用账号；目标只来自这份文件，项目配置、环境变量文件和共享账号都不作来源。测试范围取本 run 已登记的用户授权；直接调用同样建立 run。
- 首次目标操作前冻结目标指纹、探测证据和预算并通过 target 门禁。
- 缺少必需字段时只告知文件绝对路径与字段名，等用户自行编辑后重试，未补齐则 blocked。聊天和工具输出不得索取或回显账号密码。
- 未配置 allowedHosts 时只允许 base URL 的精确主机；配置后按显式白名单校验 base URL 和每跳重定向。超出授权目标即停止。
- 确认真实登录角色、租户、服务健康、构建版本。目标不可达或启动/网络故障记 error/BLOCKED，测试只面向已授权的远端目标。

完成条件：target 门禁通过。

## 3. 隔离认证与测试数据

- 每个角色实例/租户/worker/case 独立认证和 Context，可变资源按 runId+worker+attempt+caseId 隔离。同一用例的角色会话可同时保留，账号选择、生命周期及脱敏按 [多角色用例编排](../argus/references/multi-role.md)；角色会话不跨用例复用。
- 优先用业务 API 创建 fixtures，创建成功即登记精确资源 ID。
- 测试级 fixture 管可变对象，worker 级只共享安全连接/只读资源。

## 4. 接收脚本与执行断言

直接调用时先按 [脚本生成子技能](../argus/skills/script-generation/SKILL.md) 取得已发布脚本、discovery 与 scripts 门禁结果；UI 地图准备或缺口补探交给 [页面探索子技能](../argus/skills/page-exploration/SKILL.md)。从 Argus 进入时复用相同哈希的已完成交接。

两阶段脚本生成时，执行用 `cases/execution-cases.json` 中已发布入口；人工评审与原始计划仍绑定不可变的 `cases/cases.json`。先按 [产物生命周期](../argus/references/lifecycle.md) 完成 bind 和 scripts 门禁，审批文件保持原样，由 bind 对齐 runner。

- UI 断言验证真实行为；API 验证 HTTP、业务码、契约和后置状态。可组合 API 造数、UI 操作、API/授权只读 DB 核对。依据业务规则审查生成代码后执行，mock 依赖单独标注。
- 每条用例执行前判断是否需要 MySQL：需要时由主 Agent 按 [数据库核验规则](../argus/references/mysql.md) 调度独立 SQL agent 并汇总回执，业务 runner 只跑业务断言；不需要时不连数据库。
- 多角色用例先核对 [步骤计划与依赖](../argus/references/multi-role.md#步骤计划与依赖) 与批准用例一致，完整链在一个 test/Playwright worker 内执行；等待前置业务状态，只并行经确认独立的批次。前置失败阻断后继，收齐已启动独立分支结果后汇总一个用例结果，必需断言全部完成才 passed。

### 页面探针

供页面探索子技能调用。先完成第 1–3 节的隔离、配置与授权检查，然后只操作浏览器并返回脱敏观察回执，脚本交接、业务执行和整套完成条件都不进入。计划、预算、共享地图和生成任务放行归探索协调者。

- 定位优先 getByRole/getByLabel/getByTestId，其后稳定 CSS，XPath 兜底，按稳定性、唯一性和真实可用性验证候选。已验证候选定点查询，不为单个元素重拍整页 snapshot。按 frame/弹窗/容器限定结构读取，状态未变时共享同次结构证据。
- 探索截图默认关闭，只在视觉断言、歧义或必要证据时启用，优先相关区域，全页截图写明理由。等待用目标元素/业务状态及 Playwright actionability，固定 sleep 和逐步 networkidle 都不用。
- 导航、结构读取、locator 查询、截图分别计时，失败也记；每次调用用协调者按 allow 返回的剩余预算和 timeout 作真实超时。地图只存定位描述，不存 ElementHandle。
- 执行时局部验证当前状态与必要定位器；定位错误按 [诊断契约](../argus/references/page-diagnostics.md) 分类后，向页面探索子技能提交定点补探请求。保留必需截图及首次失败 trace/screenshot。

## 5. 冻结执行清单并分片

按 [资源规划契约](../argus/references/execution-planning.md#新-run-执行规划必需) 冻结新 run 并领取 binding。每个执行任务用 workers=1，可在单个用例内创建多个角色 Context，完整预约角色/租户账号组合；runner 在内存解析凭据并核对组内角色实例身份互异，退出且确认全部会话停止后才释放租约。角色增加不增加任务或 worker，外层独立用例仍按冻结并发与资源限制并行。

- 从 runner 真实发现数据生成 caseId+matrixId+automationRef 清单。
- 冻结用例、矩阵、预期分片、输入哈希，再按 suite/ID/标签/目录分片。资源无法隔离时串行。
- runner `retries=0`。失败后先出诊断包 `evidence/diagnosis/<caseId>-<attempt>.md`，再只定向重跑该用例（文件名+行号或 `-g`）。
- 每个 caseId 最多一次有证据的修复与修复后重跑；仍失败则停止自动修改并记录新旧错误。

## 6. 保存每次尝试的证据

- teardown 前采集安全的失败截图、trace、相关 console/network，API 保存脱敏请求/响应/correlation ID；API 截图 N/A。多角色按 [账号、证据与收尾](../argus/references/multi-role.md#账号证据与收尾) 记录步骤/批次、失败角色与前置结果，明细由 TestResult.evidence 引用。
- 认证信息不得进入附件；缺截图或无法安全留存的证据标 evidence_missing。
- 每个 attempt 记录时间、duration、环境、断言和 error。
- 原始 reporter 输出保存为 `evidence/playwright-results.json`，execution 门禁核对它；无法适配为契约时记 UNSUPPORTED，空结果不算通过。
- 截图检查准备清晰原图或局部图，交冻结的 vision 角色判断；业务状态仍由 runner、API 和必要 DB 断言。

## 7. 复现失败并核查根因

- 按 [页面探索与失败诊断](../argus/references/page-diagnostics.md) 选择证据、限制修复并记录用量。顺序是原始错误、前置数据、调用链、服务日志，最后才是必要视觉分析。
- 复现后按 decision-router 失败归因分类，产品/测试/环境/数据/flaky/unknown 分开；未知根因是待证实假设。
- 只在已有修复授权下修改产品。

## 8. 清理资源并检查执行门禁

- 按本 run 资源清单幂等清理并读回，只删精确登记的资源（进程中断后也一样，不按前缀批量删）。正常、失败、取消都在用例级 finally/fixture teardown 关闭全部角色 Context，部分创建失败也清理已创建会话；未确认停止的会话保留租约并登记待清理项。
- 取消时停止派发/子进程，留结果和待清理项。
- 分片写独立文件，核对完整性后跑 `phase_gate.py --phase execution`。

## 完成条件

- 批准范围内的用例有真实断言；失败证据完整，重试成功仍记 flaky，矩阵完整且无污染。只执行外部用例时结论限于该基线，保留关联缺口与 partial 状态。
- Git 状态与仓库生成文件没有本次带来的变化。
- 确认的产品缺陷与运行汇总交 bug-reporter，按已选 local/online/both 记录并读回；在线交付的证据上传后协作者可访问，本地正式交付不强制在线发布。
- 未执行或发布未完成的部分明确标为阻断。
- 临时认证状态只在个人受保护目录按生命周期清理；日志、报告及证据附件移除凭据和认证信息，脱敏不以目录权限代替。
