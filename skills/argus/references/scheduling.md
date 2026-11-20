# Web / Mobile 共享调度

生成和执行分别建队列，使用 `argus/scripts/scheduler.py`。宿主负责调用冻结角色、接受回执、操作 Playwright/Appium 和停止进程；脚本负责持久化领取、依赖、并发上限、资源互斥及 attempt token。它不替代生成校验、人工评审、runner discovery 或 scripts 门禁。

## 所有子 Agent 的派发规则

本规则适用于来源采集、影响探索、用例生成、遗漏补齐、独立复核、评审表、脚本、SQL 与报告等所有子 Agent，包括直接调用子技能和恢复任务。先按当前独立就绪任务数、宿主实际可用槽位、冻结预算允许并发数及显式配置上限（如有）取最小值，结合资源约束计算可启动数；来源提取和只读影响探索不设固定 2/3 个上限，在首次等待前异步派满；任一完成即回收并补位，队列仍有可启动任务且有空闲槽位时继续派发。多个 spawn 调用依次返回 Agent ID 不等于串行，等待前必须启动其他就绪任务。

**并发数来源**：有效槽位 C = min(配置 `execution.generationConcurrency`（经 `--concurrency`），宿主硬上限（经 `--host-slots`），冻结预算)，都未给出时为 10。宿主硬上限只取 setup 报告的 `agentSlots.value`：Codex 读 `[agents] max_concurrent_threads_per_session`，未配置按实测 3（`source: observed-default`）；pi、Claude 等无已知硬上限时为 null，不传 `--host-slots`。宿主临时估计的空闲数不是硬上限。所有切片脚本用同一个 C：`scheduler.py prepare --host-slots`、`generation.py init-plan/refreeze --host-slots`、`render_review_table.py --plan-slices --slots`、`source_inputs.py prepare --slots`，并在 exploration.md 记录 C 及来源。不要人为传 `--concurrency 4` 拆波。

**严禁 `sleep` 轮询**：支持异步通知唤醒的宿主在一次性派发所有就绪子 Agent 后，必须立即结束当前轮次（不附带任何 `bash sleep` 或状态轮询命令），等待原生完成事件唤醒后立即 `finish` 并补位；`scheduler.py` 写入 `agentIdleSeconds` 过高即视为无效空等。

**整批返回的宿主（如 Cursor）**：同一条消息内的并行子 Agent 调用要等全部返回，无法做到完成即补位。这类宿主把全部就绪任务放进同一条消息一次派发；仅当任务数超过并发上限才分批，且每批任务数取上限的整数倍均衡，不留只剩 1 个任务的末批。能逐个回收的宿主继续完成即补位。

任务包明确只读输入、允许的 caseId/对象、独占输出及校验命令。共享文件先拆为各任务独占补丁或候选回执，全部必需回执通过后由唯一协调者合并；计划、状态和汇总文件由协调者写。共享写入是拆分输出的信号，不作为串行子 Agent 的理由。生成、修补与复核并发不受 `execution.parallelEnabled` 限制。

