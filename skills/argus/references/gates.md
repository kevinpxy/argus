# 阶段门禁与反绕过

独立阶段与组合任务按 [工作流组合](workflows.md) 选择必需门禁。主流程顺序是 design → review → target → scripts/cases → execution → report，`next_step.py` 按此给出下一步。设计完成后仍等待人工审批。

命令：`python3 <本目录>/../scripts/phase_gate.py <runDir> --phase <design|target|review|publish|scripts|cases|execution|report>`
退出 0 = PASSED，退出 2 = BLOCKED 并输出缺口清单。BLOCKED 时停在该阶段，按缺口逐条补齐过程证据后重跑。字段、文件和哈希的核对以脚本为准；本文只写脚本无法判断、需要 Agent 自行把握的部分。

## 目标冻结（第 4 阶段首次访问目标前）

- 门禁按 `manifest.platforms` 判断：含 web 时目标只来自本项目 `projectDir/web-private.json` 的 `baseUrl` 与 `accounts`；纯移动端来自 `mobile-private.json`。项目文档、项目 Playwright 配置、`.env`、docker-compose、运维手册和源码默认端口只用来了解业务。
- 测试直接面对这个目标，本地后端、dev server、容器、反向代理和 mock 都在范围之外。目标不可达时按 error 等待恢复。
- `probeEvidence` 来自对运行中目标的实际探测（HTTP 状态、构建版本、健康接口或真机应用版本）。
- 账号缺失，或用例需要多角色而只有一项时 BLOCKED，只报告文件绝对路径与缺失字段名。

## 用例设计（第 2 阶段）

`--phase design` 只核对用例文档本身，`--complete` 通过后写入门禁签名。之后改了 cases.json，重新 render 并重跑门禁。

lint 只查结构。业务质量由 prd-to-cases 第 5 节的独立评审子 Agent 和人工评审负责。

`--phase cases` 在脚本发布后运行，核对 automationRef 和 runner discovery；含 UI 用例时用 `evidence/exploration-plan.json`、`evidence/page-map.json` 与已批准用例重算全量地图 check。

## 页面地图（第 4 阶段，UI 执行前）

- 全量地图 check 由 cases 门禁重算，分批的局部回执只算过程产物。本 run 的 `evidence/page-map.json`（结构见 [页面探索与失败诊断](page-diagnostics.md)）覆盖每条 UI 用例实际进入的页面状态。
- 按 [探索异常诊断](page-diagnostics.md#探索异常与归因) 记录阻断的 caseId/矩阵和原因。可安全取得全部所需地图的 spec 继续按原 check 放行，阻断项保留在全量门禁分母内。
- 探索先于脚本。新页面状态先由探针采集定位器与可观察状态，断言只用验证过的定位器。
- 已知页面直接命中地图。同一页面状态最多一次首次探索加一次失效定点重探索，超出预算记录原因并停止。
- 模态框/浮层关闭用可见性断言，因为 AntD、vxe 等组件关闭后节点常驻。表格可能是 `vxe`，操作列可能在固定列镜像表里，定位前先看地图的定位器来源。
- `execution.webAssistant=ego` 时按 [Playwright 执行](../../web-e2e-test/SKILL.md#ego-辅助按需) 判定适用性，把 `applicable`/`not_applicable` 与 `reason` 写入 `manifest.execution.webAssistant`。受保护页面固定由隔离 Playwright 执行，ego 不参与断言。

## 脚本（第 4 阶段）

- 脚本在人工评审批准后生成，`--phase scripts` 核对批准、计划、回执、哈希、生成时间和 discovery 标题集合。
- 按 [模块维护契约](script-modules.md) 切分为文件级任务，数量按规模与复杂度确定。共享模块不占用 caseIds。worker 只实现分配职责，用例期望值保持原样。
- 用例在脚本生成后被修改时，重出脚本计划并重新 discovery。

## 重试纪律（第 5 阶段每次失败后）

- runner 重试冻结为 0。首次失败即停，先出诊断包再决定修复。
- runner 原始输出按平台保存：web 为 `evidence/playwright-results.json`，mobile 为 `evidence/appium-results.json`，execution 门禁逐平台核对。
- 诊断包写入 `evidence/diagnosis/<caseId>-<attempt>.md`，含原始错误、失败步骤、定位器或接口、前置数据、截图/trace/日志引用。
- 修复后只重跑该用例及其直接受影响用例，命令用 `-g` 或文件名加行号定位。
- 每个 caseId 最多一次有证据的脚本修复与修复后重跑；仍失败就停止自动修改，记录新旧错误。
- 无诊断的重试不计入 attempt，也不计分子。
- 预算写在 `manifest.budgets`，探索、诊断、修复各有上限与已用次数。

## 报告（第 8 阶段）

- 报告给出计划/执行/通过的分子分母、失败处置和门禁状态。
- 阶段耗时与最慢环节取自 `python3 <本目录>/../scripts/timing.py <runDir> summary`，没测到的写 `unknown`，不估算。计时只进报告，不阻断门禁。宿主自己跑的命令用 `timing.py <runDir> run --stage <阶段> --exec <命令>` 计时。

## 反模式速查

| 现象 | 说明 | 处理 |
|---|---|---|
| 手改评审表或 cases.md | 与 cases.json 脱节 | 改 cases.json 后重新 render |
| 失败后整文件重跑 | 重试替代诊断 | 出诊断包，定向重跑 |
| 定位器未验证就写断言 | 跳过页面地图 | 先探针再脚本 |
| 断言浮层 `toHaveCount(0)` | 组件关闭后节点常驻 | 改可见性断言 |
| 每用例新开浏览器与登录 | 冷启动重复计费 | 复用角色级 context |

## 发布、清理与输入完整性

- 脚本生成前用 `--phase review` 检查冻结配置与人工审批。脚本产出后用 `--phase publish` 校验本地契约，lifecycle.py 在锁内再次执行相同门禁并原子发布；执行前 `--phase scripts` 检查已发布哈希与真实 discovery。
- 路径、状态、清理所有权、复用及统计要求见 [产物生命周期](lifecycle.md)。已批准的 cases.json 保持不可变。
