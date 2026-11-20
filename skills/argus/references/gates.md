# 阶段门禁与反绕过

独立阶段与组合任务按 [工作流组合](workflows.md) 选择必需门禁。设计阶段只跑 design 门禁；人工评审通过即接受执行，脚本发布后再跑 review、scripts、真实 discovery 和适用的全量地图 check。设计完成后仍等待人工审批。

命令：`python3 <本目录>/../scripts/phase_gate.py <runDir> --phase <design|target|review|publish|scripts|cases|execution|report>`
退出 0 = PASSED，退出 2 = BLOCKED 并输出缺口清单。BLOCKED 时停在该阶段，按缺口逐条补齐过程证据后重跑。字段、文件和哈希的核对以脚本为准；本文只写脚本无法判断、需要 Agent 自行把握的部分。

## 门禁一：目标冻结（评审门禁放行后，首次 Web 探索或业务执行前）

- 目标只来自本项目 `projectDir/web-private.json` 的 `baseUrl` 与 `accounts`。项目文档、项目 Playwright 配置、`.env`、docker-compose、运维手册和源码默认端口只用来了解业务。
- `probeEvidence` 来自对运行中目标的实际探测（HTTP 状态、构建版本或健康接口）。
- 测试直接面对已配置的目标。本地环境与目标的版本和数据不一致，会让目标从配置中消失，所以本地后端、dev server、容器、反向代理和 mock 都在范围之外。目标不可达时按 error/BLOCKED 等待人员恢复。
- 账号缺失，或用例需要多角色而只有一项时 BLOCKED，只报告文件绝对路径与缺失字段名。

## 门禁二：用例设计（阶段 2，交付评审前）

`--phase design` 只核对用例文档本身，`--complete` 通过后写入门禁签名。之后改了 cases.json，重新 render 并重跑门禁。

lint 只查结构。业务质量由 prd-to-cases 第 5 节的独立评审子 Agent 和人工评审负责。

`--phase cases` 在脚本发布后运行，核对 automationRef、页面地图和 runner discovery。

## 门禁三：页面地图（阶段 5 UI 执行前）

- UI 用例执行前取得 exploration.py check 不带 caseIds 的全量 PASSED 回执（scope=all），分批的局部回执只算过程产物。本 run 的 `evidence/page-map.json`（结构见 [页面探索与失败诊断](page-diagnostics.md)）覆盖每条 UI 用例实际进入的页面状态。
- 按 [探索异常诊断](page-diagnostics.md#探索异常与归因) 记录阻断的 caseId/矩阵和原因。可安全取得全部所需地图的 spec 继续按原 check 放行，阻断项保留在全量门禁分母内。
- 探索先于脚本。新页面状态先由探针采集定位器与可观察状态，断言只用验证过的定位器。
- 已知页面直接命中地图。同一页面状态最多一次首次探索加一次失效定点重探索，超出预算记录原因并停止。
- 模态框/浮层关闭用可见性断言，因为 AntD、vxe 等组件关闭后节点常驻。表格可能是 `vxe`，操作列可能在固定列镜像表里，定位前先看地图的定位器来源。
- `execution.webAssistant=ego` 时按 [Playwright 执行](../../web-e2e-test/SKILL.md#ego-辅助按需) 判定适用性，把 `applicable`/`not_applicable` 与 `reason` 写入 `manifest.execution.webAssistant`。受保护页面固定由隔离 Playwright 执行，ego 不参与断言。

## 门禁三·六：脚本滞后评审（阶段 4）

- 脚本在人工评审批准后生成，`--phase scripts` 核对批准、计划、回执、哈希、生成时间和 discovery 标题集合。
- 按 [模块维护契约](script-modules.md) 切分为文件级任务，数量按规模与复杂度确定。共享模块不占用 caseIds。worker 只实现分配职责，用例期望值保持原样。
- 用例在脚本生成后被修改时，重出脚本计划并重新 discovery。

## 门禁四：重试纪律（阶段 5 每次失败后）

- runner 重试冻结为 0。首次失败即停，先出诊断包再决定修复。
- 诊断包写入 `evidence/diagnosis/<caseId>-<attempt>.md`，含原始错误、失败步骤、定位器或接口、前置数据、截图/trace/日志引用。
- 修复后只重跑该用例及其直接受影响用例，命令用 `-g` 或文件名加行号定位。
- 每个 caseId 最多一次有证据的脚本修复与修复后重跑；仍失败就停止自动修改，记录新旧错误。
- 无诊断的重试不计入 attempt，也不计分子。
- 预算写在 `manifest.budgets`，探索、诊断、修复各有上限与已用次数。

## 门禁五：计时与报告（阶段 8）

- 计时只有两种写法，都会写入 `source`，脚本据此核对：
  - 宿主跑命令：`python3 <本目录>/../scripts/timing.py <runDir> run --stage <阶段> --exec <实际命令及参数>`。
  - 异步 Agent：`scheduler.py prepare` 后每次 `claim`/`finish`，每个队列轮次追加为一段。
- 需要纯区间时用 `stamp --event start|end`。`generation` 由宿主在读 PRD 前和 lint 通过后 `stamp`；`designTotal`、`publish`、`cleanup` 由脚本自动写入。
- 没跑过的阶段保持 `unknown`，时间只来自探针，不从会话记录反推或估算。
- 阶段耗时与最慢环节取自 `python3 <本目录>/../scripts/timing.py <runDir> summary`（或 `--json`）。并行累计可能大于墙钟，排队时间取调度 usage。
- 报告给出计划/执行/通过的分子分母、失败处置、门禁状态、阶段耗时与最慢环节，无法采集的标 `unknown`。
- 某阶段耗时显著高于同类阶段时，报告写明原因归类：调度未并行、每用例重复冷启动、失败重试、真实业务等待、真实诊断。

## 反模式速查

| 现象 | 说明 | 处理 |
|---|---|---|
| 自己起前后端跑测试 | 目标不是冻结配置里的环境 | 停服务，改回 `baseUrl` |
| 手改评审表或 cases.md | 与 cases.json 脱节 | 改 cases.json 后重新 render |
| 失败后整文件重跑 | 重试替代诊断 | 出诊断包，定向重跑 |
| 定位器未验证就写断言 | 跳过页面地图 | 先探针再脚本 |
| 断言浮层 `toHaveCount(0)` | 组件关闭后节点常驻 | 改可见性断言 |
| 每用例新开浏览器与登录 | 冷启动重复计费 | 复用角色级 context |
| 报告只说"已通过" | 无分母、无耗时、无门禁 | 按门禁五补齐 |

## 发布、清理与输入完整性

- 脚本生成前用 `--phase review` 检查冻结配置与人工审批。脚本产出后用 `--phase publish` 校验本地契约，lifecycle.py 在锁内再次执行相同门禁并原子发布；执行前 `--phase scripts` 检查已发布哈希与真实 discovery。
- 路径、状态、清理所有权、复用及统计要求见 [产物生命周期](lifecycle.md)。已批准的 cases.json 保持不可变。
