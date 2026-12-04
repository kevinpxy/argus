# MySQL 场景核验

目标是让必需的数据库断言只由真实查库结果满足。是否查库在端测前按已批准用例判断；只核验本次授权目标。连接配置见 [MySQL 项目配置](#mysql-项目配置)，run 冻结 projectId 及非敏感目标指纹，重试和恢复时核对目标未变。数据库只读，造数与清理走真实业务流程（UI 或业务 API）和既有资源清理规则。配置或授权缺失时相关用例 blocked，运行时连接或查询异常为 error，API 成功不能代替必需的数据库断言。

## 1. 判断是否查库

判断依据是断言的真值在哪里：结论要靠库表里的事实才能成立时必查，与功能是读还是写无关。用例批准后、端测开始前，为每条已批准用例在 `cases/db-checks.json` 写结论和理由：`{"schemaVersion":1,"checks":{"<caseId>":{"level":"required","reason":"归档状态只在库表"}}}`，`level` 取 `required` 或 `na`。这份文件属于执行设计，用例本身保持只描述测什么。以下四类场景的用例标 `required`：

| 场景 | 典型断言 | SQL 核对内容 |
|---|---|---|
| 写入业务数据 | 新增、提交、审批、转化、删除后的结果 | 落库字段、状态值、关联关系，及库表状态与页面展示一致 |
| 按存储属性筛选或可见 | 归档/草稿被隐藏、未转化线索纳入、多来源合并、跨租户或越权记录被隐藏 | 被纳入和被排除记录的 ID 及其状态、来源、归属、租户 |
| 展示值即库表值 | 卡片显示实际归属人/审批状态、空字段显示「-」 | 逐字段比对页面值与库表值，空值确认库中确为空 |
| 条数或金额 | 共 N 条、合计金额、库存 | 符合业务条件的记录数或汇总值 |

写入或条数的结论已由其他证据证明时（如提交被替身拦截、条数已由专用名称造数回执证明）标 `na`，并在 reason 写明依据。纯界面交互、输入校验、故障注入和性能用例标 `na`。

同一条目用 `data` 写造数计划，列出该用例每条 [`data` 前置](contracts.md#前置数据证据) 的来源：`"data":[{"index":1,"via":"ui","platform":"web","role":"admin","entry":"后台品牌管理新建品牌后归档"}]`。`via` 按优先级取 `ui` 或 `api`（`platform` 取被测端以外的一端即为跨端造数；`role` 写造数所用账号的角色，与私有文件 `accounts` 或 `accountPools` 的角色名一致，有租户再写 `tenant`）、`sql`（确无造数入口，只读复用已有记录）、`none`（造不出，用例将记 blocked）；`entry` 写造数入口，`sql`/`none` 写原因。多角色或同角色多实例字段见 [多角色编排](multi-role.md#账号证据与收尾)，校验以 `db_review.py` 与 scripts 门禁输出为准。

拿不准是否查库时标 `required`：多查一条只是只读查询，漏查才会削弱结论。写完运行 `python3 <argus>/scripts/db_review.py <runDir>`，规则能定的部分直接放行，例外以它的输出为准交人员处置。输出 `READY` 即可继续；输出 `NEEDS_CONFIRMATION` 时把其中的 `question` 原样交给人员，`missingConfig` 或 `mysql` 有缺项时同时拉起本机配置页：取 ensure-run 返回的 `configUi.webFormCommand`，`--platform` 换成输出的 `configPlatform`，`--stage` 用 `execute`。配置补齐后重新运行 db_review.py。人员给出已有记录 ID 时，把该项改为 `sql` 并在 `entry` 写明 ID；判定有误就改清单。改完把原始回复存进 run，运行 `db_review.py <runDir> confirm --raw <回复> --actor <人员> --recorded-at <带时区时间> --source-ref <消息引用>`；人员同意跨端造数时加 `--authorize-cross`，授权存在项目级。何时需要重新询问、回执是否有效、脚本计划是否与造数计划一致，以 db_review.py 与 scripts 门禁输出为准。

`required` 用例要判 passed 必须有 SQL 核验通过回执，以 execution 门禁输出为准；MySQL 未就绪或无权限时该用例记 blocked 并写明缺项，业务断言照常执行、结果保留在证据里。需求含糊时标 `needs_clarification`。对需查库的用例绑定 caseId、AC、业务证据、页面观测状态、表与字段。前置记录确无造数入口时的只读取数见 [前置数据证据](contracts.md#前置数据证据)。

## 2. 派发 SQL agent

人工评审及执行前置门禁通过后，按 [DB 断言任务](scheduling.md#db-断言任务) 与 [数据库核验提示词](agents.md#数据库核验) 派独立的 `db_assertion` 子 Agent，使用该角色冻结的模型与强度。直接调用 Web/Mobile 技能、恢复、重试和串行模式都保留独立 SQL agent。宿主无法创建子 Agent 或子 Agent 无法使用数据库工具/驱动时，相关用例 BLOCKED，由具备能力的执行者完成。

- **委派内容。** runId、caseId、matrixId、attempt、taskId/token、projectId、目标指纹、AC、业务证据、页面观测状态与关键展示值、唯一业务 ID 引用、查询与预期、截止时间、私有配置路径和独占回执路径。凭据由 SQL agent 在本机读取，不进入委派消息。
- **时序。** 业务执行者交付本次操作的唯一 ID、业务证据和页面观测状态后才放行后置核验。需要前后差值时，SQL agent 在业务操作前采集基线，两次读取都属于正式测试。登记过 SQL 核验的业务资源由主 Agent 在核验结束后清理，runner 的 fixture teardown 保留它们；失败时先保存证据再清理。

## 3. 执行查询

1. 当前宿主有专用 MySQL 工具就用它，否则在 run 私有 harness 用合适的驱动。
2. 冻结目标、业务关联键、经审查的参数化单条 `SELECT`、预期字段及值、最大行数、轮询间隔和截止时间。标识符来自审查过的固定模板，用户数据只作参数。账号由数据库侧限制为目标表或视图的 `SELECT`；锁定读、存储过程、写文件等有副作用的语句都在范围之外。
3. 验证连接目标和服务身份，设置连接与查询超时和结果上限。用本次业务操作返回的唯一 ID 查询；异步核验每次用新事务或自动提交读取最新可见状态，直到满足预期或截止，记录读取目标及可能的副本延迟。状态、数量、金额与页面展示状态用代码精确比较，确认库表实际值同时符合业务预期与页面当前展示。

## 4. 回执与判定

SQL agent 把任务标识、实际 agent ID、查询模板标识、预期/实际、逐项断言、起止时间、脱敏证据路径和 passed/failed/blocked/error 写入独占 attempt 回执，只返回核验事实。主 Agent 将采纳的回执写入 `evidence/<caseId>/db-assert.json`：`{"caseId","status","agentId","assertions":[...],"evidenceRefs":[...]}`，字段要求以 execution 门禁输出为准。日志和报告只含脱敏摘要，密码和完整记录留在本机。主 Agent 校验回执的目标、业务 ID、矩阵、attempt/token 与当前任务一致；旧回执、缺字段或缺证据按未完成处理并阻断交付。

主 Agent 合并业务结果与数据库结果，不新增分母、不重复计数。业务断言与全部必需 SQL 断言均 passed 才 passed；库表值与业务预期不符，或库表状态与页面展示状态不一致，均判 failed，连接/查询异常为 error，配置/权限/能力缺失为 blocked，多类问题并存时各自保留。连接成功本身不算断言通过；无需查库时数据库项 N/A。队列 completed 只代表回执已接收。

## MySQL 项目配置

MySQL 与 Web、Mobile 共用同一个 projectDir，使用 `projectDir/mysql-private.json`。执行时用 host_config.py 返回的 projectDir；已有 run、Web 或 Mobile 上下文的 projectId 直接复用。上下文无法唯一确定且有多个候选时，展示可辨认的非敏感目标请用户选择，项目切换只按用户明确指定进行。

ensure-run 的执行阶段只报告 MySQL 配置状态。db_review.py 报告 MySQL 缺项或用户要求配置时，用 [本机配置页](../../setup-argus/references/interaction.md#本机配置页优先默认) 填写并可点「测试连接」。配置页无法使用时，文件缺失才创建权限 0600 的空模板：`{"host":"","port":3306,"database":"","username":"","password":"","tls":{"enabled":true,"caFile":""}}`，用户在本机填写，Agent 只报告绝对路径和缺失字段名。按实际环境设置 TLS，启用时验证服务器身份，需要指定 CA 时填 caFile。缺少配置只表示 MySQL 尚未就绪，不需要数据库的用例照常执行。

**连接验证的时机。** 只在显式 setup 中首次配置完整、连接信息变更后，或用户明确要求测试连接时执行；普通测试准备和 doctor 只检查本地配置完整性。用宿主 MySQL 工具，没有时用已安装的客户端或私有环境驱动执行 `SELECT 1`。配置页「测试连接」的结果只作即时反馈，验证记录仍按下文写入。配置不完整为 `NOT_CONFIGURED`，连接失败为 `ERROR`，实际连接与查询成功才为 `READY`。连通成功不代表账号只读，执行查库用例前由数据库侧确认权限。

**验证记录。** 宿主在 `projectDir/mysql-verification.json`（0600）保存最近一次验证的 status、testedAt，以及配置文件和所引用 CA 文件的本地版本标识（绝对路径、inode、size、mtime_ns、ctime_ns）。检查前后版本一致才接受结果，无法证明未变时按待验证处理。setup 只在记录缺失、版本变化或用户要求时探测一次，失败保留 ERROR，用户明确重试后再验证。普通准备展示「配置完整，历史验证通过／待验证／历史验证失败」及时间；运行时 SQL agent 仍验证实际连接目标和只读授权。

旧的独立 MySQL 配置由用户指出后才处理：先确认其所属 Argus 项目和目标，再迁移到对应 projectDir，原文件保留到用户明确要求移除。
