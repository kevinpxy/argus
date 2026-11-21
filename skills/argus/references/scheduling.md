# 调度

生成和执行各建一个队列，用 `argus/scripts/scheduler.py` 管理。脚本负责持久化领取、依赖、并发上限、资源互斥、attempt token 和计划校验（字段取值、独占输出、依赖无环）。宿主负责调用冻结角色、接收回执、操作 Playwright/Appium 和停止进程。调度之外，生成校验、人工评审、runner discovery 和 scripts 门禁照常执行。

## 所有子 Agent 的派发规则

适用于用例评审、页面探索、脚本、SQL 与报告等所有子 Agent，包括直接调用子技能和恢复任务。

**派满再等。** 首次等待前，把就绪任务按可用并发数全部启动；任一完成即回收补位。多个 spawn 依次返回 ID 不等于串行。

**并发数 C。** 由 `slots.effective_slots` 取 `execution.generationConcurrency`（`--concurrency`）、宿主硬上限（`--host-slots`）和冻结预算的最小值，都没给时为 10，`scheduler.py prepare` 把 C 及来源记入计划。宿主硬上限只取 setup 报告的 `agentSlots.value`，为 null 时不传；宿主临时估计的空闲数不算。拆波由切片脚本完成，`--concurrency` 只传配置里的真实上限。

**派发卡。** 派发前运行 `python3 <argus>/scripts/dispatch.py <runConfigPath> <role>`，只传它打印的非 null 参数。

- `agentType` 为 null 时省略 agent 类型；非 null 时原样传。宿主强制要求 agent 名时，只用本次会话实际列出的可用项。
- `resolvedEffort` 和 `configRevision` 只写回执。出现 `adjustmentRejection` 说明该 revision 未生效，按原因补证据或改用已生效的 revision。
- 宿主把强度编码在模型串里（pi 为 `Provider/模型ID:档位`）时，`modelParameter` 已可直接传。会话模型未记录时角色 BLOCKED，补 `--session-model` 后用同一张卡重派。
- 宿主工具当场报错即该次派发结束，记下错误后用同一张卡重派。能力缺失或策略不允许时 BLOCKED，该角色的工作留给具备能力的执行者。映射与强度见 [模型规范](../../setup-argus/references/models.md)。

**事件驱动等待。** 能异步唤醒的宿主派完就结束当前轮次，完成事件到达后立即 `finish` 并补位；`agentIdleSeconds` 过高说明在空等。整批返回的宿主（如 Cursor）把全部就绪任务放进同一条消息，超过上限才分批，每批取上限的整数倍，避免只剩 1 个的末批。

**任务包。** 写明只读输入、允许的 caseId/对象、独占输出和校验命令。共享文件拆成各任务独占的补丁或回执，由唯一协调者合并；计划、状态和汇总由协调者写。共享写入是拆分输出的信号，而非串行的理由。

**超时与检索。** 单条 shell 命令硬超时 120 秒，并受任务剩余墙钟约束。宿主设置真实超时，没有参数就监督进程并在截止时终止，确认停止后才回收失败。工具给核实后的绝对路径；检索限定在授权目录（`rg --files <目录>`），`/`、`~`、`$HOME` 这类根目录不做递归。

**合理等待。** 前置证据未就绪、人工审批未通过、真实设备/会话/账号/业务资源互斥、宿主单槽位或预算限流时按约束等待，并记录阻塞依赖与实际并发数。所有消费者共用的产物由一个任务先生成，独立分支继续并行。提速比例只来自同输入的实测。

## 规划

