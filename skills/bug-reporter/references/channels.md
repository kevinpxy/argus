# Bug 本地表格

Bug 明细与测试汇总只交付到本地 CSV 或 Excel（默认 xlsx），由 `scripts/local_table.py` 生成并读回，不依赖 CLI、云端权限或网络。

## 表格列

**Bug 明细**列头及顺序固定为：优先级、模块、标题描述、操作步骤、证据（截图）、期望。

- 标题直接写出实际问题，实际结果、内部 Bug ID 和指纹留在内部记录用于追溯。操作步骤分行，包含复现所需前置条件。
- 证据列直接展示截图：Excel 由脚本把截图嵌入单元格。无法嵌入的截图才写路径，XML、日志等留在内部证据。
- 优先级用单选下拉 P0、P1、P2、P3，保留已有的人工选择。
- 列宽适度固定，长内容自动换行，行高随内容调整，保存后检查实际展示。
- 指纹、运行/用例关联、环境和状态放内部记录或测试汇总。

**测试汇总**列头及顺序固定为：测试功能概述、用例数、覆盖率、通过率、测试bug数、未执行或失败的用例、执行人、执行时间。每个 run 一行，runId、门禁和完整 JSON 事实留在内部回执。

- 功能概述用一句业务语言写本次测试的功能和范围，只写业务测试。范围不完整时用大白话说明哪些没测及原因，如「品牌查重（APP端）44 条用例，4 条因无法抓取网络请求未执行」；partial、用例标签、断言表达式等内部术语留在报告里。
- 用例数是本次范围内计划执行的唯一用例数。已执行数由脚本按未通过用例的状态校验（blocked、skipped、cancelled、error 不计）；所有必需矩阵都 passed 才算通过，重试不重复计数。
- 覆盖率显示“已执行用例数 / 用例数 (百分比)”，通过率显示“通过用例数 / 已执行用例数 (百分比)”，如 `9 / 10 (90%)`；分母为 0 时显示 `0 / 0 (N/A)`。
- 测试bug数是本次运行确认的唯一产品缺陷数，按指纹去重，只计本 run，没有写 0。
- 未执行或失败的用例列出所有未通过用例 ID、中文状态与具体业务原因（产品缺陷展示对应 Bug 标题描述，其余项把 runner 的 `blockedReason`/异常改写为具体缺失条件或失败现象，如 `TC-101（失败·产品缺陷：清空全部已选区域后选择栏显示「请选择」）`、`TC-102（失败·待复现：修正等待后重跑两次，接口 200 但画面仍为失败页）`、`TC-103（阻塞：热门品牌不少于 10 个且缺造数入口，不足 10 条场景待人工验证）`）；中文名与校验以 `scripts/local_table.py` 为准；没有写“无”。
- 字段类型：用例数和测试bug数为整数列，两项比率为文本列，未执行或失败的用例为多行文本列，执行人为本次实际执行身份，执行时间为本次运行完成时间。

## 本地交付脚本

由 Agent 按本 run 事实生成私有输入 JSON，日期与功能名称取本 run 冻结值：

```sh
python3 <本Skill>/scripts/local_table.py --run-config <runConfigPath> --input <私有输入.json> --delivery-date <YYYYMMDD> --feature-name <功能名称>
```

输入含 schemaVersion=1、runId、bugs（共享 Bug 契约数组，零缺陷传空数组）、summary。summary 保留 status、scope、coverage、p0、counts、cleanup、limitations，并提供 featureOverview、caseCount、executedCount、passedCount、incompleteCases（每项含 caseId、status；failed 另含 attribution=product/environment/data/unknown，product 带本 run 关联该用例的 bugId，其余项带 reason）、executor、executedAt（带时区的 ISO 时间）。三个计数来自冻结用例与最终运行结果。计数关系、表头、去重、锁、BOM、公式注入防护和读回由脚本检查，报错时按信息修正输入；表头被改动时脚本保留原表并报告，迁移另行核对数据。

- 累计数据在本机项目目录 tables/bugs.csv、tables/runs.csv，私有索引在同目录 bugs.meta.json、runs.meta.json。跨 run 同指纹更新原行，保留创建时间和人工优先级。
- 交付一种格式：旧 run 冻结了 `bugPublisher.localFormat` 时沿用，否则取 `--local-format`，默认 xlsx。CSV 的 Bug 明细和汇总各一份；Excel 使用 openpyxl，两个工作表在同一份工作簿。本地文件按[报告命名规则](../../argus/references/report.md#命名)命名。交付路径取 `out/local-publish.json` 的 `bugDelivery` 和 `summaryDelivery`，均相对 run 目录。
- 中断后用原输入重试。已有工作簿如有人工修改，保留原件并核对。脚本返回 `LOCAL_COMPLETED` 表示所选本地格式已读回；doctor 的 `LOCAL_NOT_VERIFIED` 表示尚待验证。

本地路径不是共享 URL，跨人共享时由用户自行上传。
