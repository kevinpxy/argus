# 规范化与并行提取

先冻结可复核来源，再规范化并按章节或业务主题分片。格式转换不需要逐行人工编写来源清单；一个大文档同样可以产生多个独立任务。

## 1. 规范化和分片

先用 `source_inputs.py select --config <来源选择.json> --run <runDir>` 冻结来源选择。配置中的路径相对 runDir，绝对路径也可用：

```json
{
  "authoritativeSourceId": "PRD-PDF",
  "authorityEvidenceRef": "evidence/input-authority.md",
  "sources": [
    {"sourceId": "PRD-PDF", "path": "cases/sources/prd.pdf"},
    {"sourceId": "SUPPLEMENT-MD", "path": "cases/sources/supplement.md"}
  ]
}
```

只有用户或已有冻结配置明确确认 PDF 为权威来源时才填 `authoritativeSourceId`，确认依据保存在 `authorityEvidenceRef` 指向的本 run 非空文件中。不凭扩展名推定权威。未确认时省略这两个字段，全部登记来源仍为必需。工具冻结 `cases/source-selection.json`，绑定选中来源的实际字节指纹。

只为 `status=required` 的来源运行 prepare 和创建提取队列。确认权威 PDF 后，其他来源登记 `not_required`，不转换、不派发、不等待；主来源全文核验通过后立即进入影响分析。PDF 有实际缺口时，在选择配置中加 `supplementSourceIds` 和具体 `gapReason`，只补缺口所需来源。输入选择一旦冻结不能覆盖；后续发现需扩大来源范围时按输入变化创建新 run 并复用已核验的主来源快照。

每个选中来源执行一次：

```text
python3 <本技能>/scripts/source_inputs.py prepare --input <冻结来源> --source-id <ID> --out-dir <runDir>/cases/source-collection/<ID> [--slots <有效槽位 C>]
```

支持 PDF（现有 pdftotext）、DOCX、Markdown/TXT、CSV/TSV、XLSX（现有 openpyxl）。在线连接器可提供 `[{"text":"原文", "locator":{"page":1,"block":"原块标识"}}]` JSON。PDF 保留页/行，Word 保留段落或表/行，表格保留工作表/行，文本保留原行号；规范化文件另有可读回的精确行段。原始来源哈希绑定原始字节，转换文本另有 normalizedHash，不以转换哈希替代来源哈希。

工具生成 `normalized.txt`、`plan.json` 和 `packets/<taskId>.json`；来源块自动编号，按 Markdown 标题和体量切分（默认每片约 12000 字符，可用 `--max-chars` 调整）。**短文档（总字符数 ≤ 12000）请保持默认 `--max-chars 12000` 单片抽取，不要人为调小 `--max-chars` 强拆多片**，避免增加无谓的子 Agent 冷启动与同步耗时。单个原始内容块保持完整；过大的连接器块或复杂表格先用专门读取能力拆成保留定位的块，再准备任务。DOCX 页眉、页脚、批注和附件等适用内容需另行采集为来源；正文转换不代表附件已完整。扫描 PDF 空页直接阻断，混合扫描、合并单元格和转换丢失须由采集者抽查并补齐，不能用文本非空代替完整性核验。

## 2. 动态派发

按统一调度契约，将 `plan.json` 转成来源提取队列；以独立就绪任务数、宿主实际可用 Agent 槽位和冻结预算确定并发，不设单一来源串行或固定 worker 数。输入和探索共享宿主总槽位；至少两个独立任务且资源允许时并行，只有一个就绪任务时单 Agent。每个任务独占自己的 `results/<taskId>.json`，完成即核验回收并补位，不等待整批。

packet 附相邻块及相关表头作为边界上下文；context 不属于本片处置范围，截短上下文不能用来批准规则，信息不足写 questions 由协调者补证。先用共享队列准备并领取，命令中的槽位与预算取实际值：

```text
python3 <argus>/scripts/scheduler.py <队列plan> <队列state> prepare --leases <机器级registry> --source <来源目录>/plan.json --run-id <runId> [--concurrency <execution.generationConcurrency，未配置则省略>] [--host-slots <setup agentSlots.value，null 则省略>]
```

宿主按统一调度的 claim/finish 启动和回收真实子 Agent。每片返回后运行 `source_inputs.py check --out-dir <来源目录> --run <runDir> --task <taskId>`，通过后 finish 并补位，全部完成后运行 merge。多个来源使用独立队列目录且合计不超宿主槽位。输入阶段外层 start/end 覆盖转换与最终合并；队列记录的领取区间另存，避免以 worker 区间替代完整输入耗时。

worker 只读取本片 packet，按 `resultContract` 为每个 blockId 填写 disposition、reason，以及 rules、conditions、exceptions、questions 字符串数组。标题和背景也必须处置，可记 not_applicable 并说明依据；covered 必须有规则。`questions` 仅用于记录**阻断业务验收的规则歧义、正文内部矛盾、或缺失引用附件/原型**；不得将超时降级、字段长度、空白字符、历史数据兼容、默认焦点等常规工程实现细节编造进 `questions`。关联章节仅凭本片不能确定时写明疑问所在章节，由协调者在合并阶段对照全文消解并按业务主题去重汇总。回执带真实 taskId、sourceHash、normalizedHash、planHash，写入计划分配的 result 路径。

## 3. 合并与来源回溯

```text
python3 <本技能>/scripts/source_inputs.py merge --out-dir <runDir>/cases/source-collection/<ID> --run <runDir>
```

工具拒绝未选中来源、缺片、重复/越界块、空处置理由及过期输入指纹，精确核对全部非空内容块都有处置。输出 `units.json`、`extraction.json` 和 `questions.json`（汇总各来源片提取的 `questions` 及来源行号）。下游协调者先在 `cases/notes.json` 中**按同一业务决策主题合并同义/同类疑问（将多个 `questionId` 合并填入同一条的 `sourceRefs`）**，确属已在其他分片/基线明确或不影响验收的工程细节标为 `resolved_by_code`/`assumption`，禁止不经消解把全部原始提问一对一照搬进 Excel「待确认事项」；READY_FOR_REVIEW 只表示结构、全文块覆盖及引用可定位，不代表业务义务已批准。协调者按原文检查边界、合并等价义务并保留全部引用，给 units 的 obligationIds 补上最终义务映射；冲突、未知和无法读取的适用内容保持可见。

来源中已有 AC 时关联原 AC；没有 AC 时来源条款直接形成测试义务，输入阶段不强制生成 AC 编号。现有基线需要的 RequirementAC 在义务核对后统一派生并绑定原文，供后续 AC→场景→用例校验；不把无 AC 文档退回手写 AC 表行绑定。`assemble_baseline.py rows/ac` 仅用于已有表行绑定的快捷路径，通用文档沿用上述候选和现有基线 schema 装配。最终仍通过原有来源覆盖、影响分析和人工用例评审门禁。
