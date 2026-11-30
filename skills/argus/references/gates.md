# 阶段门禁与反绕过

主流程按 `next_step.py` 给出的下一步推进；独立调用见[入口与终点](workflows.md#选择入口与终点)。

命令：`python3 <本目录>/../scripts/phase_gate.py <runDir> --phase <design|target|review|publish|scripts|cases|execution|delivery|report>`
退出 0 = PASSED，退出 2 = BLOCKED 并输出缺口清单，按缺口逐条补齐过程证据后重跑。字段、文件、哈希和时间先后以脚本输出为准；本文只写脚本判断不了、需要 Agent 把握的部分。

## 目标冻结（第 4 阶段首次访问目标前）

- 目标只来自本项目私有文件：含 web 时取 `projectDir/web-private.json` 的 `baseUrl` 与 `accounts`，纯移动端取 `mobile-private.json`。项目文档、Playwright 配置、`.env`、docker-compose 和源码默认端口只用来了解业务。
- 测试直接面对这个目标，本地后端、dev server、容器、反向代理和 mock 都在范围之外。目标不可达时按 error 等待恢复。
- `probeEvidence` 来自对运行中目标的实际探测（HTTP 状态、构建版本、健康接口或真机应用版本）。
- 账号缺失，或用例需要多角色而只有一项时 BLOCKED，只报告文件绝对路径与缺失字段名。

## 用例与脚本（第 2、4 阶段）

- lint 只查结构，业务质量由 prd-to-cases 的独立评审子 Agent 和人工评审负责。改了 cases.json 就重新 render 并重跑 design 门禁。
- 地图的探索、复用与预算见 [页面探索](../skills/page-exploration/SKILL.md)，脚本计划与发布见 [脚本生成](../skills/script-generation/SKILL.md)。用例在脚本生成后被修改时，重出脚本计划并重新 discovery。

## 重试纪律（第 5 阶段每次失败后）

- runner 重试冻结为 0，指 runner 不原样自动重跑。首次失败即停，先出诊断包，诊断为脚本问题就按下文修复并重跑。
- 诊断写出唯一归因和根因证据。只读首屏或未滚完列表、定位器匹配多个控件、等待条件提前结束、截图时页面仍在加载这类观察不足，均属脚本问题：按修复预算修正脚本、重新 publish 并定向重跑，用重跑结果判定产品还是测试。
- runner 原始输出按平台保存：web 为 `evidence/playwright-results.json`，mobile 为 `evidence/appium-results.json`。
- 诊断包写入 `evidence/diagnosis/<caseId>-<attempt>.md`，含原始错误、失败步骤、定位器或接口、前置数据、截图/trace/日志引用，由 results.json 的 diagnosisRef 引用。
- 修复后只重跑该用例及其直接受影响用例，命令用 `-g` 或文件名加行号定位。
- 每个 caseId 最多一次有证据的脚本修复与修复后重跑；仍失败就停止自动修改，记录新旧错误。
- 无诊断的重试不计入 attempt，也不计分子。

## 反模式速查

| 现象 | 说明 | 处理 |
|---|---|---|
| 手改评审表 | 与 cases.json 脱节 | 改 cases.json 后重新 render |
| 失败后整文件重跑 | 重试替代诊断 | 出诊断包，定向重跑 |
| 定位器未验证就写断言 | 跳过页面地图 | 先探针再脚本 |
| 排除类断言只查页面字样、`assert a or b` 恒真 | 违规时照样通过 | 按 [数据条件断言](../skills/script-generation/SKILL.md#数据条件断言) 比对记录 ID 并跑反例 |
| 断言浮层 `toHaveCount(0)` | AntD、vxe 等组件关闭后节点常驻 | 改可见性断言 |
| 直接定位 vxe 操作列 | 操作列可能在固定列镜像表里 | 先看地图的定位器来源 |
| 每用例新开浏览器与登录 | 冷启动重复计费 | 复用角色级 context |
