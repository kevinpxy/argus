---
name: skill-review
description: Brings edits to this repo's SKILL.md, references and gate scripts into line with lessons.md by running every required check and fixing each failure and principle violation in place, then reports what was fixed. Use when a Skill doc or gate script in argus has just been changed, or before committing such a change.
metadata:
  internal: true
---

# Skill 改动对齐

目标：本次改动在交付前已经符合 [lessons.md 原则](../../../lessons.md#原则)，检查全部通过。发现问题就直接修，汇报只记录修了什么和为什么剩下。

修复范围限于本次 diff 涉及的内容，只调整表述、位置和承载方式，Skill 的行为结论保持不变；把文字规则改成脚本检查时同时补测试。

## 1. 跑检查并修到通过

```bash
python3 -B .agents/skills/skill-review/scripts/review.py [--base <提交>]
```

`--base` 默认 `HEAD`，对齐未提交的改动；对齐整条分支时传 `$(git merge-base HEAD main)`。检查项以脚本输出为准，失败项按输出直接修：门禁报错改链接、锚点或 description；测试失败修代码或文档；「标识保留」列出的标识，措辞变化或已由脚本、测试承载的记下结论，真丢了的补回。

完成条件：输出 `ALL PASSED`，且每个列出的标识都有结论。

## 2. 独立子 Agent 逐条对齐原则并修复

派全新的只读子 Agent（如 `research`），输入 [lessons.md](../../../lessons.md#原则)、相对 `<base>` 变动及新增的 `.md` 文档（`git diff <base> -- '*.md'` 与未跟踪 `.md`）以及第 1 步输出的 `REVIEW_NEEDED` 清单，按原则 1~10 逐条输出违规项（文件、行号、原则、问题与改法）。主 Agent 逐条当场修复全部违规项与 `REVIEW_NEEDED` 信号。

宿主无法派发子 Agent 时，在汇报「遗留」注明原因并由主 Agent 逐条通读改动完成审查。

完成条件：原则 1~10 均有「符合」或「不适用」结论；本步有修改就回到第 1 步重跑。

## 3. 汇报

交付回复须包含下表：

| 项 | 内容 |
| --- | --- |
| 修复 | 每处修复：文件与位置、对应原则、改法 |
| 检查 | 最后一轮第 1 步每项的 PASS/FAIL |
| 度量 | 每个改动文档的字符数、否定句数（改前 → 改后） |
| 遗留 | 无法在本次范围内对齐的项及原因（如需要改变 Skill 行为，待用户决定） |
