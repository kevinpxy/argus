# Skill 精简与对齐经验

新增或改写任何 `SKILL.md`、`references/`、门禁脚本，或评估某个 Skill 是否太重时，按本文自检。参照对象是 `skills/prd-to-cases`：目标先行，步骤少，references 和脚本都最小。

## 原则

1. **目标先行，步骤可验收。** SKILL.md 开头一句写清目标；正文用 `## N.` 编号步骤，每步以「完成条件」收尾。入口分流用一张「请求｜入口」表。
2. **description 是触发器。** 动词开头说做什么，再用「Use when …」列出触发场景。正文才写怎么做。
3. **按需读取。** 写「用到哪条读哪节」，不写「先读 X」。链接到具体锚点，不链整篇。
4. **正向表述。** 写应该怎么做和原因，例如「目标只来自 web-private.json」而不是「禁止自建环境」。凭据不进聊天、不改被测仓库、不覆盖已有文件这类安全底线可以保留否定句。
5. **单一事实来源。** 每类信息只有一个所属文件，其他地方只放链接。setup-argus 的分工：
   - `storage.md`：文件位置、项目与 run 身份、私有文件。
   - `config.md`：argus-model.json 字段与开关语义。
   - `models.md`：模型映射与强度。
   - `interaction.md`：怎么提问。
   - `full-setup.md`：完整 setup、doctor、产物边界、宿主差异。
6. **脚本已强制的规则，文字删掉。** 门禁、字段、哈希、时间先后由 `phase_gate.py`、`lifecycle.py`、`workspace.py` 检查时，文档只写一句「以脚本输出为准」，保留脚本判断不了的部分（为什么、怎么取舍、预算）。同一条规则第二次想写成文字时，改成脚本检查。
7. **先删后加。** 去重时直接删重复段落，不在原处留摘要；需要时加一个锚点链接。
8. **动结构前先验证前提。** 计划把文件或职责搬到别处时，先查调用关系。例：`prune_runs.py` 操作的是 workspace.py 管理的状态根，ensure-run 通过 `auto_prune` 调用它，搬到 argus 会制造跨 Skill 依赖，所以留在原处。

## 流程

1. **度量。** 中文长段落一段一行，行数会失真，用字符数和否定句数：

   ```sh
   wc -m skills/<skill>/SKILL.md skills/<skill>/references/*.md
   python3 -B scripts/check_skill_docs.py   # 否定句统计已排除“不可用/不可执行”
   ```

2. **找重复。** 对照第 5 条的分工，把越界内容删回所属文件。
3. **对照脚本。** 逐条核对文档规则是否已由脚本检查，已检查的删掉。
4. **改写。** 目标先行、编号步骤、正向表述；保留所有被引用的锚点（先 `grep -rn "<文件>.md#" skills` 列出）。
5. **验证。**
   - 三组测试：`skills/setup-argus/tests`、`skills/argus/tests`、`skills/bug-reporter/scripts`，均用 `python3 -B -m unittest discover -p 'test_*.py'`。
   - `python3 -B scripts/check_skill_docs.py`：检查链接与锚点（含 `.py` 里写的 `skills/...md#锚点`，曾漏掉 `next_step.py` 的失效锚点）、description 触发句、第一个步骤前的强制「先读」，并列出否定句最多的文件。BLOCKED 时按输出修复。
   - 清理：`find . -name __pycache__ -not -path './.git/*' -exec rm -rf {} +`。
6. **汇报。** 给出改前改后的字符数和否定句数，未达标的目标如实说明原因。

## 已知差距

- 测试和链接检查只证明没改坏，不证明 Agent 更省力。判断效果要用同一个 setup 任务分别跑旧版 `7424181` 和新版，对比读取文件数、提问轮数和是否到 READY。
- setup-argus 的 references 仍比 prd-to-cases 重一个量级，主要是移动端探测、MySQL 验证、宿主差异这些没有别处可放的规则。
