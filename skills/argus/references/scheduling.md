# 调度

生成和执行各建一个队列，用 `argus/scripts/scheduler.py` 管理。脚本负责持久化领取、依赖、并发上限、资源互斥和 attempt token。宿主负责调用冻结角色、接收回执、操作 Playwright/Appium 和停止进程。调度不替代生成校验、人工评审、runner discovery 或 scripts 门禁。

## 所有子 Agent 的派发规则

适用于用例评审、页面探索、脚本、SQL 与报告等所有子 Agent，包括直接调用子技能和恢复任务。

**派满再等。** 可启动数取当前就绪任务数、宿主硬上限、冻结预算和显式配置上限（如有）的最小值，再受资源约束。首次等待前把能启动的都启动；任一完成即回收补位。多个 spawn 依次返回 ID 不等于串行。

**并发数 C。** C = min(`execution.generationConcurrency`（经 `--concurrency`）, 宿主硬上限（经 `--host-slots`）, 冻结预算)，都没给时为 10。宿主硬上限只取 setup 报告的 `agentSlots.value`：Codex 读 `[agents] max_concurrent_threads_per_session`，未配置按实测 3；pi、Claude 无已知硬上限时为 null，不传 `--host-slots`。宿主临时估计的空闲数不是硬上限。`scheduler.py prepare --host-slots` 用这个 C，并在计划里记录 C 及来源。不要人为传 `--concurrency 4` 拆波。

**派发卡。** 派发前运行 `python3 <argus>/scripts/dispatch.py <runConfigPath> <role>`，只传它打印的非 null 参数。

- `agentType` 为 null 时不传 agent 类型，也不补具体名称；非 null 时原样传。宿主强制要求 agent 名时，只用本次会话实际列出的可用项。
- `resolvedEffort` 和 `configRevision` 只写回执，不当参数。出现 `adjustmentRejection` 说明该 revision 未生效，按原因补证据或改用已生效的 revision。
- 宿主把强度编码在模型串里（pi 为 `Provider/模型ID:档位`）时，`modelParameter` 已是可直接传的字符串。会话模型未记录时角色 BLOCKED，补 `--session-model` 后用同一张卡重派。
- 宿主工具当场报错即该次派发结束，记下错误后用同一张卡重派。能力缺失或策略不允许时 BLOCKED，主会话不能冒充。映射与强度见 [模型规范](../../setup-argus/references/models.md)。

**不 sleep 轮询。** 能异步唤醒的宿主派完就结束当前轮次，等完成事件唤醒后立即 `finish` 并补位。`agentIdleSeconds` 过高即无效空等。整批返回的宿主（如 Cursor）把全部就绪任务放进同一条消息；超过上限才分批，每批取上限的整数倍，不留只剩 1 个的末批。

**任务包。** 写明只读输入、允许的 caseId/对象、独占输出和校验命令。共享文件先拆成各任务独占的补丁或回执，由唯一协调者合并；计划、状态和汇总由协调者写。共享写入是拆分输出的信号，不是串行的理由。

**超时与检索。** 单条 shell 命令硬超时 120 秒，并受任务剩余墙钟约束。宿主设置真实超时，没有参数就监督进程并在截止时终止，确认停止后才回收失败。工具给核实后的绝对路径；检索只限授权目录（`rg --files <目录>`），禁止从 `/`、`~`、`$HOME` 递归。

**合理等待。** 前置证据未就绪、人工审批未通过、真实设备/会话/账号/业务资源互斥、宿主单槽位或预算限流时按约束等待，并记录阻塞依赖与实际并发数。所有消费者共用的产物由一个任务先生成，独立分支继续并行。没有同输入实测时不报告提速比例。

## 规划

