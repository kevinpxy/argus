# Bug 表格创建、写入与权限回退

## 选择与配置

内部配置用 provider/method 两个字段，用户看到的是平台名。setup 的常规在线入口用真实选择控件提供“飞书表格 / 企业微信表格”，分别生成 provider=feishu/wecom、method=cli；新建/复用/导入、名称/链接、汇总与附件也按 [设置问答](../../setup-argus/references/interaction.md) 用选择控件收集。已有明确选择、用户主动要求或权限回退时，下表其他已验证通道照常可用。

- delivery.mode：online（在线）、local（本地正式表格）、both（两者）。已有选择沿用；首次推荐已验证可用的在线通道，没有在线能力时推荐本地，平台 CLI 不是前提。
- bugPublisher.tableAction：create（新建）、existing（现有）、import（生成文件供导入）。收集空间、功能名称或现有表链接，字段 ID 由 Agent 读结构获得。
- bugPublisher.provider/method 分开选择。provider 可为 wecom、feishu 或其他平台标识；method 为 auto/mcp/api/cli/browser/webhook。本地模式用 provider=local、method=local。
- delivery.onFailure：ask（默认）、local（已接受无权限时本地交付并保留待同步）、stop（停止发布保留证据）。权限错误时身份、目标和授权范围保持不变。

