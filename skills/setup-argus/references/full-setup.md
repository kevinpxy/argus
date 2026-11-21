# 完整 setup 与诊断

用户明确要求 setup、重配、切换默认模型、reset 或 doctor 时进入本文；新 run 的日常准备走 [setup-argus 四步](../SKILL.md#2-调用-ensure-run)。范围来自用户请求，未限定时执行全部步骤。保存配置读 [配置规范](config.md)，收集选择读 [阻塞问答](interaction.md)，模型阶段读 [角色映射与推理强度](models.md)。

## 1. 识别宿主与配置来源

- 从当前会话元信息识别宿主，模型名只用于展示。配置默认模型和会话实际模型分开记录，读不到的会话模型记为 unknown。
- 运行 `python3 <setup-argus>/scripts/host_config.py doctor --host <宿主>` 做只读发现，参数全集见 `--help`。`--runtime-dir` 或原生环境变量确定 Agent 根目录，`--state-dir`/`ARGUS_HOME` 只控制产物根。
- 脚本只探测已知用户级候选，结果标 candidate。宿主核对 managed/user/project/profile/env/启动覆盖后，按低到高顺序多次传 `--config`，Codex 可加 `--profile`；agy 的 JSON 候选用已安装版本验证。各宿主位置见下方 [宿主适配](hosts.md)。
- 返回 BLOCKED 时依据 stage、reason 和本地脱敏证据排查。

完成条件：宿主、Agent 根目录和配置来源都已确定，或明确标为 unknown。

## 2. 收集选择

- 首次配置运行 `ensure-run --stage execute --platform <范围>`，范围未知时先结构化询问 Web、移动端、两者或仅 API。它只返回尚未保存的设置（模型映射、人工用例评审、执行并行、ego 辅助、Bug 记录通道），按 [阻塞问答](interaction.md) 逐轮收集。
- 修改已保存的设置时，按 [问答顺序](interaction.md#问答顺序) 只问要改的项，确认后用 `host_config.py save` 保存。`--overrides` 写 roles/defaultEffort/execution，`--project-overrides` 写项目设置；两者接受私有 JSON 文件路径或不含敏感信息的内联 JSON，按实际 schema 书写，例如本地记录为 `delivery.mode=local` 与 `bugPublisher.localFormat=csv`。
- 保存模型选择时，`save` 带上 `--model-catalog`（宿主发现值）校验模型、每模型强度、执行模式和图片能力，`--session-effort` 传本轮真实强度，`--format markdown` 生成完整映射表。
- reset 或切换模型只更新当前 Agent 配置中所选的覆盖，已有快照保持原样，需要重验时用新 run。API Key 只保存环境变量名或安全引用。

完成条件：用户选择的每一项都已保存；用户取消时旧配置保持原样。

## 3. 验证所选能力

只验证用户选择且当前范围需要的能力，未选项标 SKIPPED。

- Web：按 [Playwright 安装引导](../../web-e2e-test/references/playwright.md) 检查 Node.js/npm、隔离 harness 内的 Playwright 和浏览器；选了 ego 时按 [ego 辅助引导](../../web-e2e-test/references/ego.md) 检查。目标与账号文件按 [存储规则](storage.md) 由用户填写。
- 移动端：按 [移动端私有配置](../../mobile-e2e-test/references/private-config.md) 识别设备与应用、补齐私有配置，再按 [Appium 安装引导](../../mobile-e2e-test/references/appium.md) 检查依赖。
- MySQL：报告当前项目配置状态；用户要求配置时按 [MySQL 项目配置](../../argus/references/mysql.md#mysql-项目配置) 创建模板，连接验证按其中条件执行。
- TLC：按 [形式化验证](../../argus/skills/formal-verification/SKILL.md) 的 `tlc_runner.py doctor` 只读探测 Java 11+ 与 `tla2tools.jar`，安装留到实际启用形式化验证时。
- Bug 记录通道：本地 CSV/Excel 在本轮临时目录验证创建、写入与读回；在线通道只读核对身份、目标和权限，写权限无法证明时标未验证。k6/sysbench/ZAP 按需探测。
- 证据是版本、help、样例输出与退出码。实际验证通过才标 READY，found-not-verified 保持未验证。缺少组件时先取得安装授权，再安装并验证。互不依赖的只读检查可以并发执行。

完成条件：每个选中能力都有真实证据，或明确标 BLOCKED/UNSUPPORTED；模型切换以实际调用验证为准。

## 4. 展示结果

- 先用独立加粗行给出结论：有缺项为「⚠️ Argus 配置待补齐」，配置完整但未验证为「⚠️ Argus 配置已保存，能力待验证」，所选能力全部验证通过为「✅ Argus 配置与验证完成」。doctor 用「Argus 诊断结果」。
- 配置状态表的列为「配置项｜是否已配置｜验证状态｜下一步」，每项一行，覆盖当前范围的 Web/移动端、MySQL、形式化工具（Java + TLC）、所选工具与 Bug 记录通道，以及人工用例评审的生效值。缺项和失败项排在前面，未选项标「未选择／不适用」。配置存在、字段完整与实际验证成功分开表达，空模板记为未配置。
- 尚未执行测试时，已有的累计 `bugs.csv`、`runs.csv` 标「历史内部累计表」，未生成的表格标「待测试后生成」。
- 路径另列「文件／用途｜绝对路径」表，含实际 configPath、相关私有文件和 projectDir，使用本轮返回的真实路径，缺失文件注明「待创建」，每个路径独占一行。
- 模型表直接使用 `host_config.py doctor --format markdown`（保存后为 `save --format markdown`）的输出，不另行改写。最后用编号列表给出待办，只列文件名、缺失字段名和必要操作；Web 公开页面注明 `accounts` 可为 `{}`，MySQL 缺项注明只影响需要查库的用例。
- 表格直接渲染为 Markdown。

## doctor

运行 `host_config.py doctor` 做只读诊断，展示默认与角色覆盖、请求与解析值、执行缺口，以及各依赖的现有安装状态，结论标题用「Argus 诊断结果」。doctor 全程只读：配置、私有模板、安装状态和数据库都保持原样，也不发起下载；需要修改的项列为待办，由用户决定是否进入完整 setup。

## 产物边界

- setup 的产物限于已确认的配置、所需私有配置模板、必要诊断证据，以及经授权安装且后续执行需要的依赖。用例、执行结果、Bug 表、测试汇总和测试报告由 Argus 对应阶段生成；选择记录格式或目标只保存选项。
- 本地能力探测的 CSV、Excel、输入、脚本等一次性文件放在本轮独立临时目录，验证后清理，失败或中断同样清理。项目目录、累计表目录、交付目录和已有表格保持原样。
- 在线通道在 setup 中只读核对身份、目标、结构及可查询的权限。在线表、记录和附件的创建、导入与修改留到发布阶段，届时实际写入并读回；只读无法证明写入能力时标未验证。
- 结束时核对本轮新增文件，保留上面列出的产物，清理可确认属于本轮的探测材料；已有文件、共享依赖、历史证据和其他 run 的文件保持原样。清理失败时报告残留位置和原因。