- **一个文件一个写入者。** Web 通常按独立 spec；Mobile 沿用现有 Appium 文件、页面封装和语言。共享模块按 [模块维护契约](script-modules.md) 分配唯一任务并先发布，消费者用 dependsOn 依赖它。公共任务不计入用例分母。
- **估时排序。** 按场景数、步骤、DB 断言复杂度、准备成本和历史同类耗时估 estimatedSeconds，附依据。高优先级先行，同级先取较长任务。默认不为估时新增模型调用。
- **分片。** 每任务 caseIds 上限 = clamp(ceil(总用例数 / C), 4, 10)，只切出所需最少任务；一波装不下时补满到 C 的整数倍并按体量均衡。槽位少的宿主得到更少、更大的分片。强耦合任务按业务边界合并，不为凑满槽位拆散业务义务。
- **回执先验再合并。** 产物缺失或为空用同一任务包重派。回收时记录实际开始、结束、等待和重派，无数据标 unknown。某组明显拖慢其他组时，后续计划沿业务边界细分。
- **只读输入冻结一次。** 同哈希的规则、页面地图和设备信息不重复探索，来源、构建或设备状态变化才刷新。
- **补齐任务。** 派发包列明缺口、绝对路径、独占输出和完成条件。约 30 轮是检查点不是终点，届时保存已完成内容与未完成清单回报。超时保留已落盘进度，确认旧 worker 停止后按重派规则处理，不以缩小范围代替完成。

## 新 run 执行规划（必需）

**并行开关。** 读冻结 runConfigPath 的 `config.execution`。只有 `parallelEnabled=true` 允许并行，缺失或 false 时上限固定 1。启用后上限依次取 `maxConcurrency`、旧 `executionConcurrency`、旧 `workers`；都没填则只受实际资源限制。生成并发不受此开关影响。

**冻结执行计划。** 实际任务已知后、首次执行 claim 前运行：

```text
python3 <argus>/scripts/execution.py <draft-plan.json> <runConfigPath> <inventory.json> <queue/plan.json> --web-private <projectDir/web-private.json> --mobile-private <projectDir/mobile-private.json>
```

只传范围内存在的私有文件。输出独占创建，不覆盖已有文件，历史 plan/state 按原格式恢复。结果随队列哈希冻结，记录 executionPlanning、executionConcurrency、bindings 和缺资源任务的 blockedReason。资源减少只能少启动或阻塞，增加资源并提高上限需新 run。命令不启动 runner，也不代表任何门禁通过。

**inventory.json** 由宿主依据真实探测生成，不能用猜测数字：

```json
{
  "hostSlots": ["machine:executor-1", "machine:executor-2"],
  "web": [{"id": "web-1", "ready": true, "resources": ["browser:machine:1"]}],
  "mobile": [{"id": "android-1", "ready": true, "authorized": true,
              "resources": ["device:actual-device", "port:machine:8200"]}]
}
```

- hostSlots 是本机跨 run 共用的稳定槽位，所有宿主和平台共用一个 registry。
- web 条目是已验证可建独立 Context 的槽位。mobile 条目必须匹配已授权物理设备，端口已探测空闲，iOS 的 derivedDataPath 也登记为资源。
- route id 只是引用，不放密码、URL 凭据或认证状态。探测失败的 route 写 ready=false，缺资源的任务保持 blocked，不能跳过它宣称全量通过。

**执行任务字段**（生成任务不用）：

```json
{
  "requiresLogin": true,
  "accountRequirements": [{"role": "admin", "tenant": "tenant-a"}, {"role": "user", "tenant": "tenant-a"}],
  "isolationVerified": true,
  "routeIds": ["web-1"],
  "resources": ["business:environment:order-42"]
}
```

- requiresLogin 缺省 true；公开页面或 API 写 false，不受账号数量限制。
- accountRequirements 列完整角色/租户组合，整组一次性预约。
- routeIds 省略表示本平台所有已验证路线；矩阵任务必须限定路线。
- 业务先后用 dependsOn；共享可变对象登记跨 run 稳定的 business 资源名。
- isolationVerified 只在有隔离证据时为 true。

**规划器怎么算。** 按依赖就绪层和资源贪心匹配计算保守并发，不宣称最优装箱。登录策略或业务隔离未知的任务领取全局串行锁。账号租约同时用规范化 username 哈希和可选 principalId 哈希互斥；同一实际账号的别名必须在两个私有文件填相同 principalId。

