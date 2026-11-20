---
name: argus-formal-verification
description: Argus 按需子技能。写用例遇到多事件交错、并发、重试、回调或状态机难题时，使用真实 Java+TLC（tlc_runner.py）执行 TLA+ 模型检查，并将反例或未验证结论落地到 cases.json 的用例与 questions。
---

# 形式化验证（按需）

目标是用真实 TLC 找出人工推演容易漏掉的交错反例，并**把每个反例变成 cases.json 里的用例**。没跑起来就如实写「未验证」，不假装通过。

是否启用按 [形式化按需触发准则](../../../decision-router/references/formal-routing.md) 判断，通用规则在 [共享契约](../../references/contracts.md)，用到哪条读哪节。模型、配置、TLC 输出和反例全部写本 run 的 `formal/`，项目源码只读。

## 1. 准备 TLC

```bash
python3 <本目录>/scripts/tlc_runner.py doctor
python3 <本目录>/scripts/tlc_runner.py install   # doctor 报 NOT_INSTALLED 且允许联网时
```

需要 Java 11+ 和 `tla2tools.jar`，后者装到 Argus 全局工具缓存。仍不可用时照样执行第 3 步，脚本会把检查记为 `UNVERIFIED`、门禁记为 BLOCKED。在 cases.json 的 questions 写一条「形式化未验证」并给出工作假设，状态保持 `UNVERIFIED`。

## 2. 写模型

在 `<runDir>/formal/` 写 `<checkId>.tla` 和 `<checkId>.cfg`。

- `Next` 按真实原子边界拆成具名动作的析取（`ActionA \/ ActionB`）。「先查后写」和两次外部调用各算独立动作。
- 写 `TypeOK` 和业务安全 `INVARIANT`。活性用 `PROPERTY` 并禁用 `SYMMETRY`；合法终态加 `Done == ... /\ UNCHANGED vars` 避免误报死锁。
- 建议再写一份去掉防护的 `<checkId>_fault.tla`，证明 INVARIANT 真能抓到问题。

## 3. 运行检查

```bash
python3 <本目录>/scripts/tlc_runner.py run <runDir> \
  --spec <runDir>/formal/<checkId>.tla --config <runDir>/formal/<checkId>.cfg \
  --check-id <checkId> --scenario-ids R3 \
  [--fault-spec <runDir>/formal/<checkId>_fault.tla]
```

`--scenario-ids` 填反例涉及的规则编号。脚本依次跑 SANY 和 TLC，保存原始输出 `formal/<checkId>/tlc.out`，生成 `counterexample.md`、`formal/results.json` 和 `cases/formal/findings.json`。

## 4. 反例落成用例

1. 有 `COUNTEREXAMPLE` 时，按 `counterexample.md` 的操作序列在 cases.json 新增用例，或确认已有用例覆盖。
2. 绑定：
   ```bash
   python3 <本目录>/scripts/tlc_runner.py sync-cases <runDir> --auto-match
   # 或显式指定 --mark-covered FV-x=CASE-12 / --reused FV-x=CASE-05
   ```
   新增的标 `new_case_added`，复用的标 `reused_existing`，`UNVERIFIED` 或 `ERROR` 由 `unverifiedChecks` 返回并写进 questions。
3. 重新 render，再跑 `phase_gate.py --phase design`。

完成标准是 design 门禁 PASSED。它要求 `formal/results.json` 有真实 TLC 退出码和状态数，并且每个反例都绑定到 cases.json 中存在的用例。真实应用回放仍要等第 3 阶段人工评审通过，在第 5 阶段执行，交错用确定的同步点控制，随机 `sleep` 不算。
