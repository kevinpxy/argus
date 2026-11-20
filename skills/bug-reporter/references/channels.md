# Bug 表格创建、写入与权限回退

## 选择与配置

内部配置用 provider/method 两个字段，用户看到的是平台名。setup 的常规在线入口用真实选择控件提供“飞书表格 / 企业微信表格”，分别生成 provider=feishu/wecom、method=cli；新建/复用/导入、名称/链接、汇总与附件也按 [设置问答](../../setup-argus/references/interaction.md) 用选择控件收集。已有明确选择、用户主动要求或权限回退时，下表其他已验证通道照常可用。

- delivery.mode：online（在线）、local（本地正式表格）、both（两者）。已有选择沿用；首次推荐已验证可用的在线通道，没有在线能力时推荐本地，平台 CLI 不是前提。
- bugPublisher.tableAction：create（新建）、existing（现有）、import（生成文件供导入）。收集空间、功能名称或现有表链接，字段 ID 由 Agent 读结构获得。
- bugPublisher.provider/method 分开选择。provider 可为 wecom、feishu 或其他平台标识；method 为 auto/mcp/api/cli/browser/webhook。本地模式用 provider=local、method=local。
- delivery.onFailure：ask（默认）、local（已接受无权限时本地交付并保留待同步）、stop（停止发布保留证据）。权限错误时身份、目标和授权范围保持不变。

设置只存本机私有配置。一次性回退在 manifest/publication 记录 requestedDelivery、acceptedDelivery、reason 与用户选择，冻结配置不变。both 要两边都验证；只完成本地时单列在线未完成，除非用户改为本地正式交付。