**按 binding 启动。** claim 返回的 `binding` 是实际预约的路线、账号引用和资源，只能按它启动一个 workers=1 的 runner。runner 调 `execution.private_file` 和 `execution.resolve_accounts(data, binding)` 在内存解析凭据并核对身份；主 Agent 不把密码写进任务消息。私有文件改名、池重排或身份不匹配须新 run。dataNamespace 再拼 worker/attempt token/caseId 隔离数据、trace、认证状态和输出。绑定和账号哈希不进公共报告。

**宿主负责进程。** scheduler 不会自己创建子 Agent 或子进程。宿主不能并发时传一个 hostSlot 并报告串行。启动失败先证明没有遗留 worker/session 再 finish failed，证明不了就保留租约。恢复历史 running 会话前先核对原租约与执行者。

## 队列契约与调用

每阶段在私有 run 中写 `queue/plan.json` 和 `queue/state.json`。plan 含 schemaVersion=1、runId、inputHash、generationConcurrency、executionConcurrency 和 tasks：

```json
{
  "taskId": "mobile-login", "platform": "mobile", "kind": "generation",
  "taskType": "script", "dependsOn": [], "priority": 0,
  "estimatedSeconds": 240, "timeoutSeconds": 600,
  "maxAttempts": 2, "retrySafe": true,
  "outputs": ["mobile/tests/test_login.py"], "resources": []
}
```

- platform 为 web/mobile/shared；kind 为 generation/execution；taskType 写实际工作（script、shared-resource、db-assert、test 等）。
- outputs 是相对本阶段目录的独占路径，公共文件也要登记。
- generationConcurrency 由 `scheduler.py prepare` 按 `--host-slots`、`--budget-concurrency`、`--concurrency` 冻结；executionConcurrency 由上节规划器冻结。旧配置缺字段时生成按宿主槽位、执行按 1。

所有 run 共用一个机器级 `--leases <Argus产物根>/resource-leases.json`，不按 run、项目或平台另建。claim 前核对 inputHash 对应的冻结输入仍一致。

```text
python3 <argus>/scripts/scheduler.py <plan> <state> claim  --leases <registry> --worker <agentId>
python3 <argus>/scripts/scheduler.py <plan> <state> status --leases <registry>
python3 <argus>/scripts/scheduler.py <plan> <state> finish --leases <registry> --task <id> --token <token> --outcome completed --stopped --evidence <receipt>
python3 <argus>/scripts/scheduler.py <plan> <state> report --leases <registry>
```

1. **claim** 先持久化预约再返回任务，null 表示暂无可领任务。拿到任务立即启动 worker，传 token、独占 attempt 目录和输入清单。宿主调用失败也要登记 failed。
2. **finish** 在确认 worker 停止写入、验证产物内容、哈希和审批之后调用。completed 指产物已接受，不表示业务 passed。失败写 outcome=failed 并保留真实错误。每次回收立即 claim 补位。
3. **发布**由 `lifecycle.py` 校验。共享文件单独验证哈希，依赖全部接受后才开始消费者。最后对全部业务任务做 discovery 和 scripts 门禁。
4. **超时**由宿主在每次等待返回后用 status 的 overdue 检查。先取消 worker、结束 Session，再 finish failed。超时不释放资源也不自动重派；设备断连或 Session 无法确认关闭时保留租约并报告 blocked。
5. **重试**只在 failed、retrySafe=true 且未超 maxAttempts 时用 `retry --task <id> --token <旧token>`，下次 claim 产生新 token，迟到旧回执被拒绝。业务执行默认 maxAttempts=1、retrySafe=false。已完成上游不改，必须改就新建计划。
6. **恢复**先核对宿主、输入哈希、running worker 和真实 Session，不因过期自动恢复 pending。孤儿租约在确证进程停止后由协调者在 registry 锁内清理并留证据。宁可 blocked，也不重复操作设备。

## 探索与脚本生成重叠

