# 完整 setup 与诊断

用户明确要求 setup、重配、切换默认模型、reset 或 doctor 时进入本文；新 run 的日常准备走 [setup-argus 四步](../SKILL.md#2-调用-ensure-run)。范围来自用户请求，未限定时执行全部步骤。保存配置读 [配置规范](config.md)，收集选择读 [阻塞问答](interaction.md)，模型阶段读 [角色映射与推理强度](models.md)。

## 1. 识别宿主与配置来源

- 从当前会话元信息识别宿主，模型名只用于展示。配置默认模型和会话实际模型分开记录，读不到的会话模型记为 unknown。
- 运行 `python3 <setup-argus>/scripts/host_config.py doctor --host <宿主>` 做只读发现，参数全集见 `--help`。`--runtime-dir` 或原生环境变量确定 Agent 根目录，`--state-dir`/`ARGUS_HOME` 只控制产物根。
- 脚本只探测已知用户级候选，结果标 candidate。宿主核对 managed/user/project/profile/env/启动覆盖后，按低到高顺序多次传 `--config`，Codex 可加 `--profile`；agy 的 JSON 候选用已安装版本验证。各宿主位置见下方 [宿主适配](#宿主适配)。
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

- Web：按 [Playwright 安装引导](playwright.md) 检查 Node.js/npm、隔离 harness 内的 Playwright 和浏览器；选了 ego 时按 [ego 辅助引导](ego.md) 检查。目标与账号文件按 [存储规则](storage.md) 由用户填写。
- 移动端：按存储规则识别设备与应用、补齐私有配置，再按 [Appium 安装引导](appium.md) 检查依赖。
- MySQL：报告当前项目配置状态；用户要求配置时按 [MySQL 项目配置](storage.md#mysql-项目配置) 创建模板，连接验证按其中条件执行。
- TLC：按 [TLC 安装引导](tlc.md) 只读探测 Java 11+ 与 `tla2tools.jar`，安装留到实际启用形式化验证时。
- Bug 记录通道：本地 CSV/Excel 在本轮临时目录验证创建、写入与读回；在线通道只读核对身份、目标和权限，写权限无法证明时标未验证。k6/sysbench/ZAP 按需探测。
- 证据是版本、help、样例输出与退出码。实际验证通过才标 READY，found-not-verified 保持未验证。缺少组件时先取得安装授权，再安装并验证。互不依赖的只读检查可以并发执行。

完成条件：每个选中能力都有真实证据，或明确标 BLOCKED/UNSUPPORTED；模型切换以实际调用验证为准。

## 4. 展示结果

- 先用独立加粗行给出结论：有缺项为「⚠️ Argus 配置待补齐」，配置完整但未验证为「⚠️ Argus 配置已保存，能力待验证」，所选能力全部验证通过为「✅ Argus 配置与验证完成」。doctor 用「Argus 诊断结果」。
- 配置状态表的列为「配置项｜是否已配置｜验证状态｜下一步」，每项一行，覆盖当前范围的 Web/移动端、MySQL、形式化工具（Java + TLC）、所选工具与 Bug 记录通道，以及人工用例评审的生效值。缺项和失败项排在前面，未选项标「未选择／不适用」。配置存在、字段完整与实际验证成功分开表达，空模板记为未配置。
- 尚未执行测试时，已有的累计 `bugs.csv`、`runs.csv` 标「历史内部累计表」，未生成的表格标「待测试后生成」。
- 路径另列「文件／用途｜绝对路径」表，含实际 configPath、相关私有文件和 projectDir，使用本轮返回的真实路径，缺失文件注明「待创建」，每个路径独占一行。
- 保留独立的「角色｜当前映射｜强度｜状态」模型表。最后用编号列表给出待办，只列文件名、缺失字段名和必要操作；Web 公开页面注明 `accounts` 可为 `{}`，MySQL 缺项注明只影响需要查库的用例。
- 表格直接渲染为 Markdown。排版示意（实际内容来自本轮检查）：

  **⚠️ Argus 配置待补齐**

  | 配置项 | 是否已配置 | 验证状态 | 下一步 |
  | --- | --- | --- | --- |
  | Web 目标与账号 | 待补齐 | 未验证 | 填写 `web-private.json` |
  | MySQL | 未配置（NOT_CONFIGURED） | 未连接 | 填写 `mysql-private.json`；仅查库用例需要 |

  1. 在 `web-private.json` 填写 `baseUrl` 和默认账号字段；公开页面可设 `accounts: {}`。
  2. 在 `mysql-private.json` 补齐 `host`、`database`、`username`、`password`；无需查库的用例照常执行。

## doctor

运行 `host_config.py doctor` 做只读诊断，展示默认与角色覆盖、请求与解析值、执行缺口，以及各依赖的现有安装状态，结论标题用「Argus 诊断结果」。doctor 全程只读：配置、私有模板、安装状态和数据库都保持原样，也不发起下载；需要修改的项列为待办，由用户决定是否进入完整 setup。

## 产物边界

- setup 的产物限于已确认的配置、所需私有配置模板、必要诊断证据，以及经授权安装且后续执行需要的依赖。用例、执行结果、Bug 表、测试汇总和测试报告由 Argus 对应阶段生成；选择记录格式或目标只保存选项。
- 本地能力探测的 CSV、Excel、输入、脚本等一次性文件放在本轮独立临时目录，验证后清理，失败或中断同样清理。项目目录、累计表目录、交付目录和已有表格保持原样。
- 在线通道在 setup 中只读核对身份、目标、结构及可查询的权限。在线表、记录和附件的创建、导入与修改留到发布阶段，届时实际写入并读回；只读无法证明写入能力时标未验证。
- 结束时核对本轮新增文件，保留上面列出的产物，清理可确认属于本轮的探测材料；已有文件、共享依赖、历史证据和其他 run 的文件保持原样。清理失败时报告残留位置和原因。

## 宿主适配

核对日期 2026-11-02。路径是已核对的候选，启动环境、配置覆盖和组织策略以当前宿主实测为准。agy 指 Google Antigravity，用户指其他产品时先澄清。

| 宿主 | 用户级安装入口 | 调用 | 默认模型发现 |
| --- | --- | --- | --- |
| Cursor | ~/.cursor/skills 或插件 | 在 Agent 中请求使用 argus | 当前会话公开的模型信息；无法确认时为 unknown |
| Codex | ~/.agents/skills；安装器另给 ~/.codex/skills 链接兼容旧版本 | `$argus` 或直接要求读取文件 | CODEX_HOME/config.toml 或 ~/.codex/config.toml，活动 profile；会话覆盖从宿主元信息读取 |
| pi | ~/.pi/agent/skills；亦支持 ~/.agents/skills | `/skill:argus`；修改后 `/reload` | PI_CODING_AGENT_DIR 或 ~/.pi/agent/settings.json 的 defaultProvider/defaultModel，项目 .pi/settings.json 及当前会话另核对 |
| Claude Code | ~/.claude/skills | `/argus` | settings.json 的 model，managed/project/local/env/启动覆盖按实际版本解析；具体会话模型通过宿主公开信息 |
| Grok CLI | ~/.grok/skills | 提及 argus 或直接读文件；原生快捷命令以本机 help 为准 | ~/.grok/config.toml 的 models.default，字段按 Grok 自己的格式读取 |
| agy | ~/.gemini/config/skills；安装器另给旧 IDE ~/.gemini/antigravity/skills 链接 | `/argus` 或直接读文件；CLI 更新后 `/skills reload`/新会话 | 先用当前界面/会话公开模型；settings.json 仅作候选，无法确认则 unknown，私有 protobuf 状态不解析 |

所有宿主都可使用无前缀的兜底指令：「读取 `<实际绝对路径>/argus/SKILL.md` 并遵循；PRD 是……，范围是……；Playwright 目标和账号按私有文件配置」。这只证明显式读取可用，菜单原生发现需另行实测。

共享 Skill 目录只存指令和脚本。setup 读写当前 Agent 根下的 argus-model.json；宿主原有的全局模型和凭据配置保持原样，角色值只写入当前宿主自己的文件。产物位置见 [存储规则](storage.md)。

| 宿主 | Agent 根解析 | 模型与强度执行规则 |
| --- | --- | --- |
| Cursor | ~/.cursor；可用 --runtime-dir 覆盖 | 从当前会话和工具发现模型、推理强度及委派能力；无法确认时为 unknown |
| Codex | CODEX_HOME 或 ~/.codex | 配置默认可读 model/model_provider/model_reasoning_effort 与活动 profile；当前会话和工具 model/reasoning_effort 参数以实际元信息为准 |
| pi | PI_CODING_AGENT_DIR 或 ~/.pi/agent | 模型/推理档位从当前会话目录及工具参数发现，字段和档位按 pi 自己的格式。强度只随模型串的 `:档位` 后缀传递且带 Provider 前缀，由 dispatch.py 拼好；会话模型未记录时该角色 BLOCKED |
| Claude Code | CLAUDE_CONFIG_DIR 或 ~/.claude | 模型 slug 用当前 Agent 工具接受的名称，强度按实际 effort 能力；完整 API ID 与工具别名分开使用 |
| Grok | GROK_HOME 或 ~/.grok | 默认模型读 models.default；本机发行文档支持 --reasoning-effort/--effort，具体档位按模型发现，session 可能无法解析 |
| agy | ~/.gemini/config，特殊安装用 --runtime-dir | 从本轮界面/工具发现模型和强度；没有显式设置能力时只继承实际会话或标不支持，只用公开字段 |

例如 Codex 为 ~/.codex/argus-model.json，Grok 为 ~/.grok/argus-model.json，pi 为 ~/.pi/agent/argus-model.json，Claude 为 ~/.claude/argus-model.json，agy 为 ~/.gemini/config/argus-model.json；均尊重对应环境变量或显式根目录。项目设置统一在该文件的 projects 字段中。

`host_config.py` 只读取选定宿主的用户配置，auth 文件、模型密钥库、动态 helper 和其他宿主的配置都在范围之外。白名单 model/provider 字符串与源哈希进入报告，endpoint 默认省略。报告的 `agentSlots` 是宿主子 Agent 并发硬上限：Codex 读 `[agents] max_concurrent_threads_per_session`（或 `features.multi_agent_v2` 下同名键），未配置时按实测 3（`source: observed-default`，宿主升级后以实测为准）；pi、Claude 等没有已知硬上限时 `value` 为 null。Argus 各切片脚本用它作 `--host-slots`/`--slots`，槽位少时自动切出更少更大的分片，见 [统一派发规则](../../argus/references/scheduling.md#所有子-agent-的派发规则)。没有可用委派工具，或严格绑定的模型没有执行证据时 BLOCKED。需要自定义 Provider 元信息时，只由当前宿主解析被选 Provider 的非敏感字段，记录 URL/协议的安全摘要和来源。

完整配置优先级按当前宿主官方规则解析，脚本给出的用户级候选只是候选。多个 `--config` 表示调用方已按该宿主的真实规则排好低到高顺序，各宿主各用自己的优先级。会话实际值无法观察时记为 unknown。

资料：

- [Codex Skills](https://developers.openai.com/codex/skills)
- [pi 官方 Skills](https://pi.dev/docs/latest/skills)
- [Claude Code Skills](https://code.claude.com/docs/en/skills)
- [Antigravity Skills](https://antigravity.google/docs/skills)
- Grok：本机随发行版本附带的 `~/.grok/README.md` 的 Agent Skills 与 Configuration 章节。同名的其他 Grok CLI 需单独核实兼容性。
