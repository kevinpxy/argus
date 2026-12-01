<div align="center">

# Argus

**让每一次验收，都有可追溯的依据。**

面向 AI Agent 的测试技能集，将需求、用例、执行结果和缺陷证据串联起来。

[快速开始](#快速开始) · [工作流程](#工作流程) · [技能一览](#技能一览) · [运行要求](#运行要求)

</div>

---

## Argus 能做什么

Argus 通过一组 [Agent Skills](https://agentskills.io/) 编排软件测试。提供完整 PRD、测试范围和授权后，Agent 根据冻结的需求与场景设计用例，执行测试，并交付包含范围、结果和证据的报告。

- **PRD 验收**：提取验收条件，冻结测试场景，生成可供人工评审的用例。
- **需求整理**：独立将分散需求整理为易读、可维护的 Markdown，保留原意与例外。
- **端到端测试**：按范围执行 Web、H5、API 和本地移动端真机测试。
- **缺陷回归**：关联原 Bug、用例和证据，验证修复后的实际行为。
- **人工评审**：在执行前提交用例和必需矩阵，默认等待人工评审通过。评审通过即接受执行。
- **形式化验证**：按需使用 TLA+ 分析状态、并发和重试等问题，将反例转为真实测试义务并跟踪回放。
- **测试交付**：记录失败、证据和缺陷，输出结构化结果与测试报告。
- **专项测试**：按用户选择执行性能或安全测试。

## 快速开始

### 1. 安装技能

使用 [skills CLI](https://skills.sh/) 安装：

```bash
npx skills add kevinqpeng/argus
```

选择所需技能，再选择需要使用的 Agent。完整测试流程的技能通过相对路径引用彼此，请将它们一同安装在同一个技能目录中；仅整理需求可单独安装 `prd-rewrite`。也可以只装给指定宿主，例如 `npx skills add kevinqpeng/argus --agent grok -g`。

也可以查看可安装的技能：

```bash
npx skills add kevinqpeng/argus --list
```

#### 使用插件安装

支持插件安装的宿主可一次装好整套技能，下面命令在任意目录执行均可。

**Cursor**（界面安装，无 CLI 命令）

1. Customize → Plugins → From GitHub Repository，填入 `kevinqpeng/argus`。
2. 安装 `argus`，选择用户或项目范围。
3. 重启窗口或执行 Developer: Reload Window，在 Customize 中确认技能已列出。

从 GitHub 导入时只读取已推送的版本。验证尚未推送的本地修改时，将完整仓库复制到 `~/.cursor/plugins/local/argus` 后重新加载窗口。企业版可能需管理员允许本地插件导入；模型、子 Agent 和工具能力以当前会话为准。

**Codex**

```bash
codex plugin marketplace add kevinqpeng/argus
codex plugin add argus@argus-marketplace
```

**Claude Code**

```text
/plugin marketplace add kevinqpeng/argus
/plugin install argus@argus-marketplace
```

**Antigravity**

```bash
agy plugin install https://github.com/kevinqpeng/argus
```

安装时会把仓库的默认分支克隆后复制到 Antigravity 插件目录，重复执行会替换已有安装。要装尚未推送的本地修改时，改为指向本地目录：`agy plugin install ./argus`。若只想要技能、不要插件，可运行 `npx skills add kevinqpeng/argus --agent antigravity -g`。

**Grok**

```bash
grok plugin install kevinqpeng/argus --trust
```

不带 `--trust` 时会先展示来源并停下，确认后重跑一次即可；升级用 `grok plugin update`。

**pi**

```bash
pi install git:github.com/kevinqpeng/argus
```

pi 以 package 形式安装，仓库根目录的 `skills/` 会被自动发现，默认写入 `~/.pi/agent/settings.json`；加 `-l` 则写项目级 `.pi/settings.json`。升级用 `pi update --extensions`，卸载用 `pi remove git:github.com/kevinqpeng/argus`。

重新启动会话后，按任务调用相应技能。以上插件、包与 skills CLI 安装方式使用同一组技能；执行测试前仍需配置所需工具和授权。

### 仅整理需求

直接选择插件中的 `prd-rewrite`（显示名可能带宿主插件前缀），并提供材料：

```text
使用 prd-rewrite 整理这份需求，面向开发和测试，
保留业务规则与例外，输出清晰简洁的 Markdown。
```

该技能交付文档后结束，无需先调用 `argus`、`setup-argus` 或 `prd-to-cases`，也不需要测试账号或 run。它不由用例生成流程自动调用。更新已有整理稿时，同时提供上一版及本次需求来源。

若曾独立安装同名技能，先在新会话确认插件入口可发现且可独立整理，再移除旧独立入口；符号链接与真实目录分别处理，保留历史需求文档，回退材料放在版本库或迁移工作区，避免同名定义冲突。

### 2. 配置运行环境

项目首次使用时调用 `setup-argus`，按照提示配置 Agent 模型、测试目标和结果交付方式。此后同项目新测试任务直接复用已保存配置并创建独立 run，不重复设置问卷或整套 setup 检查；新增能力或配置变化只补相关项。执行 Web 或移动端测试时，仍核验本轮目标、所需依赖和权限，保持运行隔离与用例评审。

凭据、测试账号和运行数据应保存在私有工作区，不要提交到代码仓库。

### 3. 开始测试

在支持技能的 Agent 中调用 `argus`，并提供 PRD、测试范围和目标环境。例如：

```text
使用 argus 验收这份 PRD。测试范围包括 Web 和 API，
目标环境与测试账号使用我已配置的私有工作区。
```

验证已报告的缺陷修复时，提供原 Bug 记录或原测试运行结果：

```text
使用 argus 回归验证这些已修复的 Bug，关联原用例和证据，
并报告每个问题是否已验证修复。
```

各宿主的调用方式和配置位置见 [宿主适配说明](skills/setup-argus/references/hosts.md)。

### 只做一个阶段，或组合多个阶段

不必先调用 `argus`。直接说明输入和需要的产物，Agent 会补齐必要前置，在指定终点结束：

```text
使用 prd-to-cases，根据这份需求生成用例评审表，暂不执行测试。

使用 web-e2e-test，执行我提供的用例 Excel，保留原步骤和预期，结果只保存本地。

使用 argus-script-generation，按这次已批准的用例生成脚本，暂不执行。

使用 argus，从需求生成用例，评审通过后执行 Web E2E 并交付结果。
```

仅设计不需要测试环境、账号或浏览器。外部用例先规范化并校验来源与完整性，不要求重新写 PRD；缺失或含糊的预期仍需确认。探索、脚本和真实执行继续遵守人工评审及各阶段门禁；只执行外部用例的结论限于该用例基线。完整工作流复用同一套能力与有效交接，不重复生成。详见[独立调用与工作流组合](skills/argus/references/workflows.md)。

## 工作流程

![Argus 工作流程：需求与授权、配置与冻结、场景与用例、人工评审、执行与复现、缺陷与证据、执行结果、报告与交付](assets/workflow.svg)

Argus 为每次运行记录独立的 runId、配置和输入指纹。输入或配置发生变化时，流程会创建新的运行记录并保留历史。测试可以针对没有源码的应用或服务进行，记录其版本和目标即可。

场景设计完成后交付用例评审表；默认等待人工明确评审通过后才执行。评审通过即接受执行。评审提出修改时重新生成并提交。执行结果写入独立结果表，保留评审材料。形式化验证按风险路由，所选模型检查及反例的真实回放未闭环时保持阻塞。

冻结用例前先核对 PRD 来源、跨模块依赖和测试义务。人工评审通过即接受执行。来源缺口、规则未明和范围外关联影响保持可见；旧运行缺少影响分析时新建 run 补齐。执行结果以 results.json 为准；工具失败、阻塞或证据不足不会被算作通过。每条用例执行前再判断是否需要 MySQL 核验；需要时冻结查询和断言。

缺陷回归保留原运行和 Bug 关联：所有关联用例及必需矩阵通过、原预期得到验证后才标记已验证修复；证据不足或执行阻塞标记未确认。部分回归不会冒充全量验收。发布失败时只恢复发布，不重复执行业务测试。

交付物使用 `YYYYMMDD-功能名称-类型` 命名，包括用例表、执行结果表、Bug 列表和测试报告；报告包含范围、结果、证据、评审与形式化门禁状态。

## 技能一览

`argus` 是主入口，按测试阶段读取其他技能。也可以根据任务直接调用相应技能。

| 技能 | 用途 |
| --- | --- |
| [argus](skills/argus/SKILL.md) | 编排 PRD 验收、缺陷回归和结果交付 |
| [formal-verification](skills/argus/skills/formal-verification/SKILL.md) | 按需使用 TLA+ 检查状态、并发与重试，并跟踪反例回放 |
| [setup-argus](skills/setup-argus/SKILL.md) | 配置模型、目标、工作区和缺陷交付方式 |
| [prd-rewrite](skills/prd-rewrite/SKILL.md) | 独立整理或更新需求 Markdown，保留原意、例外与来源 |
| [prd-to-cases](skills/prd-to-cases/SKILL.md) | 从 PRD 列规则、写用例、独立评审，输出 cases.json 与评审表 |
| [cases-to-xmind](skills/cases-to-xmind/SKILL.md) | 把已有的默认格式用例 Excel/CSV 直接转成 XMind，无需重跑用例生成 |
| [decision-router](skills/decision-router/SKILL.md) | 平台、形式化、配置变更与失败归因的路由规则 |
| [web-e2e-test](skills/web-e2e-test/SKILL.md) | 执行 Web、H5 和 API 测试 |
| [mobile-e2e-test](skills/mobile-e2e-test/SKILL.md) | 使用 Appium 执行 Android 和 iOS 本地真机测试 |
| [android-apk-install](skills/android-apk-install/SKILL.md) | 辅助安装：将用户指定的 APK 保留数据装到 ADB 连接的 Android 真机 |
| [ios-ipa-install](skills/ios-ipa-install/SKILL.md) | 辅助安装：用 go-ios 免 Xcode 预检签名并将 IPA 或预签名 WDA 装到 iPhone |
| [bug-reporter](skills/bug-reporter/SKILL.md) | 查重、记录缺陷并交付测试结果 |
| [performance-test](skills/performance-test/SKILL.md) | 执行选定的 API 压测和数据库基准测试 |
| [security-test](skills/security-test/SKILL.md) | 执行选定的安全测试 |
| [skill-review](skills/skill-review/SKILL.md) | 仓库维护：改完 Skill 文档或门禁脚本后按 lessons.md 检查并修复到对齐原则 |

## 运行要求

以下为测试流程要求。独立需求整理仅需材料读取能力，使用 Mermaid 时按需渲染。

- **Agent 宿主**：Cursor、Codex、Claude Code、Antigravity、Grok、pi 等可读取 Agent Skills 的宿主；模型、子 Agent 和工具能力以实际宿主为准。
- **测试输入**：提供完整 PRD、明确的测试范围、目标环境和必要授权。
- **测试工具**：Web 测试依赖 Playwright；移动端真机测试依赖 Appium 和对应驱动。专项测试依赖所选工具。
- **私有数据**：配置、凭据、测试数据和证据保存在仓库外的私有工作区。

若宿主能力、工具、授权或证据不足，Argus 会报告阻塞或部分完成。测试结论以实际执行记录为准。

## 项目结构

```text
skills/
  argus/              主流程与共享契约
  setup-argus/        环境与模型配置
  prd-rewrite/ 独立需求整理
  prd-to-cases/       用例设计
  cases-to-xmind/     用例表转 XMind
  decision-router/    语义判断与路由
  web-e2e-test/       Web 和 API 测试
  mobile-e2e-test/    移动端真机测试
  android-apk-install/ Android APK 辅助安装
  ios-ipa-install/    iOS IPA / WDA 辅助安装
  bug-reporter/       缺陷记录与交付
  skill-review/       Skill 改动自检（仓库维护）
  performance-test/   性能测试
  security-test/      安全测试
```

每个技能的入口为 `SKILL.md`；相关脚本和按需读取的规则位于各技能目录内。项目组织形式参考 [pstack](https://github.com/backnotprop/pstack)。
