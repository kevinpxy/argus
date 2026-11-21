# Skill 精简与对齐经验

新增或改写任何 `SKILL.md`、`references/`、门禁脚本，或评估某个 Skill 是否太重时，按本文自检。参照对象是 `skills/prd-to-cases`：目标先行，步骤少，references 和脚本都最小。

## 原则

1. **目标先行，步骤可验收。** SKILL.md 开头一句写清目标；正文用 `## N.` 编号步骤，每步以「完成条件」收尾，条件写成可判断且穷尽的形式（如“全部行都有处置”），模糊的“理解清楚”会让 Agent 提前收尾。入口分流用一张「请求｜入口」表。（Completion criterion，防 Premature completion；mattpocock）
2. **description 是触发器。** 动词开头说做什么，再用「Use when …」列出触发场景，一个场景一个触发词，同义词合并。正文才写怎么做。（Context pointer，One trigger per branch；mattpocock）
3. **按需读取。** 每个分支都要的内容留在正文，只有部分分支用到的放进 references，写「用到哪条读哪节」，不写「先读 X」。链接到具体锚点，不链整篇。（Information hierarchy 与 Progressive disclosure；mattpocock。Minimize Reader Load；pstack）
4. **同一概念放在一处。** 一个概念的定义、规则和例外放在同一标题下；句子出现在不相干的段落里（如“以上为执行分片”接在用例生成后面）就挪回原处。全文太长时按分支拆分。（Co-location 与 Sprawl；mattpocock）
5. **正向表述。** 写应该怎么做和原因，例如「目标只来自 web-private.json」而不是「禁止自建环境」。凭据不进聊天、不改被测仓库、不覆盖已有文件这类安全底线可以保留否定句，并配上正向目标。（Negation 失效模式，Prompt the positive；mattpocock）
6. **单一事实来源。** 每类信息只有一个所属文件，其他地方只放链接。setup-argus 的分工：
   - `storage.md`：文件位置、项目与 run 身份、Web 私有文件模板、迁移。
   - 执行期内容归使用方：Playwright/ego 在 web-e2e-test，Appium 与移动端私有配置在 mobile-e2e-test，账号池在 argus `execution-planning.md`，MySQL 连接在 argus `mysql.md`，TLC 在 formal-verification。
   - `config.md`：argus-model.json 字段与开关语义。
   - `models.md`：模型映射与强度。
   - `interaction.md`：怎么提问。
   - `full-setup.md`：完整 setup、doctor、产物边界。
   - `hosts.md`：宿主安装入口、配置位置与模型差异。

   （Single source of truth，去 Duplication；mattpocock）
7. **脚本已强制的规则，文字删掉。** 门禁、字段、哈希、时间先后由 `phase_gate.py`、`lifecycle.py`、`workspace.py`、`dispatch.py` 检查时，文档只写一句「以脚本输出为准」，保留脚本判断不了的部分（为什么、怎么取舍、预算）。文档复述脚本就是一份会过期的缓存。同一条规则第二次想写成文字时，改成脚本检查。（Environment as source of truth；mattpocock。Encode Lessons in Structure；pstack）
8. **逐句删 no-op 和沉积。** 每句问两件事：它是否改变模型的默认行为，它描述的事实今天是否仍成立。不改变行为的整句删掉，过时的事实改掉或改成由脚本判定（如写死的“九个 SKILL.md”改为由 `check_skill_docs.py` 判定）。（No-op、Relevance 与 Sediment；mattpocock）
9. **先删后加。** 去重时直接删重复段落，不在原处留摘要；需要时加一个锚点链接。（Subtract Before You Add；pstack）
10. **动结构前先验证前提。** 计划把文件或职责搬到别处时，先查调用关系。例：`prune_runs.py` 操作的是 workspace.py 管理的状态根，ensure-run 通过 `auto_prune` 调用它，搬到 argus 会制造跨 Skill 依赖，所以留在原处。

## 流程

1. **度量。** 中文长段落一段一行，行数会失真，用字符数和否定句数：

   ```sh
   wc -m skills/<skill>/SKILL.md skills/<skill>/references/*.md
   python3 -B scripts/check_skill_docs.py   # 否定句统计已排除“不可用/不可执行”
   ```

2. **找重复。** 对照第 6 条的分工，把越界内容删回所属文件。
3. **对照脚本。** 逐条核对文档规则是否已由脚本检查，已检查的删掉。
4. **改写。** 目标先行、编号步骤、正向表述，逐句过第 8 条；保留所有被引用的锚点（先 `grep -rn "<文件>.md#" skills` 列出）。
5. **验证。**
   - 四组测试：`skills/setup-argus/tests`、`skills/argus/tests`、`skills/bug-reporter/scripts`、`scripts`，均用 `python3 -B -m unittest discover -p 'test_*.py'`。
   - `python3 -B scripts/check_skill_docs.py`：检查链接与锚点（含 `.py` 里写的 `skills/...md#锚点`，曾漏掉 `next_step.py` 的失效锚点）、description 触发句、第一个步骤前的强制「先读」，并列出否定句最多的文件。BLOCKED 时按输出修复。
   - `python3 -B scripts/check_kept_terms.py . <改前提交>`：列出改前出现、现在全仓库 md/py/json 都找不到的标识。逐个确认是措辞变化，或已由脚本、测试承载；真丢了的补回。这是“精简不损失质量”的护栏。
   - 清理：`find . -name __pycache__ -not -path './.git/*' -exec rm -rf {} +`。
6. **汇报。** 给出改前改后的字符数和否定句数，以及 check_kept_terms 的核对结论，未达标的目标如实说明原因。

## 已知差距

- 测试和链接检查只证明没改坏，不证明 Agent 更省力。判断效果要用同一个 setup 任务分别跑旧版 `7424181` 和新版，对比读取文件数、提问轮数和是否到 READY。
- Leading words（引导词，mattpocock）还没系统用上：用一个模型已熟悉的词代替反复出现的整句解释。下一轮改写时找重复三次以上的同义描述试用。
