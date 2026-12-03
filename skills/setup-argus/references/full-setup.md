# 完整 setup 与诊断

用户明确要求 setup、重配、切换默认模型、reset 或 doctor 时进入本文；新 run 的日常准备走 [setup-argus 三步](../SKILL.md#2-调用-ensure-run)。范围来自用户请求，未限定时执行全部步骤。保存配置读 [配置规范](config.md)，收集选择读 [阻塞问答](interaction.md)，模型阶段读 [角色映射与推理强度](models.md)。

## 1. 识别宿主与配置来源

- 从当前会话元信息识别宿主，模型名只用于展示。配置默认模型和会话实际模型分开记录，读不到的会话模型记为 unknown。
- 运行 `python3 <setup-argus>/scripts/host_config.py doctor --host <宿主>` 做只读发现，参数全集见 `--help`。`--runtime-dir` 或原生环境变量确定 Agent 根目录，`--state-dir`/`ARGUS_HOME` 只控制产物根。
- 脚本只探测已知用户级候选，结果标 candidate。宿主核对 managed/user/project/profile/env/启动覆盖后，按低到高顺序多次传 `--config`，Codex 可加 `--profile`；agy 的 JSON 候选用已安装版本验证。各宿主位置见 [宿主适配](hosts.md)。
- 返回 BLOCKED 时依据 stage、reason 和本地脱敏证据排查。

完成条件：宿主、Agent 根目录和配置来源都已确定，或明确标为 unknown。

## 2. 收集选择

- 首次配置先运行 `host_config.py preflight --stage execute --platform <范围>`（范围未知时先结构化询问 Web、移动端、两者或仅 API），按 [本机配置页优先](interaction.md#本机配置页优先默认) 一页补齐私有文件；`ensure-run --stage execute --platform <范围> --config-only` 报告生效设置，不建 run，返回 CONFIGURED。
- 修改已保存的设置时只问要改的项，确认后按 [结构与保存](config.md#结构与保存) 用 `host_config.py save` 保存。
- 保存模型选择时，`save` 带上 `--model-catalog`（宿主发现值）校验模型、每模型强度、执行模式和图片能力，`--session-effort` 传本轮真实强度，`--format markdown` 生成映射摘要。
- reset 或切换模型只更新当前 Agent 配置中所选的覆盖，已有快照保持原样，需要重验时用新 run。

完成条件：用户选择的每一项都已保存；用户取消时旧配置保持原样。

## 3. 验证所选能力

只验证用户选择且当前范围需要的能力，未选项标 SKIPPED。

- Web：按 [Playwright 安装引导](../../web-e2e-test/references/playwright.md) 检查 Node.js/npm、隔离 harness 内的 Playwright 和浏览器。目标与账号文件按 [存储规则](storage.md) 由用户填写。
- 移动端：按 [移动端私有配置](../../mobile-e2e-test/references/private-config.md) 识别设备与应用、补齐私有配置，再按 [Appium 安装引导](../../mobile-e2e-test/references/appium.md) 检查依赖。
- MySQL：报告当前项目配置状态；用户要求配置时按 [MySQL 项目配置](../../argus/references/mysql.md#mysql-项目配置) 创建模板，连接验证按其中条件执行。
- TLC：按 [形式化验证](../../argus/skills/formal-verification/SKILL.md) 的 `tlc_runner.py doctor` 只读探测 Java 11+ 与 `tla2tools.jar`，安装留到实际启用形式化验证时。
- Bug 记录：本地 CSV/Excel 在本轮临时目录验证创建、写入与读回。
- 证据是版本、help、样例输出与退出码。实际验证通过才标 READY，found-not-verified 保持未验证。缺少组件时先取得安装授权，再安装并验证。互不依赖的只读检查可以并发执行。

完成条件：每个选中能力都有真实证据，或明确标 BLOCKED/UNSUPPORTED；模型切换以实际调用验证为准。

## 4. 展示结果

按 4 段紧凑清单输出，适配窄栏且一屏可读，仅在必要时用最多 3 列窄表，每项信息只写一次；措辞遵循 [面向用户的表述](interaction.md#面向用户的表述)：

1. **结论与上下文**：标题写结论并附计数——有缺项用「⚠️ Argus 配置待补齐」，未验证用「⚠️ Argus 配置已保存，能力待验证」，全部通过用「✅ Argus 配置与验证完成」，doctor 用「Argus 诊断结果」；下接一行汇总项目、当前工具、测试范围与任务状态（如「仅环境检查，未新建测试任务」）。
2. **需要你处理（置顶）**：编号列待处理项，写清原因、影响、缺失字段名与可直接照做的下一步；Web 公开页面注明 `accounts` 可为 `{}`，MySQL 缺项注明只影响需查库用例；无待办时省略。
3. **就绪项与生效配置**：覆盖第 3 步各项能力，用状态图标逐项一行列就绪项（如「网页测试环境」「安卓／苹果真机」，区分已填写／历史验证／已验证，空模板记未配置），未选项合并一行「⏭️ 未启用：…」；未执行测试时，已有 `bugs.csv`、`runs.csv` 标「历史内部累计表」，未生成标「待测试后生成」。紧接用例格式、人工评审与 `host_config.py doctor/save --format markdown` 原样输出；工具版本与完整角色表按需展开。
4. **关键文件**：列真实 `configPath` 与 `projectDir`，同目录私有文件附在 `projectDir` 后括号内，缺失注明「待创建」。

## doctor

运行 `host_config.py doctor` 做只读诊断，展示默认与角色覆盖、请求与解析值、执行缺口，以及各依赖的现有安装状态，结论标题用「Argus 诊断结果」。doctor 全程只读：配置、私有模板、安装状态和数据库都保持原样，也不发起下载；需要修改的项列为待办，由用户决定是否进入完整 setup。

## 产物边界

- setup 的产物限于已确认的配置、所需私有配置模板、必要诊断证据，以及经授权安装且后续执行需要的依赖。用例、执行结果、Bug 表、测试汇总和测试报告由 Argus 对应阶段生成。
- 本地能力探测的 CSV、Excel、输入、脚本等一次性文件放在本轮独立临时目录，验证后清理，失败或中断同样清理。项目目录、累计表目录、交付目录和已有表格保持原样。
- 结束时核对本轮新增文件，保留上面列出的产物，清理可确认属于本轮的探测材料；已有文件、共享依赖、历史证据和其他 run 的文件保持原样。清理失败时报告残留位置和原因。