项目设置保存在本机私有配置。本次运行的回退选择见[无权限或能力不可用](#无权限或能力不可用)。

setup 阶段只按 [产物边界](../../setup-argus/references/full-setup.md#产物边界) 探测；建表、导入和发布都在测试后的发布阶段。

## 通道与证据

| 方式 | 能力与完成条件 |
| --- | --- |
| 连接器/MCP | 复用宿主已连接的新建表、字段、记录、附件能力；按实际工具 Schema 和身份验证，创建/写入后回读。有连接器不等于支持全部动作 |
| 官方 API/SDK | 使用获授权接口，核实当前协议、密钥引用、字段、结果和回读；URL 来自官方文档 |
| 已安装 CLI | 核对来源、版本、help、身份和结构化输出；缺 CLI 时用其他方式 |
| 登录态浏览器 | 当前用户有网页权限时创建/编辑/导入，保存后重新读取单元格/记录和链接；本人也无权限则停止 |
| 表格 Webhook/自动化 | 实际绑定“写表记录”动作，有字段映射、目标和可验证落表回执；接受请求或机器人消息成功不算表格写入 |
| 本地 CSV | 配套脚本维护累计 Bug 表和运行汇总，见 [本地交付脚本](#本地交付脚本) |
| 本地 Excel | 配套脚本使用 openpyxl 生成真实 .xlsx，含 Bug 列表与测试汇总两个工作表，并读回验证 |

auto 只在已验证能力中选路由，各宿主预装的适配器不同。优先复用足够完成任务的连接器；其他方式分别标可用、待配置或不支持。

企微场景若有 wecomcli-shared、wecomcli-smartsheet 等技能，按其实际指引检查身份和写入回退。应用 API/CLI 权限不足不等于网页用户无权限；替代通道仍需真实目标权限。

## 执行后的发布回执

本地交付由 `local_table.py` 写 `out/local-publish.json`。在线交付由执行写入的 Agent 保存以下材料，完成状态以 `phase_gate.py <runDir> --phase delivery` 为准。

- 在本 run 的 `out/publish.json` 记录 `schemaVersion=1`、`runId`、`status=ONLINE_COMPLETED`、去重后的 `bugCount`，以及 `bugTable` 和 `runTable`。每张表记录实际链接 `url`、读回文件在 run 内的相对路径 `readbackRef` 和文件的 SHA-256 `readbackHash`。
- 读回文件保存 `{runId, rows: [{recordId, values}]}`。从平台读取记录 ID 和字段值。对移动端主动观察确认的 Bug，在对应读回行的 `values` 外附上 `fingerprint`，将观察关联到实际记录。零缺陷的 Bug 表取空数组；汇总表取本次的一行，在行上标明 `runId`，在 `values` 中保留实际读回的整数「测试bug数」。

## 新建、复用、导入

**Bug 明细**列头及顺序固定为：优先级、模块、标题描述、操作步骤、证据（截图）、期望。

- 标题直接写出实际问题，实际结果、内部 Bug ID 和指纹留在内部记录用于追溯。操作步骤分行，包含复现所需前置条件。
- 证据列直接展示截图：在线表用附件或图片字段上传截图，读回确认单元格显示缩略图且点击可放大预览；本地 Excel 由脚本把截图嵌入单元格。无法嵌入的截图才写路径，XML、日志等留在内部证据。
- 优先级用单选下拉 P0、P1、P2、P3，复用现有表时保留其已确认的选项和人工选择。
- 列宽适度固定，长内容自动换行，行高随内容调整，保存后检查实际展示。
- 新建在线表格命名 `YYYYMMDD-功能名称`，功能名称取本次测试范围的简短名称。指纹、运行/用例关联、环境和状态放内部记录或测试汇总。

**测试汇总**列头及顺序固定为：测试功能概述、用例数、覆盖率、通过率、测试bug数、未执行或失败的用例、执行人、执行时间。每个 run 一行，runId、门禁和完整 JSON 事实留在内部回执。

- 功能概述用一句业务语言写本次测试的功能和范围，只写业务测试。范围不完整时用大白话说明哪些没测及原因，如「品牌查重（APP端）44 条用例，4 条因无法抓取网络请求未执行」；partial、用例标签、断言表达式等内部术语留在报告里。
- 用例数是本次范围内计划执行的唯一用例数。已执行数由脚本按未通过用例的状态校验（blocked、skipped、cancelled、error 不计）；所有必需矩阵都 passed 才算通过，重试不重复计数。
- 覆盖率显示“已执行用例数 / 用例数 (百分比)”，通过率显示“通过用例数 / 已执行用例数 (百分比)”，如 `9 / 10 (90%)`；分母为 0 时显示 `0 / 0 (N/A)`。
- 测试bug数是本次运行确认的唯一产品缺陷数，按指纹去重，只计本 run，没有写 0。
- 未执行或失败的用例列出所有未通过用例 ID、中文状态与具体业务原因（产品缺陷展示对应 Bug 标题描述，其余项把 runner 的 `blockedReason`/异常改写为具体缺失条件或失败现象，如 `TC-101（失败·产品缺陷：清空全部已选区域后选择栏显示「请选择」）`、`TC-102（失败·待复现：修正等待后重跑两次，接口 200 但画面仍为失败页）`、`TC-103（阻塞：热门品牌不少于 10 个且缺造数入口，不足 10 条场景待人工验证）`）；中文名与校验以 `scripts/local_table.py` 为准；没有写“无”。
- 字段类型：用例数和测试bug数为整数列，两项比率为文本列，未执行或失败的用例为多行文本列，执行人为平台单人选择器（本次实际执行身份），执行时间为日期时间列（本次运行完成时间）。

create：确认平台、授权空间和功能名称，按上述列头、顺序及字段类型创建 Bug 明细/测试汇总两表；保存真实链接，首条写入后读回列头、顺序、字段类型、选项、比率数值与内容。

existing：读结构并匹配列/枚举/附件，保留人工状态与现有数据；按授权调整展示列及顺序。缺列或类型不符时先核对现有数据再调整或询问，表数据和字段类型都保持可追溯。

import：先生成 CSV/Excel。可用浏览器且有权限时完成导入并核对；否则交付文件并标 IMPORT_PENDING。有远端记录/链接并读回才算在线完成。

## 无权限或能力不可用

区分未登录/认证失效、通道应用权限不足、目标无写权限、工具不支持、临时故障。权限错误直接进入下面的选择，业务数据只发往已授权目标。

默认用阻塞问答提供“本地正式交付”“换可用在线方式”“停止发布”；已选 onFailure=local 时直接保存本地。问答按 [阻塞问答规范](../../setup-argus/references/interaction.md) 立即暂停整个发布/测试流程，等用户回答后再切换通道；所有适用结构化工具都不可用时，在最终消息保留选项并结束本轮。本次转为本地交付时，在 `manifest.publication` 记录 `requestedDelivery`、`acceptedDelivery=local`、`reason`。需要用户选择时另存原始 `userChoice`，保留待同步数据。

本地完成时在线仍为 NOT_CONFIRMED/pending。用户继续要求 online/both 时任务部分完成；用户接受本地正式交付时本地可完成，补同步单列。后续只恢复发布、按指纹查询，业务测试和已有行保持不变。

## 本地交付脚本

由 Agent 按本 run 事实生成私有输入 JSON，日期与功能名称取本 run 冻结值：

```sh
python3 <本Skill>/scripts/local_table.py --run-config <runConfigPath> --input <私有输入.json> --delivery-date <YYYYMMDD> --feature-name <功能名称>
```

输入含 schemaVersion=1、runId、bugs（共享 Bug 契约数组，零缺陷传空数组）、summary。summary 保留 status、scope、coverage、p0、counts、cleanup、limitations，并提供 featureOverview、caseCount、executedCount、passedCount、incompleteCases（每项含 caseId、status；failed 另含 attribution=product/environment/data/unknown，product 带本 run 关联该用例的 bugId，其余项带 reason）、executor、executedAt（带时区的 ISO 时间）。三个计数来自冻结用例与最终运行结果。计数关系、表头、去重、锁、BOM、公式注入防护和读回由脚本检查，报错时按信息修正输入；表头被改动时脚本保留原表并报告，迁移另行核对数据。

- 累计数据在本机项目目录 tables/bugs.csv、tables/runs.csv，私有索引在同目录 bugs.meta.json、runs.meta.json。跨 run 同指纹更新原行，保留创建时间和人工优先级。
- 按 `bugPublisher.localFormat` 交付一种格式。CSV 的 Bug 明细和汇总各一份；Excel 使用 openpyxl，两个工作表在同一份工作簿。本地文件按[报告命名规则](../../argus/references/report.md#命名)命名。交付路径取 `out/local-publish.json` 的 `bugDelivery` 和 `summaryDelivery`，均相对 run 目录。
- 中断后用原输入重试。已有工作簿如有人工修改，保留原件并核对。脚本返回 `LOCAL_COMPLETED` 表示所选本地格式已读回；doctor 的 `LOCAL_NOT_VERIFIED` 表示尚待验证。
- 复用本 run 的格式。历史 run 回退本地且仍缺格式时，记录用户单选结果到 `manifest.publication.localFormat`。仅在用户已接受本次回退时传 `--fallback-approved`。

本地路径不是共享 URL。跨人共享另选导入/上传/在线通道并验权。
