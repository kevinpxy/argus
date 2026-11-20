# 形式化验证按需触发准则

用例按 prd-to-cases 从 PRD 规则直接写；**形式化验证（TLA+ / TLC）是按需工具，不是每条规则的必经步骤**。

## 1. 什么时候不用（默认路径）

- PRD 与已读源码已经能说明“怎么测、预期是什么”（包括常规表单校验、权限、单接口幂等/防重、明确状态流转），直接写用例，不创建空壳 `formal-routing.md`，不逐条在 `acs.json` 写 `formalRoute`，也不调用 Jev 判定是否建模。
- 仅在未启用形式化验证时，无需写入虚假的 `manifest.gates.formalVerification = N/A` 占位文件；`phase_gate.py --phase design` 会直接放行。

## 2. 什么时候按需启用（触发条件）

仅当满足下列任一条件时，调用 [Argus 形式化子技能](../../argus/skills/formal-verification/SKILL.md)：

1. **写用例时遇到交错难题**：已发现共享状态竞争、重试、回调、取消或崩溃恢复风险（例如同一笔退款可能退两次，但靠人工推演说不清重试和回调按什么顺序发生才会触发），需要 TLC 穷举交错路径并给出最短反例序列。
2. **用户明确指定**：用户明确要求对特定状态机/并发链路执行 TLA+ / 形式化检查。
3. **复杂并发缺陷回归**：Bug 回归涉及已有 TLA+ 模型或需要核对修复版本是否仍存在竞态反例。

> 如需用 Jev 辅助判断某条具体高风险场景是否存在隐藏时序依赖，可按 [集中题目](questions.json) 中的 `formal_verification` 模板发起按需询问（`jev.py` + `decisions.py`），不再强制对全部 AC 批量询问。

## 3. 用后闭环（看它有没有改善用例）

一旦按需启用了 TLA+ / TLC，必须形成真实闭环（不再允许空壳过关）：

- **找到漏测顺序（`COUNTEREXAMPLE`）**：通过 `tlc_runner.py sync-cases` 把反例绑定到 `cases/cases.json` 的用例，记录在 `cases/formal/findings.json`，补进正式测试用例，写清操作步骤、调度次序与最终核对结果；若已有用例已覆盖该顺序，则绑定 `coveredByCaseIds` 并标 `reused_existing`。
- **模型跑通且无反例（`PASSED`）**：记录真实去重状态数、命令与 `formal/results.json`，由 `tlc_runner.py` 写入 `manifest.gates.formalVerification = PASSED`。
- **启用了 TLC 却没跑起来（`UNVERIFIED` / `ERROR`）**：禁止伪造通过或改回 `N/A`；保持 `manifest.gates.formalVerification = BLOCKED`，并在 `cases/cases.json` 的 questions（render 后进入评审表「待确认」）明确标明**「形式化未验证」**及受影响范围。
