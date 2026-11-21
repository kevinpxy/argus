# 宿主适配

完整 setup 与 doctor 识别宿主、Agent 根目录和默认模型时读本文。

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

共享 Skill 目录只存指令和脚本，宿主原有的全局模型和凭据配置保持原样。Agent 根由 `workspace.py` 的 `RUNTIME_DIRS` 按 `--runtime-dir` > 宿主环境变量 > 默认目录解析，配置文件与产物位置见 [存储规则](storage.md)。

模型与强度的宿主差异：

- Codex 配置默认读 model/model_provider/model_reasoning_effort 与活动 profile，本轮值以会话元信息和工具 reasoning_effort 参数为准。
- pi 的强度只随 `Provider/模型ID:档位` 后缀传递，由 dispatch.py 拼好；会话模型未记录时该角色 BLOCKED。
- Claude Code 的模型 slug 用当前 Agent 工具接受的名称，完整 API ID 与工具别名分开使用。
- Grok 默认模型读 models.default，支持 --reasoning-effort/--effort，session 档位可能无法解析。
- Cursor 与 agy 从本轮界面和工具发现模型与强度，没有显式设置能力时只继承实际会话或标不支持。

`host_config.py` 只读取选定宿主用户配置中的白名单 model/provider 字段与源哈希，auth 文件、密钥库、动态 helper 和其他宿主的配置都在范围之外。报告的 `agentSlots` 是宿主子 Agent 并发硬上限，Argus 切片脚本用它作 `--host-slots`/`--slots`，见 [统一派发规则](../../argus/references/scheduling.md#所有子-agent-的派发规则)；没有已知上限时为 null。没有可用委派工具，或严格绑定的模型没有执行证据时 BLOCKED。

完整配置优先级按当前宿主官方规则解析，多个 `--config` 由调用方按真实规则排好低到高顺序。会话实际值无法观察时记为 unknown。

资料：

- [Codex Skills](https://developers.openai.com/codex/skills)
- [pi 官方 Skills](https://pi.dev/docs/latest/skills)
- [Claude Code Skills](https://code.claude.com/docs/en/skills)
- [Antigravity Skills](https://antigravity.google/docs/skills)
- Grok：本机随发行版本附带的 `~/.grok/README.md` 的 Agent Skills 与 Configuration 章节。同名的其他 Grok CLI 需单独核实兼容性。