所有子 Agent 任务包写明单条 shell 命令硬超时 120 秒，并受任务剩余墙钟约束；宿主设置真实执行超时，无此参数时监督 session/进程并在截止时终止，确认停止后才失败回收。yield/wait 只控制返回间隔，不能当执行超时；无法监督取消时保持 blocked。给出核实后的工具绝对路径，已知路径用 `ls -l`，检索只限任务明确授权的仓库或 run 子目录，用 `rg --files <目录>` 或在该目录 `find .`。禁止从 `/`、`~`、`$HOME` 递归搜索，`| head` 不改变检索范围。用例生成 worker 的更严格只读边界与导入排障见 [生成共享契约](../../prd-to-cases/references/shared-contract.md#命令范围与超时)。

前置证据未就绪、人工审批未通过、真实设备/会话/账号/业务资源互斥，以及宿主单槽位或预算限流仍按既有约束等待；记录具体阻塞依赖或资源与实际并发数。各阶段的真实依赖保持不变。全部消费者都依赖的公共产物由一个任务先生成，独立分支继续并行；没有同输入实测时不报告提速比例。

## 规划

先按平台确认测试文件语言和 runner。Web 通常按独立 spec；Mobile 沿用现有 Appium 文件、页面封装及语言，不强制 `.spec.ts`。一个输出文件只有一个写入者，复杂文件可拆为独立文件后由主 Agent 合并。共享模块按 [模块维护契约](script-modules.md) 分配唯一任务并先发布，消费者通过 dependsOn 依赖它；调度完成表示已发布并冻结依赖哈希。公共任务不伪装成业务用例，不加入用例分母。

按场景数、步骤、预估 token、DB 断言复杂度、准备成本和历史同类耗时估计 estimatedSeconds；附估算依据到计划输入。默认用现有事实和轻量规则，不新增模型调用。确需语义依赖判断才批量复用 decision-router 的 Jev 题集及阈值。高优先级先行，同优先级先取预计较长的就绪任务。只有一个任务的小范围也有效；不要为了凑 5–6 组增加启动成本。短任务可在不冲突的前提下合并，空闲 worker 可复用，但必须传本次 token、范围和输入哈希，清除上次可变上下文。

影响探索和用例生成规划时，先识别可独立处理的业务域与依赖，再估计每组工作量、启动与交接成本以及宿主实际可用槽位和预算。影响探索的读法、互斥对象、6 分钟 partial 回执和 shell 上限以 prd-to-cases 的探索调度为准。用例生成与评审表分片的 shell 上限是 6，且不读仓库和 PRD 全文。探索回执和评审分片在进入合并前先按对应脚本核对产物存在且字节数大于 0，缺失或空文件用同一任务包重派。存在多个有意义的独立任务时，优先保留足够的就绪任务利用可用槽位；预计短任务的启动与交接成本抵消并行收益时可合并，强耦合任务按业务边界合并。复杂任务有五个独立任务且五个槽位可用时，可并行五组；小范围只有一个内聚任务时可单组。记录分组、合并依据、估计耗时和并发上限，不因凑满槽位拆散业务义务或压缩覆盖。分片大小随 C 变化：每任务 caseIds 上限 = clamp(ceil(总用例数 / C), 4, 10)，脚本只切出上限所需的最少任务；一波装不下时补满到 C 的整数倍，避免末批只剩零星任务，并按体量均衡，让整批最慢任务不显著长于其余。槽位少的宿主（如 Codex 3 槽）得到更少、更大的分片，避免细分片在宿主里排队拉长总墙钟；槽位多的宿主（如 pi）保持小分片并行。

收回任务时记录实际开始、结束、等待和重派；无数据标 unknown。比较估计和实际完成时间，若某组明显拖住其他组，在后续任务或新计划中沿可独立验证的业务边界细分；已冻结计划按原变更和回执规则处理。没有同输入实测时不声称提速。

共享只读输入冻结一次；worker 只读本任务清单和必要的跨任务契约。相同哈希的规则、页面地图及设备信息不重复探索；来源、构建或设备状态变化才刷新。业务执行顺序、设备排队与生成依赖分别记录。

补齐或证据核验任务的派发包列明具体缺口、已知文件及工具的核实后绝对路径、必要输入、独占输出和完成条件。独立文件读取、校验和互不依赖的问题按适用工具一次批量提交，输出保留文件和失败项对应关系，失败只补查相关项；避免一文件一模型轮次。每个补齐任务以约 30 轮为检查点而非完成门槛：届时先保存已完成内容、未完成清单和证据到独占目录并向主 Agent 回报，未完成不得标通过，主 Agent 可按原范围继续或拆分。按预计工作量设置任务截止时间；宿主或请求工具支持超时参数时显式设置并受截止时间约束，不支持时由宿主按截止时间检查并取消，不能假定参数生效。超时或请求挂起保留已落盘进度与真实错误，确认旧 worker 停止后按原重派规则处理，不以缩小范围替代完成。

## 新 run 执行规划（必需）

先从冻结 runConfigPath 读取 `config.execution`。只有 `parallelEnabled=true` 允许并行；缺失或 false 固定执行上限 1，不因旧 workers=2 或 executionConcurrency 自动开启。启用后用户上限依次取 `maxConcurrency` > 旧 `executionConcurrency` > 旧 `workers`；均未填写则仅受实际资源限制。setup 新默认不再注入 workers，避免默认值覆盖动态结果；旧 workers 仅在用户明确启用后作为上限。生成并发不受此开关限制。

主 Agent 在每个新 run 的实际任务已知后、首次执行 claim 前运行：

```text
python3 <argus>/scripts/execution.py <draft-plan.json> <runConfigPath> <inventory.json> <queue/plan.json> --web-private <projectDir/web-private.json> --mobile-private <projectDir/mobile-private.json>
```

只传范围内存在的私有文件。输出使用独占创建，已有文件不可覆盖；历史 plan/state 按原格式恢复，不重新计算。规划结果随队列哈希冻结，记录 executionPlanning、executionConcurrency、bindings 和缺资源任务的 blockedReason。后续资源减少时只可少启动或阻塞，增加资源并提高上限需新 run；其他阶段的执行计划沿用本 run 已冻结上限，再受本阶段资源限制。命令不启动 runner、不检查真实设备或登录策略，也不代表任何权限/评审门禁通过。

`inventory.json` 由宿主依据真实探测生成，不能用猜测数字：

```json
{
  "hostSlots": ["machine:executor-1", "machine:executor-2"],
  "web": [{"id": "web-1", "ready": true, "resources": ["browser:machine:1"]}],
  "mobile": [{"id": "android-1", "ready": true, "authorized": true,
              "resources": ["device:actual-device", "port:machine:8200"]}]
}
```

hostSlots 是本机跨 run 共用的稳定执行槽位，不能按 run 重命名；所有宿主/平台共用同一个 registry。web 条目代表可创建独立 Context 的已验证槽位；mobile 条目必须匹配已授权物理设备矩阵，端口已探测空闲且包含实际 driver 所需全部端口，iOS 的独占 derivedDataPath 也登记资源。route id 只是安全引用；不得放密码、URL 凭据或认证状态。宿主启动前再次核对资源及权限；探测失败的 route 用 ready=false，缺槽位/设备/匹配账号的任务保持 blocked，不能跳过它来宣称全量通过。

执行任务使用以下补充字段（生成任务不使用）：

```json
{
  "requiresLogin": true,
  "accountRequirements": [{"role": "admin", "tenant": "tenant-a"}, {"role": "user", "tenant": "tenant-a"}],
  "isolationVerified": true,
  "routeIds": ["web-1"],
  "resources": ["business:environment:order-42"]
}
```

requiresLogin 缺省 true；公开页面/API 明确写 false，此时不受账号数量限制。accountRequirements 必须列完整角色/租户组合；planner 从私有池计算组合，整个组合一次性预约。routeIds 可省略表示所有本平台已验证路线；设备/浏览器矩阵任务必须限制为对应路线。业务先后使用 dependsOn，共享可变对象登记稳定且跨 run 相同的 business 资源名。isolationVerified 仅在数据可隔离性有证据时设 true；未知保持 false。需要主观语义判断时批量使用既有 Jev 路由；布尔字段不替代证据。

规划器以依赖就绪层和资源贪心匹配计算保守并发，取宿主槽位、用户上限、浏览器/设备、端口、账号组合和业务锁可容纳任务数的最小值；不宣称最优装箱。账号登录策略未知或业务隔离未知的任务领取全局串行锁，与其他执行任务互斥。无资源时上限保留 1，但绑定为空且不可领取。账号租约同时使用规范化 username 哈希和可选 canonical principalId 哈希，跨平台同名账号也保守互斥；别名对应同一实际账号时必须在两个本地文件填写相同 principalId，无法确认映射或登录策略时 loginPolicyVerified=false。

claim 返回的 `binding` 是实际预约的路线、账号引用和资源集合；只能按此 binding 启动一个 workers=1 的 runner。runner 直接调用 `execution.private_file` 和 `execution.resolve_accounts(data, binding)`，在内存解析凭据并核对账号身份未漂移；主 Agent 不读取/复制密码到任务消息。私有文件改名、池重排或身份不匹配必须新 run。计划内 dataNamespace 再拼接 worker/attempt token/caseId，隔离业务数据、trace、认证状态和输出；清理仅处理本任务登记的数据。绑定、账号哈希也是受保护元数据，不输出到公共报告。

主 Agent 负责启动、收回和补位多个脚本执行任务；scheduler 只是领取/互斥程序，不会自行创建子 Agent 或子进程。宿主无法并发启动时传一个实际 hostSlot，报告串行。启动失败后先证明没有遗留 worker/session，才 finish failed；无法证明停止时保留租约。历史 running 会话恢复前先核对其原资源租约与当前执行者，不能将未登记账号的旧 run 与新 run 混跑；先完成/停止旧会话再启用新规划。

## 队列契约与调用

每阶段在私有 run 中新增 `queue/plan.json` 和 `queue/state.json`，不覆盖旧 GenerationPlan。plan 的 schemaVersion=1，包含 runId、inputHash（绑定本阶段冻结输入）、generationConcurrency、executionConcurrency、tasks：

```json
{
  "taskId": "mobile-login", "platform": "mobile", "kind": "generation",
  "taskType": "script", "dependsOn": [], "priority": 0,
  "estimatedSeconds": 240, "timeoutSeconds": 600,
  "maxAttempts": 2, "retrySafe": true,
  "outputs": ["mobile/tests/test_login.py"], "resources": []
}
```

platform 为 web/mobile/shared；kind 为 generation/execution；taskType 区分 case/script/shared-resource/db-prepare/db-assert/test 等实际工作。outputs 是相对本阶段最终目录的独占路径，公共文件也必须登记。generationConcurrency 取任务数、冻结设置（如有）、宿主可用槽位和预算上限的最小值；`scheduler.py prepare` 可传 `--host-slots`、`--budget-concurrency` 和可选 `--concurrency` 计算该冻结上限，领取时再受当前就绪任务数与宿主实时可用槽位限制；executionConcurrency 由上述新 run 资源规划器独立冻结。旧配置没有新字段时生成上限按实际宿主可用槽位确定，执行缺省 1。记录解析后的数值和来源，旧运行不原地迁移。

所有 run 使用同一个机器级 `--leases <Argus产物根>/resource-leases.json`；不能按 run、项目或平台另建 registry，否则无法跨运行互斥。state 路径在现有阶段目录内，调用者仅为主 Agent。plan 与 state/registry 使用不同文件；同一 state 始终使用同一 registry。claim 前核对 inputHash 对应的真实冻结输入仍一致。

```text
python3 <argus>/scripts/scheduler.py <plan> <state> claim --leases <registry> --worker <agentId>
python3 <argus>/scripts/scheduler.py <plan> <state> status --leases <registry>
python3 <argus>/scripts/scheduler.py <plan> <state> finish --leases <registry> --task <id> --token <token> --outcome completed --stopped --evidence <receipt>
python3 <argus>/scripts/scheduler.py <plan> <state> report --leases <registry>
```

1. claim 先持久化预约再返回任务；null 表示当前无可领任务，保留等待原因。宿主收到任务后立即启动/复用 worker，传 token、独占 attempt 目录及输入清单。claim 后宿主调用失败也要登记 failed，不丢失预约。
2. 任一 worker 完成即收取回执，确认停止写入，用已有 generation.py 验证内容、哈希及审批，再 finish。completed 指本任务产物/执行事实已接受，不表示业务测试 passed。失败则 outcome=failed，保留真实错误及证据。每次回收立即 claim 补位，不等待整批。
3. 用例阶段镜像 claim/finish 到现有 GenerationState 的 running/failed/attempts；生成回执仍走原契约。脚本产物沿用现有 generation.py 回执校验和合并契约，接受前确认当前 token 对应的 worker 已停止写入。共享文件任务单独验证其输出哈希，全部必需依赖接受后才开始消费者。最终对全部业务任务执行 discovery 和 scripts 门禁。
4. status 的 overdue 由宿主每次等待返回后检查；按最近 deadline 设置等待上限。超时先取消 worker/子进程、结束 Session，再 finish failed。超时本身不释放资源、不自动重派。设备断连、Session 关闭无法确认时保留 running 与租约并报告 blocked。
5. 仅 failed 且 retrySafe=true、未超 maxAttempts 时可显式 `retry --task <id> --token <旧token>`；后续 claim 产生新 token 和 attempt，迟到旧回执拒绝。生成重试先停止旧写入者，使用新 attempt 目录；业务执行默认 maxAttempts=1/retrySafe=false，只有诊断、幂等/补偿和定向重跑条件已验证才重试。已完成上游不修改；必须修改则新建计划并按原契约使传递下游失效。
6. 恢复先核对宿主、输入哈希、running worker 和真实 Session；不能因过期自动恢复 pending。队列采用原子写与跨 run 文件锁；崩溃可能留孤儿租约，核对 registry 的 runId/taskId/token、确证进程和 Session 已停止后，由协调者在相同 registry 锁内清理并留恢复证据。宁可 blocked，也不重复操作设备。

## 探索与脚本生成重叠

人工评审通过后，把页面探索与脚本生成放在同一阶段队列，复用 dependsOn，不新增并发配置。页面任务使用 kind=execution、taskType=exploration，计入 executionConcurrency；脚本仍为 kind=generation、taskType=script。宿主可用槽位不足时串行并记录实际方式，不声称已重叠。

协调者按探索计划合并页面任务并保留进入状态的 dependsOn；每个脚本任务依赖其全部用例涉及的页面任务及公共 fixture。页面任务返回独立回执，协调者用真实探针校验本任务全部必要元素，写入共享地图后才 finish completed。随后对待派发 spec 的完整 caseIds 执行局部 check，保存不可变地图快照、哈希和回执；claim 后启动 worker 前再次核对，失败则停止并登记 failed，不启动生成。全量 cases 与 requiredMatrix 始终不变。纯 API 脚本没有页面依赖。

同一浏览器会话或真机登记共享资源锁，页面有顺序依赖或后端数据无法隔离时串行；不同隔离会话才可并发。allow 检查、预算预约和事件合并由协调者串行处理，不能重复使用同一份剩余预算。页面完成即释放会话资源并补位，脚本生成不占设备。探索任务不计业务用例或通过数量。

全量执行仍等待无 caseIds 的 check、全部脚本发布、discovery 和 scripts 门禁。人工评审通过即接受执行。相关地图失效沿现有新计划规则重建受影响下游，保留无关且仍有效的产物。记录首个 spec 就绪时间、全量生成墙钟及探索/生成重叠区间；无真实时间记录不宣称提速。

## Web 执行

生成槽位与 Playwright workers 独立。当前 claim/binding 路径仍按每个执行任务启动 workers=1 的 runner；多个 runner 的 workers 总和不能超过 executionConcurrency。这是现有资源绑定边界，不因增加业务角色而额外启动 runner。共享可变账号/业务资源不能隔离时登记 resources 使其串行；保留 reporter 和 retries=0，认证、证据与清理遵守下方规则。

### 多角色用例编排

以下是 Web 用例设计、脚本生成与执行的共同约定；scheduler 只调度用例任务，不执行用例内部步骤 DAG。生成 Agent 将依赖编译为测试代码，运行时由 Playwright 执行。

本节是术语的权威来源：

| 名称 | 职责与边界 |
|---|---|
| Runner | Playwright Test 运行器，启动 worker、管理测试运行并汇总结果；不是 Argus Agent。一次运行可管理多个 worker，不要求为单个用例专门启动 runner |
| Playwright worker | Runner 的测试执行进程；一条跨角色业务链作为一个完整 test 交给一个 worker，独立用例可由其他 worker 执行 |
| Browser Context | worker 内创建的独立浏览器会话；每个角色实例独占 Context 和登录态，生命周期限于当前用例 |
| Page | 角色 Context 内的标签页，执行该角色的页面操作；同一 Context 的多个 Page 仍共享身份 |
| Agent / 生成 worker | 分析依赖并生成、校验脚本的智能体或生成任务执行者；与 Playwright worker 区分 |

设计与生成时，审批、会签、通知等完整链保留一个 caseId；每个必需 matrixId、attempt 对应一个 test 和一个用例结果，不按角色拆成多个测试、执行队列任务或结果。测试通过 browser.newContext() 为各角色实例创建 Context 和 Page；角色切换时保留各自登录态，无须退出重登。不同用例不复用角色 Context、认证状态或可变业务数据。

#### 步骤计划与依赖

脚本生成前，在现有脚本任务 notesFile 中按 caseId 记录步骤表：节点 ID、原步骤 ID/断言位置、角色实例、操作或断言、所需/产生的业务状态、dependsOn、读写资源、batchId、并行安全依据或待确认原因。节点 ID 在用例内唯一；同一步骤的操作和断言可拆为不同节点，均须追溯到批准用例。角色使用脱敏别名，系统检查注明使用的授权 API 或角色会话。

核对依赖存在、无自依赖或环、覆盖全部批准步骤与断言。依赖不确定时按批准步骤顺序串行并标明原因；业务预期不明确则返回用例评审。断言依赖产生目标状态的操作及必要状态确认；等待使用可观察业务状态，不用固定 sleep 代替依赖。

按拓扑顺序安排批次：只有全部前置 passed、彼此无依赖、不争用同一 Page/可变数据/互斥资源，且业务规则允许同时操作的节点才同批并行。同角色不同 Page 的共享状态也须核查。Promise.all 只用于独立动作；需完整记录分支失败时使用 Promise.allSettled 或每分支捕获并记录，等待所有已启动分支结束后再进入下一批或 teardown。

一个分支失败时，保留无关分支结果，阻断依赖它的后继；原有首次失败即停在此指停止失败分支及其后继，不丢弃已启动的独立分支结果，不自动重试。没有失败依赖的其他分支可按计划继续。

| 节点 | 角色 | 操作/断言 | dependsOn | 批次 |
|---|---|---|---|---|
| submit | 申请人 | 创建并提交申请 | 无 | B1 |
| pending | 申请人 | 确认申请单生成且待审批，保存单号 | submit | B2 |
| approve | 审批人 | 按该单号打开并通过 | pending | B3 |
| approved | 审批人 | 确认该申请已通过 | approve | B4 |
| applicant-result | 申请人 | 查看该申请的通过结果 | approved | B5 |
| copied-notice | 抄送人 | 查看该申请的审批通知 | approved | B5 |

最后两项只有在通知依赖审批完成、检查互不修改状态时才同批；若查看触发共享已读状态等冲突则串行。加入 applicant-result → copied-notice 依赖后，通知检查改为 B6。单号在本 test 内存中传递，各角色定位并核对同一业务对象。

#### 账号、证据与收尾

- accountRequirements 按角色实例列完整需求；多个同角色账号可重复列相同 role/tenant，按需求顺序映射 binding.accountRefs。runner 在内存解析后须核对各实例身份互异（规范化 username 及已配置 principalId）；当前 planner 不保证组内账号互异，重复绑定须阻断并交协调者处理，不直接运行。无完整可用组合则 blocked 或等待资源，不共享账号抢占会话。
- 创建 Context 前确认 binding 覆盖全部角色账号及用例资源。租约持有到全部角色 Context 关闭；用例内并行不扩大冻结资源或授权范围，Context 数量不计为额外 worker 槽位。不能隔离的共享资源串行。
- 每个 attempt 的结构化步骤明细保存到隔离证据目录，由现有 TestResult.evidence 引用。每节点记录 caseId、matrixId、attempt、脱敏角色、Context 别名、节点 ID、原步骤/断言引用、dependsOn、batchId、开始/结束时间、状态、脱敏错误及证据引用。blocked 节点时间为 null，列出阻断前置及其结果；已启动节点取消记 cancelled，不伪造执行时间或 passed。
- teardown 前采集失败角色、步骤及相关前置结果的必要截图/trace。凭据、Cookie、Authorization、token、storageState 不进入日志、报告或附件。登录阶段关闭截图/trace/网络正文等敏感采集；已认证 trace 也可能含认证信息，只保留经实际检查确认已移除认证信息的附件。无法安全处理则不保留该 trace，记录 evidence_missing 与原因，按原证据门禁报告缺口，不把私有目录当作脱敏。
- 全部必需节点及断言 passed 且证据满足原契约，整条用例才 passed；断言失败记 failed，基础设施故障记 error，前置缺失记 blocked，取消记 cancelled。失败与 blocked 后继同时存在时保留原失败，不将整条用例降为 passed 或只报告 blocked。步骤数、角色数不加入用例通过分母。
- 正常、失败、取消均先完成安全采证，在 test 级 finally/fixture teardown 中尝试关闭所有已创建 Context（含部分初始化失败），逐项记录关闭失败。业务数据按已登记精确 ID 和现有规则回收；进程被强制终止时由协调者恢复清理，未证实会话停止不得释放租约。输出与临时认证资源沿用 run/worker/attempt/case 隔离路径。

计划沿用 notesFile，运行明细沿用 evidence，不向 cases.json、脚本 plan/result 或 execution-cases.json 增加必填字段；批准用例与派生用例仍仅 automationRef 不同。发布、bind、discovery 和结果汇总沿用原契约。以上为生成与执行约定，现有通用门禁不自动证明步骤 DAG、并行安全或脱敏有效，须核对实际脚本和执行证据。

#### 验收检查

交付多角色脚本时核对以下结果；仅 discovery 或模拟调度不能宣称真实业务验收通过：

1. 申请人、审批人的完整链仅发现一个测试入口；同一 worker 的两个独立 Context 同时保留登录态，无须退出重登。
2. 提交 → 待审批确认 → 审批 → 通过确认 → 申请人核对严格按依赖执行，断言不提前。
3. 独立角色检查同批执行，证据时间区间实际重叠；加入依赖后按序执行。
4. 注入前置失败后，依赖后继 blocked，无关分支结果完整保留，整条用例不通过。
5. 附件不含凭据和认证信息；成功、失败、取消及部分初始化失败均关闭已创建 Context，精确登记数据清理及缺口。
6. 资源允许且外层已启用并行时，独立用例仍可并行；增加角色不增加 worker 或独立结果。

## Mobile 执行

生成不领取设备；定位器需要探针时，先用单独设备探索任务准备相关地图，依赖就绪的脚本读取固定快照，其他页面探索可继续。执行前按 mobile-e2e-test 探测并核对已授权真机，逐个矩阵任务绑定真实 deviceId；多台选择遵守既有授权规则。执行 resources 至少包含 `device:<真实deviceId>`，同一设备跨 run 互斥；不同设备且数据隔离时可并行。

根据实际安装的 driver 版本验证配置，并将占用的主机端口统一登记为 `port:<host>:<number>`，不能按 driver 名分别命名同一端口。Android 核对独立 udid/systemPort，WebView/录像使用时核对 chromedriverPort/mjpegServerPort。iOS 核对独立 udid/wdaLocalPort/derivedDataPath，录像使用时核对 mjpegServerPort，并验证签名和 provisioning。配置必须与租约一致；已被外部程序占用的端口不能使用。参考 [UiAutomator2](https://github.com/appium/appium-uiautomator2-driver) 与 [XCUITest](https://appium.github.io/appium-xcuitest-driver/latest/guides/parallel-tests/) 的对应版本文档。

Session ID、实际 capabilities、探测时间和驱动版本写入受保护执行证据。正常结束或异常路径都先采证据，再在 finally 中 delete session、清理登记资源，核对 Session 已结束后 finish 释放。共享后端账号/数据也要隔离；设备锁不能防止后端数据竞争。单设备最多一个执行会话，生成仍可多并发。registry 仅约束遵守本契约的 Argus 调用，不管理外部 Appium 客户端。

## DB 与计时

DB 断言代码可独立生成共享 helper；不为生成代码连接业务数据库。正式测试需要查库时，主 Agent 派发独立 SQL agent 执行 `kind=execution`、`platform=shared`、`taskType=db-assert` 任务，复用冻结 reasoning 角色；按 [数据库核验规则](mysql.md) 接收并合并回执。任务使用 `requiresLogin=false`（仅免除 Web/Mobile 账号绑定，数据库认证与授权仍必需），保留业务资源锁和实际隔离证据，计入冻结执行并发上限。后置核验 dependsOn 产生业务状态的任务，清理任务 dependsOn 核验任务；前置基线如为断言必需，则先派 SQL agent 采集，业务任务依赖其回执。普通 runner 不内联数据库断言，生成的 helper 仅供 SQL agent 调用。DB 环境准备不触发业务数据库探测；造数和清理由业务 API 负责。

每 attempt 关联 taskId、worker、platform、taskType、开始/结束、超时、失败/重试和 evidence。`finish` 自动用 worker 产出文件的最后修改时间写入 `workerSeconds`（worker 实际耗时）和 `agentIdleSeconds`（产出后等待整批回收的空闲）；整批返回的宿主上 `durationMs` 是槽位占用，不是 worker 耗时，分析并发效率看这两项。`finish --usage <json>` 可附实测 llmSeconds、totalTokens、toolSeconds、queueSeconds、dependencyWaitSeconds、resourceWaitSeconds、agentIdleSeconds；缺失保留 unknown。宿主另外记录分析、生成、环境准备、E2E 执行、结果分析/报告的墙钟区间及可用槽位变化，写 manifest.timing 和本次计时证据。阶段墙钟不能由并行任务耗时求和替代。设计交付从输入接收到最终文件发布另设总区间（manifest.timing 的 designTotal），保留失败与返工在内的实际墙钟；去掉作废轮次的重算值单列为反事实估计，不能当实测提速。已嵌入 input 的探测不再重复相加；阶段有重叠时按区间并集统计活动时间。设计交付至少记录探索、汇总、用例生成每轮、冻结、呈现、核对/发布的开始和结束，人工等待单独记录。复用 manifest.timing 和现有任务回执，首阶段开始即打点；只有 mtime 的历史数据标为产物时间边界估计，重叠区间按并集计算总墙钟，未知起点保留 unknown。

report 按平台与生成/执行分组，统计占用时间、完成数、失败/重试和已知成本。占用包含 LLM/工具等待，不等于实际推理工作时间。利用率用该平台实际分配槽位时间积分作分母、worker 占用区间作分子，跨平台共享槽位不得重复计算；没有槽位轨迹则 unknown。Appium 另算设备会话占用/授权可用设备时间，合理设备等待不能计为 AI 空转。不能从完成时间差推断 LLM、工具或依赖阻塞。

对照实验必须固定输入/用例覆盖、模型、runner、环境与质量门禁，两端分别跑基线和新队列，比较全过程墙钟、token、完成率与断言。1295s→约780s 仅是已有 Web 场景目标；无实测不得宣称达标，模拟调度测试只证明调度行为。