setup 阶段只按 [产物边界](../../setup-argus/references/full-setup.md#产物边界) 探测；建表、导入和发布都在测试后的发布阶段。

## 通道与证据

| 方式 | 能力与完成条件 |
| --- | --- |
| 连接器/MCP | 复用宿主已连接的新建表、字段、记录、附件能力；按实际工具 Schema 和身份验证，创建/写入后回读。有连接器不等于支持全部动作 |
| 官方 API/SDK | 使用获授权接口，核实当前协议、密钥引用、字段、结果和回读；URL 来自官方文档 |
| 已安装 CLI | 核对来源、版本、help、身份和结构化输出；缺 CLI 时用其他方式 |
| 登录态浏览器 | 当前用户有网页权限时创建/编辑/导入，保存后重新读取单元格/记录和链接；本人也无权限则停止 |
| 表格 Webhook/自动化 | 实际绑定“写表记录”动作，有字段映射、目标和可验证落表回执；接受请求或机器人消息成功不算表格写入 |
| 本地 CSV | 配套脚本维护累计 Bug 表和运行汇总，见 [本地 CSV 脚本](#本地-csv-脚本) |
| 本地 Excel | 宿主有表格工具时创建/维护 .xlsx，按对应 skill 验证内容与布局；不可用则如实提供 CSV，扩展名与真实格式一致 |

auto 只在已验证能力中选路由，各宿主预装的适配器不同。优先复用足够完成任务的连接器；其他方式分别标可用、待配置或不支持。

企微场景若有 wecomcli-shared、wecomcli-smartsheet 等技能，按其实际指引检查身份和写入回退。应用 API/CLI 权限不足不等于网页用户无权限；替代通道仍需真实目标权限。

## 新建、复用、导入

**Bug 明细**列头及顺序固定为：序号、模块、标题描述、操作步骤、证据（截图）、期望、实际结果、优先级。

- 序号按表内新增顺序显示 01、02，重复缺陷保留原序号；内部 Bug ID 和指纹继续用于追溯。
- 标题简洁描述问题；操作步骤分行，包含复现所需前置条件。证据列只放可打开的截图附件或图片链接，XML、日志等留在内部证据。
- 优先级用单选下拉 P0、P1、P2、P3，复用现有表时保留其已确认的选项和人工选择。
- 列宽适度固定，长内容自动换行，行高随内容调整，保存后检查实际展示。
- 新建表格或工作簿命名 `YYYYMMDD-功能名称`，功能名称取本次测试范围的简短名称。指纹、运行/用例关联、环境和状态放内部记录或测试汇总。

**测试汇总**列头及顺序固定为：测试功能概述、用例数、覆盖率、通过率、测试bug数、未执行或失败的用例、执行人、执行时间。每个 run 一行，runId、门禁和完整 JSON 事实留在内部回执。

- 功能概述写本次测试的功能、范围及 full/partial，只写业务测试。
- 用例数是本次范围内计划执行的唯一用例数。一个用例在所有必需矩阵上都有最终 passed/failed 才算已执行，全部 passed 才算通过；重试不重复计数。
- 覆盖率显示“已执行用例数 / 用例数 (百分比)”，通过率显示“通过用例数 / 已执行用例数 (百分比)”，如 `9 / 10 (90%)`；分母为 0 时显示 `0 / 0 (N/A)`。
- 测试bug数是本次运行确认的唯一产品缺陷数，按指纹去重，只计本 run，没有写 0。
- 未执行或失败的用例列出所有未通过用例 ID 及状态（flaky、error、blocked、skipped、cancelled 等），没有写“无”。
- 字段类型：用例数和测试bug数为整数列，两项比率为文本列，未执行或失败的用例为多行文本列，执行人为平台单人选择器（本次实际执行身份），执行时间为日期时间列（本次运行完成时间）。

create：确认平台、授权空间和功能名称，按上述列头、顺序及字段类型创建 Bug 明细/测试汇总两表；保存真实链接，首条写入后读回列头、顺序、字段类型、选项、比率数值与内容。

existing：读结构并匹配列/枚举/附件，保留人工状态与现有数据；按授权调整展示列及顺序。缺列或类型不符时先核对现有数据再调整或询问，表数据和字段类型都保持可追溯。

import：先生成 CSV/Excel。可用浏览器且有权限时完成导入并核对；否则交付文件并标 IMPORT_PENDING。有远端记录/链接并读回才算在线完成。

## 无权限或能力不可用

区分未登录/认证失效、通道应用权限不足、目标无写权限、工具不支持、临时故障。权限错误直接进入下面的选择，业务数据只发往已授权目标。

默认用阻塞问答提供“本地正式交付”“换可用在线方式”“停止发布”；已选 onFailure=local 时直接保存本地。问答按 [阻塞问答规范](../../setup-argus/references/interaction.md) 立即暂停整个发布/测试流程，等用户回答后再切换通道；所有适用结构化工具都不可用时，在最终消息保留选项并结束本轮。切换后保留失败原因、来源目标和待同步数据。

本地完成时在线仍为 NOT_CONFIRMED/pending。用户继续要求 online/both 时任务部分完成；用户接受本地正式交付时本地可完成，补同步单列。后续只恢复发布、按指纹查询，业务测试和已有行保持不变。

## 本地 CSV 脚本

由 Agent 按本 run 事实生成私有输入 JSON，日期与功能名称取本 run 冻结值：

```sh
python3 <本Skill>/scripts/local_table.py --run-config <runConfigPath> --input <私有输入.json> --delivery-date <YYYYMMDD> --feature-name <功能名称>
```

输入含 schemaVersion=1、runId、bugs（共享 Bug 契约数组，零缺陷传空数组）、summary。summary 保留 status、scope、coverage、p0、counts、cleanup、limitations，并提供 featureOverview、caseCount、executedCount、passedCount、incompleteCases（每项含 caseId、status）、executor、executedAt（带时区的 ISO 时间）。三个计数来自冻结用例与最终运行结果。计数关系、表头、去重、锁、BOM、公式注入防护和读回由脚本检查，报错时按信息修正输入；表头被改动时脚本保留原表并报告，迁移另行核对数据。

- 累计数据在本机项目目录 tables/bugs.csv、tables/runs.csv，私有索引在同目录 bugs.meta.json、runs.meta.json。跨 run 同指纹更新原行，保留原编号、创建时间和人工优先级。
- 本次交付副本是 `delivery/YYYYMMDD-功能名称-Bug列表.csv` 和 `delivery/YYYYMMDD-功能名称-测试汇总表.csv`，路径取回执的 bugDelivery 和 summaryDelivery，只含本 run 数据。报告交付副本路径，累计表只作历史。
- 两个表之间中断时幂等重跑即可恢复。脚本输出哈希和行数，并写本 run 的 local-publish.json，与远端回执分开。退出 0 为 CSV 读回完成（CSV_READY），2 为阻断。
- CSV 只是数据源。按表格工具生成并验证带优先级单选下拉、固定列宽和自动换行的 Excel 工作簿，之后才记 LOCAL_COMPLETED；doctor 的 LOCAL_NOT_VERIFIED 只表示未验证。用户编辑过的 .xlsx 保留原样，按可用工具维护。
- 脚本接受 local/both 或 onFailure=local。用户本次同意一次性回退后才加 --fallback-approved，并在 manifest 记录选择。

本地路径不是共享 URL。跨人共享另选导入/上传/在线通道并验权。
