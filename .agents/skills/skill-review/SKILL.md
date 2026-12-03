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

## 2. 逐条对齐原则并修复

读 `git diff <base>`，按原则 1~10 逐条找出不对齐的句子或规则，按该原则写明的做法当场改掉，例如：

| 发现 | 修复 |
| --- | --- |
| 脚本输出的「新增否定句」 | 改成正向表述；安全底线保留否定并配上正向目标（原则 5） |
| 同一内容在两处出现 | 删回所属文件，另一处留链接（原则 6、9） |
| 文字复述脚本已检查的规则 | 删掉，只留「以脚本为准」和取舍理由；同一规则第二次写成文字时改成脚本检查并补测试（原则 7） |
| 不改变模型行为或已过时的句子 | 删掉或改成当前事实（原则 8） |

字符净增时，确认新增内容都是脚本判断不了的取舍，其余按上表压缩。

完成条件：原则 1~10 都是「符合」或「不适用」并附理由；本步有修改就回到第 1 步重跑。

## 3. 汇报

| 项 | 内容 |
| --- | --- |
| 修复 | 每处修复：文件与位置、对应原则、改法 |
| 检查 | 最后一轮第 1 步每项的 PASS/FAIL |
| 度量 | 每个改动文档的字符数、否定句数（改前 → 改后） |
| 遗留 | 无法在本次范围内对齐的项及原因（如需要改变 Skill 行为，待用户决定） |
