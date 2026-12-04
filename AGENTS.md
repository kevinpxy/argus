# AGENTS.md

> Argus — 面向 AI Agent 的测试技能集，将需求、用例、执行结果与缺陷证据串联起来。

## 项目结构与维护约定

```text
skills/<skill-name>/
  SKILL.md          # 技能入口与核心工作流
  references/       # 按需加载的参考文档与模板
  scripts/          # Python 辅助脚本与门禁校验
  tests/            # pytest / unittest 单元测试
.agents/skills/     # 仅用于本仓库维护的内部技能（不随对外技能分发）
plugin.json         # 插件元数据（与 .claude-plugin/ 保持同步）
```

- **相对路径与清单一致**：技能间通过相对路径互相引用；新增、重命名或迁移技能时，同步检查相关 `SKILL.md` 引用及插件清单（由 `check_skill_docs.py` 校验）。
- **文档与脚本语言**：面向用户和 Agent 的说明、提示词与注释以简洁准确的中文为主；代码符号、配置键与 CLI 参数保持英文原名。
- **改写 Skill 文档**：新增或修改 `SKILL.md`、`references/`、门禁脚本前，按 [lessons.md](lessons.md#原则) 改写；改完按 [skill-review](.agents/skills/skill-review/SKILL.md) 完成检查、修复并汇报。本地可将 [pre-commit](scripts/pre-commit) 装入 `.git/hooks/pre-commit` 在提交前自动拦截。
- **测试验证**：修改 `scripts/` 或门禁逻辑后，运行对应技能的 `pytest`（如 `pytest skills/argus/tests`、`pytest skills/prd-to-cases/tests`）并确认全部通过。
- **验收分层**：包验收（`check_skill_docs.py` 与脚本自测通过、宿主安装文件可读）、宿主验收（新会话能发现并触发 Skill、运行工具、区分默认模型与会话模型）、集成验收（UI/API 正常与权限链路、失败 screenshot/trace、表格增查改与附件，性能/安全按所选范围）三层分别报告，包验收通过只代表包本身。
- **敏感数据隔离**：`.env*`、测试账号及运行产物保存在私有工作区，严禁提交到仓库。

---

## 代码与行为风格（对齐全局 AGENTS.md）

### 1. 先思考再编码（Think Before Coding）

- 不猜测、不隐藏困惑；在动手前明确假设与权衡。
- 存在多种解释或实现路径时，直接说明选项而不是静默决定；需求不清时先停下询问。
- 有更简洁的方案时主动提出。

### 2. 简洁优先（Simplicity First）

- 用最小改动解决问题，不添加未要求的特性、配置项或单次使用的抽象。
- 不为不可能发生的场景编写冗余防御代码。

### 3. 外科手术式修改（Surgical Changes）

- 只修改与任务直接相关的代码和文档，匹配既有风格与格式。
- 不顺手“优化”无关代码、不删除既有的未使用代码或无关注释（发现可顺带提及）。
- 及时清理自己本次改动引入的孤立 import、变量或文件。

### 4. 目标驱动执行（Goal-Driven Execution）

- 将任务拆解为可验证的完成标准（先写/定位测试 → 修改 → 跑通验证），循环至全部通过。

### 5. 硬性整洁规则与工具约定

- **仓库整洁**：不留临时文件、死代码、无用目录；`__pycache__/`、`.pytest_cache/` 等产物不纳入版本控制。
- **Shell 命令**：优先使用 `rtk` 前缀执行命令；受限沙箱报错时回退到原生命令。
- **代码检索**：若仓库存在 `.codegraph/`，优先使用 `codegraph` 定位符号与调用链。

---

## Git 提交规范（对齐全局 commit 规则）

所有 commit message 必须遵循 **Conventional Commits** 格式，并使用**中文描述**。

### 格式

```text
<type>: <中文描述>
<type>(<scope>): <中文描述>
```

### 允许的 type

| type | 说明 |
|------|------|
| `feat` | 新功能 |
| `fix` | Bug 修复 |
| `docs` | 文档变更（含 `README.md`、`SKILL.md`、参考文档） |
| `style` | 代码或文档格式调整（不改逻辑） |
| `refactor` | 代码重构 |
| `perf` | 性能优化 |
| `test` | 测试用例或测试脚本相关 |
| `chore` | 构建、依赖、插件清单等杂项 |
| `ci` | CI/CD 配置变更 |
| `revert` | 回滚提交 |

### 推荐 scope（落定到 Argus）

- **技能级改动**：使用对应技能目录名，如 `argus`、`formal-verification`、`prd-to-cases`、`cases-to-xmind`、`prd-rewrite`、`setup-argus`、`decision-router`、`bug-reporter`、`web-e2e-test`、`mobile-e2e-test`、`android-apk-install`、`ios-ipa-install`、`skill-review`。
- **仓库级改动**：跨技能或根配置变更可使用 `plugin`、`docs`、`ci`，或省略 scope。

### 示例

```text
feat(setup-argus): 新增无收益空壳运行与项目自动清理机制
fix(prd-to-cases): 调整独立判定阈值
docs(argus): 优化影响分析证据复用
refactor(prd-to-cases): 泛化决策表组合规则
test(argus): 补齐设计门禁计时来源并验证缺失来源阻断
```

### 提交约束

- 描述使用简洁准确的中文，第一行控制在 **72 字符以内**。
- **禁止**在 commit message 中使用英文完整句子描述变更（`type` 与 `scope` 保持英文，描述使用中文）。
- **禁止**使用 `WIP`、`临时` 等无意义前缀。
- 涉及 issue 时在 body 末尾添加 `Closes #123` 或 `Fixes #123`。
- 合并 PR 优先使用 `squash merge`，并生成符合上述规范的 commit message。
- **按需提交**：仅在用户明确要求时执行 `git commit`，不自动提交。
- **沙箱兼容**：如 Git 访问 `~/.gitconfig` 触发 `Operation not permitted`，在命令前加上 `GIT_CONFIG_GLOBAL=/dev/null`。