人工评审通过后，页面探索与脚本生成放进同一队列。页面任务用 kind=execution、taskType=exploration，计入 executionConcurrency；脚本用 kind=generation、taskType=script。槽位不足时串行并如实记录。

- 每个脚本任务 dependsOn 其用例涉及的全部页面任务和公共 fixture。纯 API 脚本没有页面依赖。
- 页面任务回执经真实探针校验、写入共享地图后才 finish completed。派发 spec 前对其完整 caseIds 做局部 check，保存地图快照和哈希；claim 后启动前再核对一次，失败就 finish failed。
- 同一浏览器会话或真机登记共享资源锁，页面有顺序依赖或数据无法隔离时串行。allow 检查、预算预约和事件合并由协调者串行处理。
- 全量执行仍要等无 caseIds 的全量 check、全部脚本发布、discovery 和 scripts 门禁。记录首个 spec 就绪时间、全量生成墙钟和重叠区间。

## Web 执行

生成槽位与 Playwright workers 独立。每个执行任务按 binding 启动 workers=1 的 runner，所有 runner 的 workers 之和不超过 executionConcurrency。共享账号或资源不能隔离时登记 resources 让它们串行。reporter 保留，retries=0。

审批、会签这类跨角色用例按 [多角色用例编排](multi-role.md) 设计、生成和执行。

## Mobile 执行

- 生成不占设备。需要探针时先派设备探索任务准备地图，脚本读取固定快照。
- 执行前按 mobile-e2e-test 核对已授权真机，每个矩阵任务绑定真实 deviceId。resources 至少含 `device:<deviceId>`，同一设备跨 run 互斥；不同设备且数据隔离时可并行。
- 端口统一登记为 `port:<host>:<number>`。Android 核对 udid/systemPort，用到 WebView 或录像时核对 chromedriverPort/mjpegServerPort。iOS 核对 udid/wdaLocalPort/derivedDataPath 以及签名。被外部程序占用的端口不能用。参考 [UiAutomator2](https://github.com/appium/appium-uiautomator2-driver) 与 [XCUITest](https://appium.github.io/appium-xcuitest-driver/latest/guides/parallel-tests/) 对应版本文档。
- Session ID、实际 capabilities、驱动版本写入受保护证据。无论正常还是异常，先采证据，再在 finally 中 delete session、清理资源，确认 Session 结束后 finish。单设备最多一个执行会话；设备锁不防后端数据竞争，后端账号和数据也要隔离。

## DB 与计时

**DB 断言。** 生成代码不连业务库。需要查库时派独立 SQL agent 执行 `kind=execution`、`platform=shared`、`taskType=db-assert` 任务，复用冻结 reasoning 角色，按 [数据库核验规则](mysql.md) 收回执。任务写 `requiresLogin=false`（数据库认证仍必需），计入执行并发。后置核验 dependsOn 产生状态的任务，清理 dependsOn 核验；断言必需的前置基线先采集。普通 runner 不内联数据库断言，造数和清理走业务 API。

**计时。** 每个 attempt 关联 taskId、worker、platform、taskType、起止、超时、失败/重试和 evidence。`finish` 用产出文件的最后修改时间写 `workerSeconds` 和 `agentIdleSeconds`；整批返回的宿主上 `durationMs` 是槽位占用而不是 worker 耗时。`finish --usage <json>` 可附实测 llmSeconds、totalTokens、toolSeconds、queueSeconds 等，缺失保留 unknown。

- 阶段墙钟写 manifest.timing，不能用并行任务耗时求和代替；有重叠时按区间并集统计。
- 设计交付至少记录 generation 与 designTotal，人工等待单独记录。去掉作废轮次的重算值只能当反事实估计。
- report 按平台与生成/执行分组统计占用时间、完成数、失败/重试和已知成本。利用率以实际分配槽位时间为分母，没有槽位轨迹就 unknown。Appium 另算设备占用，合理设备等待不计 AI 空转。
- 对照实验须固定输入、模型、runner、环境和质量门禁，两端各跑一次比较墙钟、token、完成率与断言。无实测不得宣称提速，模拟调度只证明调度行为。
