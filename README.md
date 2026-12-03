<div align="center">

<img src="./assets/logo.svg" alt="Argus 应用图标" width="96" height="96" />

# Argus

**让每一次验收，都有可追溯的依据**

PRD 规则与用例生成 · 人工评审门禁 · Web / H5 / API / 真机执行 · TLA+ 形式化验证 · 缺陷证据闭环

<p>
  <img src="https://img.shields.io/badge/Version-0.1.0-C89228?style=flat-square" alt="Version 0.1.0" />
  <a href="#技能一览">
    <img src="https://img.shields.io/badge/Agent_Skills-12_Skills-6044F5?style=flat-square" alt="12 Agent Skills" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11+-2E3A59?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Web_%2F_API-Playwright-4C35C4?style=flat-square" alt="Playwright" />
  <img src="https://img.shields.io/badge/Mobile-Appium_Android_%2F_iOS-4C35C4?style=flat-square" alt="Appium Android and iOS" />
  <img src="https://img.shields.io/badge/Formal-TLA%2B_%2F_TLC-2A2454?style=flat-square" alt="TLA+ TLC" />
</p>

<p>
  <a href="#快速安装">快速安装</a> ·
  <a href="#核心特性">核心特性</a> ·
  <a href="#工作流与架构">工作流与架构</a> ·
  <a href="#使用方式">使用方式</a> ·
  <a href="#技能一览">技能一览</a> ·
  <a href="#运行要求">运行要求</a> ·
  <a href="#项目结构">项目结构</a>
</p>

</div>

---

