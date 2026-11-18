# 形式化验证路由

在场景基线冻结前检查每组 AC 与其候选场景，包括尚未形成场景的状态规则，缺陷回归和恢复时重新核对涉及的状态、源码和输入指纹。此路由与 web/mobile/API 路由并行适用，不替换平台选择。

1. 用户明确指定形式化检查时记为 `direct` 并引用原指令。用户明确排除时记为 `excluded` 并记录排除依据与风险。
2. 已有证据明确涉及共享状态交错、重复副作用或跨步骤状态约束时直接选中，保存确定性依据；纯静态展示、单次无状态字段校验不需要 TLA+，保留常规边界测试。单纯算术、解析或内存安全问题使用真实代码的属性测试或适用验证器，不强制建状态模型。

   **2a. 固定顺序。** 先检查第 2 条。证据明确命中并发主体对共享状态的操作、重试、重复提交、乱序或晚到事件、取消、崩溃恢复等任一交错行为时，直接选中，在 `cases/acs.json` 对应 AC 写 `formalRoute.selected=direct`，跳过 Jev。多个场景共用一个 AC 时，任一场景直接命中即可选中该 AC，各场景依据分别写入证据。明确不适用或已获准排除时写 `excluded`。只有未直接选中且无法明确排除的候选才进入第 3 条。
3. 对仍有语义歧义的候选，核对 AC 与来源证据后记录 `formalRoute.selected=jev`，按 [集中题目](questions.json) 的 `formal_verification` 批量询问。逐题绑定主体，先通过 `jev.py` 的 `build_request` 校验（脚本调用会自动校验）。每个 `state.subjects[实例ID].evidence` 必须有场景 ID（`scenarioId`）、AC（`acceptance`）、状态、操作及事件顺序（`stateAndOperations`）、并发主体及其操作（`concurrentActors`）、重复提交或重试次数与触发方式（`retriesAndDuplicates`）、乱序或晚到情形（`outOfOrderOrLateEvents`）、失败恢复路径（`failureRecovery`）和来源定位（`sourceRef`）。维度不适用时写明证据。缺任一项、操作语义未知或证据不足时，回到第 2 条核对或补证据，未解决则保持 needs_clarification/BLOCKED。独立场景可使用不同实例 ID 合批，逐题保存 DecisionRecord。
4. 使用 questions.json 的 noulYes/noulNo 阈值及 decisions.py：yes 调用 [Argus 形式化子技能](../../argus/skills/formal-verification/SKILL.md)，no 留证据并继续原流程，host-analysis 补充证据后重判。仍不确定记 needs_clarification 和 BLOCKED，不默认跳过。服务失败按 decision-router 保留 BLOCKED，不能当 no。
5. 路由完成后调用方记录 `manifest.gates.formalVerification` 的 status、reason 和 evidenceRef，未选中时 evidenceRef 指向适用性检查与排除记录。只要存在未决场景或所选检查未闭环就保持 BLOCKED，并按 [待确认事项契约](../../prd-to-cases/references/pending-items.md) 登记到 `cases/notes.json`。所有候选都有明确不适用或排除依据时为 N/A。选择后的完成条件由子技能定义。预算不足、工具缺失不能改为 N/A。原验收范围内义务被排除时保留原分母缺口，结论标 partial。

每条 `formalRoute.basis` 至少 20 字符。证据直接命中时引用文件与行号或明确的 PRD 条款，询问 Jev 说明直接证据为何不足，排除写明依据。可用 `evidenceRef` 指向完整记录。

## 路由证据

在 `evidence/formal-routing.md` 按 AC 与场景记录 route / outcome：

- `direct-selected / model-checked`：写模型路径、检查结果和反例（无反例时明确写出）。
- `direct-selected / not-executed`：写应做的检查、本轮未执行的实际原因和受影响范围。
- `excluded / <依据>`：写具体排除依据及风险。

经 Jev 的场景引用 DecisionRecord 与阈值裁定。Jev 选中后也用 `model-checked` 或 `not-executed` 记录检查结果。只有实际收到不确定的语义裁定才记录判定不确定；缺证据或请求失败写实际原因。未运行模型检查时明确记录未执行及原因。

题目、阈值和版本只维护在 questions.json。路由判断不证明性质成立，不产生用例 passed，也不解除人工评审门禁。