- **一个文件一个写入者。** Web 通常按独立 spec；Mobile 沿用现有 Appium 文件、页面封装和语言。共享模块按 [模块维护契约](script-modules.md) 分配唯一任务并先发布，消费者用 dependsOn 依赖它。公共任务不计入用例分母。
- **估时排序。** 按场景数、步骤、DB 断言复杂度、准备成本和历史同类耗时估 estimatedSeconds 并附依据。高优先级先行，同级先取较长任务。估时不额外调用模型。
- **分片。** 每任务 caseIds 上限由 `slots.shard_cap` 计算（4 到 10 之间），槽位少的宿主得到更少、更大的分片。强耦合任务按业务边界合并，业务义务保持完整。
- **回执先验再合并。** 产物缺失或为空用同一任务包重派。回收时记录实际开始、结束、等待和重派，无数据标 unknown。某组明显拖慢其他组时，后续计划沿业务边界细分。
- **只读输入冻结一次。** 同哈希的规则、页面地图和设备信息直接复用，来源、构建或设备状态变化才刷新。
- **补齐任务。** 派发包列明缺口、绝对路径、独占输出和完成条件。约 30 轮是检查点，届时保存已完成内容与未完成清单回报。超时保留已落盘进度，确认旧 worker 停止后按重派规则处理，范围保持不变。

## 新 run 执行规划（必需）

**冻结执行计划。** 实际任务已知后、首次执行 claim 前运行：

```text
python3 <argus>/scripts/execution.py <draft-plan.json> <runConfigPath> <inventory.json> <queue/plan.json> --web-private <projectDir/web-private.json> --mobile-private <projectDir/mobile-private.json>
```

