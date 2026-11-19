# 待确认事项

先查冻结需求和适用的业务规则，再核对源码、配置、接口契约或既有测试。适用证据已给出一致预期时，记录证据并更新用例。实现现状只作为行为证据，业务规则冲突或缺少权威依据时保留待确认。

本轮范围内会影响验收判定、或尚无法排除这种影响的问题，均进入「待确认事项」。风险用于排序。已有证据表明不影响验收时，可以记录临时假设及依据。**同一业务决策主题必须合并为一条**（将相关的多个 `questions.json` 问题编号或 `decision-table.json#/rows/*` 行号汇总写进同一条目的 `sourceRefs`），严禁为每个矩阵格或每个相近段落拆出重复的待确认行。**待确认事项与用例正文的职责分工**：
- **正文保持可执行**：用例正文必须基于当前基线工作假设（Working Assumption）给出具体、可判定的预期结果，严禁在正文预期中写「待确认：……」「确认前不采用……」「不以……作通过条件」等逃避判定的元文字。
- **争议沉淀至待确认**：将规则冲突或待拍板分歧、已查证据与具体备选方案（如方案 A vs 方案 B）提炼为待确认事项，并在 `action` 中写清：“当前用例暂按方案 A 编写验收；若产品裁定选方案 B，只需同步调整对应组用例的预期结果为 B”。
- **聚焦核心业务决策**：待确认事项面向业务产品与测试人员评审，应收敛提炼为 3~8 条核心业务分歧；非阻断验收的常规工程边界细节应沉淀为 `assumption` 或 `resolved_by_code`（留存在内部 `cases.md` 附录），不得以几十条技术设问淹没核心业务评审项。同一业务分歧下的正交维度组合不得在正文展开为多条标题/预期雷同的“冲突伪用例”。

对决策表 `check` 输出的每项 `pendingReview`，在 `cases/notes.json` 用 `sourceRefs` 保留其 `sourceRef`，评审表转写时沿用该引用和待确认处置。先交付评审材料。相关预期经权威规则或真实业务确认后更新决策表、断言和评审材料，再完成冻结与审批。仅执行已授权子集时使用明确限定范围的基线，并保留原范围缺口，报告为 `partial`。

仅由待确认组合造成的覆盖率差额，在出表时保留为提示，确认预期后再核对阈值。评审材料沿用实际覆盖率和原始分母。

每条保留业务疑问、已查证据或检索结果，以及不同结论如何影响用例。证据可复用共享来源或材料引用，不要求重复行号清单，也不要求分类、固定字段组合或字数。

最小示例：

```json
{"question":"任务转派后再次提交的待办归谁？", "evidence":"已查既有规则文档，未规定转派后再次提交的归属", "impact":"决定再次提交后任务归属断言"}
```

现有 `sourceRefs`、`searchedRefs`、`evidenceRef` 可继续作为证据；`action`、`conclusion`、`basis`、`impactCaseIds` 可继续说明影响。`disposition` 决定是否展示在 Excel「待确认事项」工作表：
- `needs_confirmation`、`decision`、`unknown`（或缺省）会进入 Excel「待确认事项」工作表。凡是需要产品/需求方确认或拍板、存在规则冲突、缺失引用原型/来源，或不同结论会改变用例预期的事项，**必须**使用这三类处置（即使本轮用例先按临时口径编写，也属于待确认而非 `assumption`）。
- `resolved_by_code` 与 `assumption` **不会进入 Excel「待确认事项」工作表**，仅写入内部 `cases.md` 附录。仅在已有证据表明不影响验收时使用 `assumption`；标有 `affectsAcceptance: true`、`blocking: true`，或存在 `manifest.inputs.missing` 且待确认表为空时，门禁将直接阻断。

`notes_check.py` 核对内容非空与可选用例引用存在，并强制校验三类输入闭环：① `cases/source-collection/*/questions.json` 中提取的**文档内部冲突、留白与缺失附件/原型**；② `cases/impact-analysis.json` 中**未闭合的跨模块探索交接项**（只要未显式标记 `status: "closed"|"resolved"` 且未被 `cases/exploration/plan.json` 真实探索任务消费，即便 `receiver` 写了目标模块名，也必须进入待确认事项）；③ `cases/exploration/subtypes.json` 中**未附 `reviewer`+`approvalRef` 签署的 `out_of_scope` 存量枚举**（必须在 `cases/notes.json` 以 `subtypes.json:<parent>` 或对应 `handoffId` 露面接受人工评审，防止静默排除）。前两类与未签署排除项均须在 `cases/notes.json` 中留痕处置（其中规则冲突、缺件与未定跨模块范围必须用 `needs_confirmation` / `decision` / `unknown` 进入 Excel「待确认事项」工作表）。**严禁把“生产基线 `main` 尚未实现本期新需求”或“旧代码实现不同于新 PRD”写入待确认事项**，避免用过时的存量代码反过来质疑已明确的 PRD 规则。明确结论应同步更新相关用例；语义正确性由来源复核及人工评审确认。

形式化验证为 `BLOCKED` 时，在 `cases/notes.json` 登记未决事项。填写 `disposition: needs_confirmation` 或 `unknown`，在 `sourceRefs` 中引用 `evidence/formal-routing.md`，写清实际阻塞原因和受影响的用例范围。`category` 用受影响的业务模块或环节命名。按 [评审表固定提示词](review-table.md#固定提示词原样派发) 转写评审文案，渲染后在「待确认事项」工作表核对。
