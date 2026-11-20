# 阶段门禁与反绕过

独立阶段与组合任务按 [工作流组合](workflows.md) 选择必需门禁。设计阶段使用 dispatch 和来源核对，不跑覆盖脚本，也不调用要求地图和 discovery 的 cases 门禁。人工评审通过即接受执行。脚本发布后仍须 review、scripts、真实 discovery 和适用的全量地图 check。设计完成不替代人工审批；完整工作流保持下列门禁。

本文件把主流程中易被跳过的要求变成可执行检查。门禁只核对过程证据是否存在且自洽，不判断业务结论。

命令：`python3 <本目录>/../scripts/phase_gate.py <runDir> --phase <target|dispatch|cases|presentation|execution|report>`
退出 0 = PASSED，退出 2 = BLOCKED，输出缺口清单。任一阶段 BLOCKED 时停在该阶段，不进入下一阶段，不能用内容完整代替过程完整。

`cases` 与 `presentation` 阶段调用 `prd-to-cases/scripts/coverage_check.py` 校验本轮规则义务和组合矩阵覆盖，包括适用业务维度、二维组合定论、越界签署和覆盖率阈值。[按需历史对比](../../prd-to-cases/SKILL.md#5-一次补齐遗漏并审查) 是评审材料，独立于阶段门禁。

## 门禁一：目标冻结（评审门禁放行后，首次 Web 探索或业务执行前必须 PASSED）

目标只能来自本项目 `projectDir/web-private.json` 的 `baseUrl` 与 `accounts`。

- 必须实际探测运行中的目标（HTTP 状态、构建版本或健康接口），把结果写入 `manifest.target`：`baseUrl`、`hostHash`（主机名或 IP 的 SHA-256 前 12 位）、`source`、`probedAt`、`probeEvidence`。
- `source` 只允许 `web-private.json`。项目内文档、项目 Playwright 配置、`.env`、docker-compose、本地运维手册、源码默认端口可以作为了解业务的输入，**不能**作为目标来源。
- 禁止为测试自行启动、复刻或搭建被测环境：本地后端、本地前端开发服务器、容器编排、反向代理、mock 服务都不允许。理由是本地环境与目标版本/数据不一致，且让"目标"从配置消失。目标不可达时按 error/BLOCKED 处理，等待人员恢复，不降级到自建环境。
- `baseUrl` 为空、账号缺失或只有一项而用例需要多角色时 BLOCKED，只报告文件绝对路径与缺失字段名。
- harness 中不得出现 `localhost`、`127.0.0.1`、`0.0.0.0` 作为目标主机；端口探索由 `baseUrl` 决定，不由项目运维文档决定。

## 门禁二：并行调度（阶段 3，进入阶段 4 前必须 PASSED）

影响探索与用例生成由宿主子 Agent 完成，主会话只写计划、调度状态和最终材料。

- 影响探索：按 [调度规则](../../prd-to-cases/references/impact-exploration.md) 对独立就绪任务并行派发，单任务、依赖或资源限制时记录原因；调度依据与任务清单写 `cases/exploration.md`。启用并行时每个任务有独占回执 `cases/exploration/<taskId>/<attempt>.json`。
- 索引窗口：按来源复杂度选择足以理解业务的可解析范围，不限制窗口数和行跨度；缺证据保留未知或不适用，不补凑窗口。
- 影响结论：`cases/impact-analysis.json` 的每个对象乘六个维度都要有 check 或带理由的 `not_applicable`/`out_of_scope`；`cases/exploration/evidence-check.json` 的 `failed` 必须为 0。缺格或伪造证据 BLOCKED，不能靠用例条数或覆盖率抵消。
- 用例生成：按 [并行生成流程](../../prd-to-cases/references/parallel-generation.md) 写 `cases/generation/plan.json`、`state.json`，每个任务完成后写 `<taskId>/<attempt>/result.json`，最终 `cases/cases.json` 只能由合并结果产生。
- 主会话直接写出 `cases.json` 而没有任何任务回执时，视为未调度，产物无效，不能进入阶段 4。
- 宿主无子 Agent 能力、冻结角色不可调用或预算不足时 BLOCKED，主会话不能冒充子 Agent，也不能用"单 Agent 也做完了"代替调度证据。
- 单 Agent 分支仅限一个就绪任务、真实依赖、单槽位或预算限制，必须写入具体原因与所检查的证据；简单需求中存在独立就绪任务时仍并行。

## 门禁三：页面地图（阶段 5 UI 执行前必须 PASSED）

- UI 用例执行前必须取得 exploration.py check 不带 caseIds 的全量 PASSED 回执（scope=all）；分批生成的局部回执不能替代。存在本 run 的 `evidence/page-map.json`（结构见 [页面探索与失败诊断](page-diagnostics.md)），覆盖每条 UI 用例实际进入的页面状态。
- 按[探索异常诊断](page-diagnostics.md#探索异常与归因)记录阻断的 caseId/矩阵和原因。可安全取得全部所需地图的 spec 继续按原 check 放行；阻断项保留在全量门禁分母内。
- 探索先于脚本：新页面状态先由探针采集定位器与可观察状态，再写 spec。禁止把未验证的定位器直接写进断言。
- 判定为已知页面的条目直接命中地图，不重复探索；同一页面状态最多一次首次探索加一次失效定点重探索，超出预算记录原因并停止。
- 断言模态框/浮层关闭后不要用"DOM 数量为 0"（AntD、vxe 等组件关闭后节点常驻），用可见性断言；表格可能是 `vxe`，操作列可能在固定列镜像表里，定位前先看地图的定位器来源。
- `execution.webAssistant=ego` 时按 [Playwright 执行](../../web-e2e-test/SKILL.md#ego-辅助按需) 判定适用性，并把判定与理由写入 `manifest.execution.webAssistant`：`applicable`/`not_applicable` + `reason`。受保护页面固定由隔离 Playwright 执行，ego 不参与断言。

## 门禁三·六：脚本滞后评审（阶段 4.2 必须 PASSED）

- 脚本只能在人工评审批准后生成。`phase_gate.py --phase scripts` 校验：所有用例 `reviewStatus=approved`、`cases/scripts/plan.json` 存在、每任务 `result.json` 齐全、`approvedCasesHash` 与当前 cases 一致、`manifest.scripts.generatedAfter` 不早于 `manifest.timing.review.approvedAt`。
- 按 [模块维护契约](script-modules.md) 切分为文件级任务，数量按规模与复杂度确定。共享模块不占用 caseIds；发布门禁检查模块角色、依赖无环、先发布依赖及消费者依赖哈希。worker 只实现分配职责，不改用例期望值。
- runner discovery 的标题集合必须与已批准用例逐字一致：多一条、少一条都 BLOCKED。automationRef 在独立 execution-cases.json 绑定真实入口，保留审批材料。
- 用例在脚本生成后被修改，`approvedCasesHash` 失配即失效：重出脚本计划、重新 discovery，不许沿用旧脚本。

## 门禁四：重试纪律（阶段 5 每次失败后）

- runner 重试次数冻结为 0：`retries=0`。首次失败即停，先出诊断包，不盲目重跑。
- 诊断包写入 `evidence/diagnosis/<caseId>-<attempt>.md`，含原始错误、失败步骤、定位器或接口、前置数据、截图/trace/日志引用。
- 修复后只重跑该用例及其直接受影响用例，命令带 `-g` 或文件名+行号定位；禁止重跑整个规格文件、禁止"多跑一遍看看"。
- 每个 caseId 最多一次有证据的脚本修复与修复后重跑；仍失败停止自动修改，记录新旧错误。
- 失败项写入 `results.json` 时必须有 `diagnosisRef`；无诊断的重试不计入 attempt，也不计分子。
- 预算写在 `manifest.budgets`：探索、诊断、修复各自上限与已用次数。

## 门禁五：计时与报告（阶段 8）

- `manifest.timing` 按阶段记录墙钟与等待时间。设计交付必须完整记录 `input`、`exploration`、`generation`、`evidence`、`presentation`；其他阶段用 `targetProbe`、`planGate`、`caseReview`、`execution`、`diagnosis`、`publish`。没跑过的阶段不要补时间，不从会话记录反推。无固定分钟目标或超时降级，计时不能替代原门禁。
- 计时只有两种合法写法，都会写入 `source` 标记；缺 `source` 的槽位在手写后补或事后回填，`timing.py gaps` 直接判 BLOCKED，`phase_gate --phase design` 不放行：
  - 宿主跑命令：`python3 <本目录>/../scripts/timing.py <runDir> run --stage <阶段> --exec <实际命令及参数>`。它在子进程前 `stamp start`、finally `stamp end`，并写 `wallMs`（单调时钟）到 `manifest.timing[阶段]` 与 `timing.metrics.jsonl`。
  - 异步 Agent：`scheduler.py prepare` 后每次 `claim`/`finish`。每个队列轮次记为 `segments` 中的一段（键 `queue:<plan>`），追加不覆盖；全部段结束后 `endedAt` 取最晚结束，`wallMs` 为各段区间并集（段间空闲不计）。`source=timing.py`、`probe=scheduler.py` 和队列 plan/state 引用供门禁核对真实领取区间。仍在进行时写 `progress.done/total`，不写 `endedAt`。每次回收另写任务实测耗时、attempt 和结果，重试保留首次开始时间。
- 需要纯区间时用 `stamp --event start|end`（同样带 `source`）；`stamp` 不做跨进程耗时，`wallMs` 只在同一进程内的 `run` 或调度器回收时才有。
- 看分阶段耗时与最慢环节：`python3 <本目录>/../scripts/timing.py <runDir> summary` 或 `--json`。`observedMs` 优先取真实任务累计，包含失败和重试且不重复累计外层命令。JSON 同时给出任务数、attempts、retries、failures。并行任务累计可能大于墙钟；排队时间取调度 usage，不能只用二者相减推断。
- 所有写入方只追加 `segments`，不覆盖已有 stamp 或队列轮次；计时自身出错只在 stderr 告警，不阻断被包装的业务命令。时间戳统一为 UTC。
- `designTotal`（设计总耗时）由 `next_step.py` 首次调用自动开始、`phase_gate --phase design --complete` 通过时自动结束。`summary` 据此给出「未覆盖时间」（总耗时减各阶段区间并集，即主 Agent 编排与人工等待）、阶段占比排名和 worker/空闲/排队秒数。
- `exploration` 由宿主在真实开始/结束时 `stamp`；`input`、`generation`、`presentation` 由脚本与 scheduler 自动打点；`publish`、`cleanup` 由 `lifecycle.py` 写入同一份 `timing.metrics.jsonl`。
- `phase_gate --phase report` 只检查实际运行的阶段：至少有一个实测阶段，且已写入的槽位均需经计时探针（`timing.py gaps` 同口径）；未运行的阶段不阻断，`summary` 中标 `unknown`。
- 未实测的阶段保持 `unknown`，报告如实标 `unknown`，不估算。
- 报告必须给出计划/执行/通过分子分母、失败处置、门禁状态、阶段耗时与最慢环节；无法采集标 `unknown`，不估算。阶段耗时取自 `timing.py summary`，不要另算。
- 出现"某阶段耗时显著高于同类阶段"时，报告写明原因归类：调度未并行、每用例重复冷启动、失败重试、真实业务等待、真实诊断。

## 反模式速查

| 现象 | 说明 | 处理 |
|---|---|---|
| 自己起前后端跑测试 | 目标不是冻结配置里的环境 | 停服务，改回 `baseUrl` |
| 主会话直接产出 cases.json | 未调度子 Agent | 无效，重做调度 |
| 失败后整文件重跑 | 重试替代诊断 | 出诊断包，定向重跑 |
| 定位器未验证就写断言 | 跳过页面地图 | 先探针再脚本 |
| 断言浮层 `toHaveCount(0)` | 组件关闭后节点常驻 | 改可见性断言 |
| 每用例新开浏览器与登录 | 冷启动重复计费 | 复用角色级 context |
| 报告只说"已通过" | 无分母、无耗时、无门禁 | 按门禁五补齐 |

## 发布、清理与输入完整性硬门禁

- `dispatch` 运行 generation.evaluate 校验当前 attempt、哈希、draft、引用及依赖；仅存在 result.json 不算通过。`--phase cases` 与 `--phase presentation` 额外复核六维结论成立（理由充分、空格率不超过三分之一、空格已登记到 `impact-gaps.json`）且证据真实性回执 PASSED；`--phase presentation` 还要求每个空格在待确认事项里有 `impact-gaps.json:<gapId>` 引用。
- 决策表 `pendingReview` 必须登记在 `cases/notes.json`，并在展示映射中落到「待确认事项」工作表。当前基线还有这类待确认项时，设计完成和执行放行门禁保持 BLOCKED。评审材料按[待确认事项契约](../../prd-to-cases/references/pending-items.md)交付。
- 脚本生成前用 `--phase review` 检查冻结配置与人工审批。脚本产出后用 `--phase publish` 校验本地契约，由 lifecycle.py 在锁内再次执行相同门禁并原子发布；执行前 `--phase scripts` 检查已发布哈希与真实 discovery。
- 具体路径、状态、清理所有权、复用及统计要求统一见 [产物生命周期](lifecycle.md)。已批准的 cases.json 保持不可变。
- Jev 文本输入先经过 jev.py 的 subjects/evidenceHash 与所选题目的证据字段检查；直接 MCP 调用也先运行相同 build_request 检查，发送其输出的完整 state。不得以工具输出预览或截断 JSON 组装 state；不完整输入 fail fast，返回 retryable=false。