只传范围内存在的私有文件。并行开关与上限的取值见 [执行并发](../../setup-argus/references/config.md#执行并发)，由该命令计算并随队列哈希冻结，同时记录 bindings 和缺资源任务的 blockedReason。资源减少时少启动或阻塞；增加资源并提高上限用新 run。命令只做规划，不启动 runner，也不代表门禁通过。

**inventory.json** 由宿主依据真实探测生成：

```json
{
  "hostSlots": ["machine:executor-1", "machine:executor-2"],
  "web": [{"id": "web-1", "ready": true, "resources": ["browser:machine:1"]}],
  "mobile": [{"id": "android-1", "ready": true, "authorized": true,
              "resources": ["device:actual-device", "port:machine:8200"]}]
}
```

- hostSlots 是本机跨 run 共用的稳定槽位，所有宿主和平台共用一个 registry。
- web 条目是已验证可建独立 Context 的槽位。mobile 条目对应已授权物理设备，端口已探测空闲，iOS 的 derivedDataPath 也登记为资源。
- route id 只是引用，凭据和认证状态留在私有文件。探测失败的 route 写 ready=false，缺资源的任务保持 blocked 并计入分母。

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
- routeIds 省略表示本平台所有已验证路线；矩阵任务限定路线。
- 业务先后用 dependsOn；共享可变对象登记跨 run 稳定的 business 资源名。
- isolationVerified 只在有隔离证据时为 true；未知时规划器给该任务全局串行锁。

规划器按依赖层和资源贪心匹配计算保守并发。账号租约同时按规范化 username 和可选 principalId 互斥，同一实际账号的别名在两个私有文件填相同 principalId。

**按 binding 启动。** claim 返回的 `binding` 是实际预约的路线、账号引用和资源，按它启动一个 workers=1 的 runner。runner 调 `execution.private_file` 和 `execution.resolve_accounts(data, binding)` 在内存解析凭据并核对身份，任务消息只含账号引用。私有文件改名、池重排或身份不匹配时用新 run。dataNamespace 再拼 worker/attempt token/caseId 隔离数据、trace、认证状态和输出。绑定和账号哈希只留在私有证据。

**宿主负责进程。** scheduler 只记账，子 Agent 和子进程由宿主创建。宿主不能并发时传一个 hostSlot 并报告串行。启动失败先证明没有遗留 worker/session 再 finish failed，证明不了就保留租约。恢复历史 running 会话前先核对原租约与执行者。

## 队列契约与调用

每阶段在私有 run 中写 `queue/plan.json` 和 `queue/state.json`。plan 含 schemaVersion=1、runId、inputHash、generationConcurrency、executionConcurrency 和 tasks，取值由 `scheduler.py` 校验：

```json
{
  "taskId": "mobile-login", "platform": "mobile", "kind": "generation",
  "taskType": "script", "dependsOn": [], "priority": 0,
  "estimatedSeconds": 240, "timeoutSeconds": 600,
  "maxAttempts": 2, "retrySafe": true,
  "outputs": ["mobile/tests/test_login.py"], "resources": []
}
```

taskType 写实际工作（script、shared-resource、db-assert、test 等）。outputs 是相对本阶段目录的独占路径，公共文件也要登记。

所有 run 共用一个机器级 `--leases <Argus产物根>/resource-leases.json`。claim 前核对 inputHash 对应的冻结输入仍一致。

```text
python3 <argus>/scripts/scheduler.py <plan> <state> claim  --leases <registry> --worker <agentId>
python3 <argus>/scripts/scheduler.py <plan> <state> status --leases <registry>
python3 <argus>/scripts/scheduler.py <plan> <state> finish --leases <registry> --task <id> --token <token> --outcome completed --stopped --evidence <receipt>
python3 <argus>/scripts/scheduler.py <plan> <state> report --leases <registry>
```

1. **claim** 先持久化预约再返回任务，null 表示暂无可领任务。拿到任务立即启动 worker，传 token、独占 attempt 目录和输入清单。宿主调用失败也登记 failed。
2. **finish** 在确认 worker 停止写入、验证产物内容、哈希和审批之后调用。completed 指产物已接受，与业务 passed 无关。失败写 outcome=failed 并保留真实错误。每次回收立即 claim 补位。
3. **发布**由 `lifecycle.py` 校验。共享文件单独验证哈希，依赖全部接受后才开始消费者。最后对全部业务任务做 discovery 和 scripts 门禁。
4. **超时**由宿主在每次等待返回后用 status 的 overdue 检查。先取消 worker、结束 Session，再 finish failed。超时保留资源且不自动重派；设备断连或 Session 无法确认关闭时保留租约并报告 blocked。
5. **重试**只在 failed、retrySafe=true 且未超 maxAttempts 时用 `retry --task <id> --token <旧token>`，下次 claim 产生新 token，迟到的旧回执被拒绝。业务执行默认 maxAttempts=1、retrySafe=false。已完成的上游保持原样，必须改时新建计划。
6. **恢复**先核对宿主、输入哈希、running worker 和真实 Session，过期的 pending 保持原状。孤儿租约在确证进程停止后由协调者在 registry 锁内清理并留证据。无法确认时保持 blocked，设备上只执行一次操作。

## 探索与脚本生成重叠

人工评审通过后，页面探索与脚本生成放进同一队列。页面任务用 kind=execution、taskType=exploration，计入 executionConcurrency；脚本用 kind=generation、taskType=script。槽位不足时串行并如实记录。

- 每个脚本任务 dependsOn 其用例涉及的全部页面任务和公共 fixture。纯 API 脚本没有页面依赖。
- 页面任务回执经真实探针校验、写入共享地图后才 finish completed。派发 spec 前对其完整 caseIds 做局部 check，保存地图快照和哈希；claim 后启动前再核对一次，失败就 finish failed。
- 同一浏览器会话或真机登记共享资源锁，页面有顺序依赖或数据无法隔离时串行。allow 检查、预算预约和事件合并由协调者串行处理。
- 全量执行仍等无 caseIds 的全量 check、全部脚本发布、discovery 和 scripts 门禁。记录首个 spec 就绪时间、全量生成墙钟和重叠区间。

## Web 执行

生成槽位与 Playwright workers 独立。每个执行任务按 binding 启动 workers=1 的 runner，所有 runner 的 workers 之和不超过 executionConcurrency。共享账号或资源无法隔离时登记 resources 让它们串行。reporter 保留，retries=0。

审批、会签这类跨角色用例按 [多角色用例编排](multi-role.md) 设计、生成和执行。

## Mobile 执行

- 生成不占设备。需要探针时先派设备探索任务准备地图，脚本读取固定快照。
- 执行前按 mobile-e2e-test 核对已授权真机，每个矩阵任务绑定真实 deviceId。resources 至少含 `device:<deviceId>`，同一设备跨 run 互斥；不同设备且数据隔离时可并行。
- 端口统一登记为 `port:<host>:<number>`。Android 核对 udid/systemPort，用到 WebView 或录像时核对 chromedriverPort/mjpegServerPort。iOS 核对 udid/wdaLocalPort/derivedDataPath 以及签名。只用空闲端口。参考 [UiAutomator2](https://github.com/appium/appium-uiautomator2-driver) 与 [XCUITest](https://appium.github.io/appium-xcuitest-driver/latest/guides/parallel-tests/) 对应版本文档。
- Session ID、实际 capabilities、驱动版本写入受保护证据。无论正常还是异常，先采证据，再在 finally 中 delete session、清理资源，确认 Session 结束后 finish。单设备最多一个执行会话；设备锁管不到后端数据竞争，后端账号和数据也要隔离。

## DB 与计时

**DB 断言。** 生成代码只写断言逻辑，业务库由独立 SQL agent 连接：派 `kind=execution`、`platform=shared`、`taskType=db-assert` 任务，复用冻结 reasoning 角色，按 [数据库核验规则](mysql.md) 收回执。任务写 `requiresLogin=false`（数据库认证仍必需），计入执行并发。后置核验 dependsOn 产生状态的任务，清理 dependsOn 核验；断言必需的前置基线先采集。普通 runner 只做业务断言，造数和清理走业务 API。

**计时。** 每个 attempt 关联 taskId、worker、platform、taskType、起止、超时、失败/重试和 evidence。`finish` 用产出文件的最后修改时间写 `workerSeconds` 和 `agentIdleSeconds`；整批返回的宿主上 `durationMs` 是槽位占用。`finish --usage <json>` 可附实测 llmSeconds、totalTokens、toolSeconds、queueSeconds 等，缺失保留 unknown。

- 阶段墙钟写 manifest.timing，有重叠时按区间并集统计，并行任务耗时之和只是累计。
- 设计交付至少记录 generation 与 designTotal，人工等待单独记录。去掉作废轮次的重算值只能当反事实估计。
- report 按平台与生成/执行分组统计占用时间、完成数、失败/重试和已知成本。利用率以实际分配槽位时间为分母，没有槽位轨迹就 unknown。Appium 另算设备占用，合理设备等待不计 AI 空转。
- 对照实验固定输入、模型、runner、环境和质量门禁，两端各跑一次比较墙钟、token、完成率与断言。提速结论只来自实测，模拟调度只证明调度行为。

## 专用并发账号池

启用执行并行时，引导用户在现有 `web-private.json` 或 `mobile-private.json` 中本地编辑 `accountPools`，格式为角色 → 租户 → 账号数组，无租户用空字符串。文件保持权限 0600，密码只存在于这些文件和 runner 内存中。创建模板只增加空字段。

```json
{
  "accountPools": {
    "admin": {
      "tenant-a": [
        {"username": "", "password": "", "principalId": "", "loginPolicyVerified": false}
      ]
    }
  }
}
```

模板空值需本地补齐，或移除可选的 principalId 后再校验。principalId 是同一实际登录主体的稳定标识，Web/Mobile 用别名登录同一账号时填相同值。登录策略与身份映射验证通过后才把 loginPolicyVerified 设为 true，并在私有 run 留下不含凭据的证据；未知时为 false，调度保守串行。即使为 true，同一账号仍互斥。每个 worker 分配独立专用账号或完整角色组合，认证缓存各自独立。

旧 accounts 按角色和可选 tenant 继续可用，缺省 tenant 为空字符串。同一角色/租户存在 accountPools 时以池为准，空池表示该组合不可用；没有池的组合才用 accounts。池不足时降低并行数，需要登录却完全没有匹配组合时阻塞该任务。无需登录的任务标 requiresLogin=false，可用空 accounts。移动校验器和 execution.py 共用同一账号校验逻辑，错误信息只描述字段。