AI 参与软件验收时，常见痛点是跳过需求追溯、凭空猜测页面定位器、把工具异常误报为通过，或把测试配置写进被测代码仓。**Argus** 是一套基于 [Agent Skills](https://agentskills.io/) 规范构建的测试技能集，通过**脚本强制门禁、人工用例评审、仓库外私有工作区隔离**，把 PRD 需求、测试用例、跨端执行结果与缺陷证据完整串联为可审计的测试交付。

## 快速安装

### 1. 使用 [skills CLI](https://skills.sh/)（推荐，全宿主通用）

适用于 Cursor、Codex、Claude Code、Antigravity、Grok、pi 等兼容 [Agent Skills](https://agentskills.io/) 的宿主：

```bash
npx skills add kevinqpeng/argus
```

完整测试流程的技能通过相对路径引用彼此，建议安装在同一个技能目录；仅需整理需求时可单独安装 `prd-rewrite`。查看可安装列表或按宿主全局安装：

```bash
npx skills add kevinqpeng/argus --list
npx skills add kevinqpeng/argus --agent grok -g
```

### 2. 使用插件或包安装

支持通用 `plugin.json` 或原生插件/包管理的宿主，可在任意目录一次装好整套技能：

| 宿主 | 安装命令 | 说明 |
| --- | --- | --- |
| **Claude Code** | `/plugin marketplace add kevinqpeng/argus`<br/>`/plugin install argus@argus-marketplace` | 通过 `.claude-plugin/` 市场与插件清单安装 |
| **Antigravity** | `agy plugin install https://github.com/kevinqpeng/argus` | 读取根 `plugin.json`；本地修改用 `./argus`，纯技能用 `npx skills add kevinqpeng/argus --agent antigravity -g` |
| **Grok** | `grok plugin install kevinqpeng/argus --trust` | 升级用 `grok plugin update` |
| **pi** | `pi install git:github.com/kevinqpeng/argus` | 自动发现 `skills/`；项目级加 `-l`，升级用 `pi update --extensions`，卸载用 `pi remove git:github.com/kevinqpeng/argus` |

重启会话后即可按任务调用技能。以上方式共享同一套 `skills/`；执行自动化测试前仍需按需配置对应运行依赖与目标授权。

## 核心特性

| 能力 | 说明 |
| --- | --- |
| **PRD 规则提取与用例设计** | 按需求列出规则、只读源码摸底、编写 `cases.json` 并派独立只读子 Agent 评审，一键渲染 XMind / Excel / CSV 评审表；支持将既有 Excel / CSV 直接转为 XMind。 |
| **独立需求整理** | `prd-rewrite` 可脱离测试流程单独整理或更新分散需求，保留原意、业务规则与例外，输出面向开发与测试的简洁 Markdown。 |
| **脚本强制阶段门禁** | 由 `next_step.py` 单步推进、`phase_gate.py` 校验 `design` → `review` → `target` → `scripts` → `cases` → `execution` → `delivery` → `report` 八道关口，默认等待人工评审通过后才执行。 |
| **探针验证与跨端真机执行** | 先通过真实探针采集页面地图再生成脚本；支持 Playwright 执行 Web / H5 / API，Appium 执行本地 Android / iOS 真机，并附带免 Xcode 的 IPA / WDA 与 APK 保留数据安装辅助技能。 |
| **按需 TLA+ 形式化验证** | 遇到并发、重试、回调或复杂状态机交错难题时，通过 `formal-verification` 调用真实 Java + TLC 检查模型，反例自动绑定回 `cases.json` 并跟踪实机回放。 |
| **缺陷回归与证据闭环** | `retries=0` 首次失败即停并产出诊断包；`bug-reporter` 完成失败归因、指纹查重与本地 Excel / CSV 交付，回归验证保留原 run 与 Bug 关联。 |
| **只读隔离与私有工作区** | `setup-argus` 每项目配置一次并在后续 run 自动复用；凭据、快照、脚本与证据全部保存在 Git 仓库外的私有工作区，被测源码仓保持零改动。 |

## 工作流与架构

```mermaid
flowchart LR
  PRD["1. PRD 与授权<br/>登记 run (setup-argus)"] --> Cases["2. 写用例与独立评审<br/>prd-to-cases"]
  Cases -. "按需并发/状态机检查" .-> Formal["TLA+ 模型检查<br/>formal-verification"]
  Formal -. "反例回填用例" .-> Cases
  Cases --> Review{"3. 人工评审门禁<br/>phase_gate: review"}
  Review -->|"修改意见"| Cases
  Review -->|"明确通过"| Explore["4. 目标冻结 · 页面探索 · 脚本生成<br/>target / scripts / cases"]
  Explore --> Exec["5. 跨端执行与复现<br/>web-e2e-test / mobile-e2e-test"]
  Exec --> Bug["6. 缺陷归因与本地交付<br/>bug-reporter (delivery)"]
  Bug --> Report["7–8. 非功能标注 · 报告与清理<br/>report.md + 产物视图"]
```

每次运行分配独立 `runId`、冻结配置与输入指纹，按用例方案（`--suite`）归组并产出 `YYYYMMDD-功能名称-类型` 交付物与产物视图。门禁、隔离与恢复细则见 [阶段门禁](skills/argus/references/gates.md)、[工作流组合](skills/argus/references/workflows.md) 与 [私有工作区](skills/setup-argus/references/storage.md)。

## 使用方式

### 1. 首次项目配置

在项目首次使用时调用 `setup-argus`，完成模型偏好、测试目标与私有工作区配置；同项目后续新任务自动复用配置并创建独立 run，仅补齐当前阶段缺失项。各宿主配置路径与调用差异见 [宿主适配说明](skills/setup-argus/references/hosts.md)。

### 2. 完整 PRD 验收或缺陷回归

```text
使用 argus 验收这份 PRD。测试范围包括 Web 和 API，
目标环境与测试账号使用我已配置的私有工作区。
```

```text
使用 argus 回归验证这些已修复的 Bug，关联原用例和证据，
并报告每个问题是否已验证修复。
```

### 3. 单阶段调用或独立整理需求

可直接从任意单阶段切入，Agent 会自动补齐必需前置并在指定终点结束（详见 [独立调用与工作流组合](skills/argus/references/workflows.md)）：

```text
# 仅整理需求（无需测试环境、账号或 run）
使用 prd-rewrite 整理这份需求，面向开发和测试，保留业务规则与例外，输出清晰简洁的 Markdown。

# 仅生成用例评审表
使用 prd-to-cases，根据这份需求生成用例评审表，暂不执行测试。

# 仅基于已批准用例生成自动化脚本
使用 argus，按这次已批准的用例仅生成脚本，暂不执行。

# 直接执行外部用例表
使用 web-e2e-test，执行我提供的用例 Excel，保留原步骤和预期，结果只保存本地。
```

## 技能一览

`argus` 为主编排入口，按测试阶段串联其余技能；每个技能也可按场景独立调用。

| 技能 | 用途 |
| --- | --- |
| [argus](skills/argus/SKILL.md) | 编排 PRD 验收、页面探索、脚本生成、缺陷回归与结果交付 |
| [formal-verification](skills/formal-verification/SKILL.md) | 按需使用 Java + TLC 检查并发、重试与状态机，并跟踪反例回放 |
| [setup-argus](skills/setup-argus/SKILL.md) | 配置项目模型偏好、测试目标、私有工作区与本机配置页 |
| [prd-rewrite](skills/prd-rewrite/SKILL.md) | 独立整理或更新需求 Markdown，保留原意、例外与来源 |
| [prd-to-cases](skills/prd-to-cases/SKILL.md) | 从 PRD 列规则、源码摸底、写用例与独立评审，输出 `cases.json` 与评审表 |
| [cases-to-xmind](skills/cases-to-xmind/SKILL.md) | 将默认格式的用例 Excel / CSV 逐字转换为 XMind，跳过重跑用例生成 |
| [decision-router](skills/decision-router/SKILL.md) | 平台选择、按需形式化、配置变更与失败归因的宿主侧路由规则 |
| [web-e2e-test](skills/web-e2e-test/SKILL.md) | 使用 Playwright 在隔离 harness 中执行 Web、H5 与 API 测试 |
| [mobile-e2e-test](skills/mobile-e2e-test/SKILL.md) | 使用 Appium 执行 Android 与 iOS 本地真机测试 |
| [android-apk-install](skills/android-apk-install/SKILL.md) | 辅助安装：将用户提供的 APK 保留数据安装到 ADB 连接的 Android 真机 |
| [ios-ipa-install](skills/ios-ipa-install/SKILL.md) | 辅助安装：使用 `go-ios` 免 Xcode 预检签名并将 IPA 或预签名 WDA 装到 iPhone |
| [bug-reporter](skills/bug-reporter/SKILL.md) | 缺陷归因、指纹查重、记录明细并交付本地测试汇总表 |

## 运行要求

| 类别 | 要求 |
| --- | --- |
| **Agent 宿主** | Cursor、Codex、Claude Code、Antigravity、Grok、pi 等支持 Agent Skills 的宿主；模型、子 Agent 与工具能力以当前宿主为准 |
| **基础运行环境** | Python 3.11+（内置校验与编排脚本均基于标准库） |
| **测试执行依赖** | Web / API 测试需 Playwright；移动端真机测试需 Appium 及 UiAutomator2 / XCUITest 驱动；启用形式化验证时需 Java 11+ 与 `tla2tools.jar` |
| **测试输入与隔离** | 提供完整 PRD、明确范围与目标授权；凭据、测试账号与运行证据保存在 Git 仓库外的私有工作区 |

独立需求整理（`prd-rewrite`）仅需材料读取能力。若宿主能力、工具、授权或证据不足，Argus 会如实报告阻塞或部分完成，测试结论始终以实际执行记录为准。

## 项目结构

```text
argus/
├── plugin.json                     # 通用插件清单（agent-plugins.org 1.0.0）
├── .claude-plugin/                 # Claude Code 插件与市场清单
├── assets/                         # Logo、流程图与示例素材
├── scripts/                        # 仓库级 Skill 文档门禁与标识保留检查
├── .agents/skills/skill-review/    # 本仓库维护专用自检技能（internal: true，不对外分发）
└── skills/                         # 对外分发的 12 个标准 Agent Skills
    ├── argus/                      # 主流程、页面探索、脚本生成与共享契约
    ├── formal-verification/        # 按需 TLA+ 形式化验证
    ├── setup-argus/                # 环境初始化、本机配置页与诊断
    ├── prd-rewrite/                # 独立需求整理
    ├── prd-to-cases/               # 用例设计、渲染与导入
    ├── cases-to-xmind/             # 用例表转 XMind
    ├── decision-router/            # 语义判断与路由规则
    ├── web-e2e-test/               # Web / H5 / API 执行
    ├── mobile-e2e-test/            # Android / iOS 真机执行
    ├── android-apk-install/        # Android APK 辅助安装
    ├── ios-ipa-install/            # iOS IPA / WDA 辅助安装
    └── bug-reporter/               # 缺陷记录与本地交付
```

每个对外技能均以 `skills/<name>/SKILL.md` 为入口，遵循 `agentskills.io` 扁平目录与命名规范，相关脚本和按需参考文档位于各技能目录内。参与仓库维护请查阅 [AGENTS.md](AGENTS.md) 与 [lessons.md](lessons.md)。

## 致谢

- [Agent Skills](https://agentskills.io/)：开放技能规范与渐进式披露约定
- [pstack](https://github.com/backnotprop/pstack)：项目组织形式与多宿主适配参考
