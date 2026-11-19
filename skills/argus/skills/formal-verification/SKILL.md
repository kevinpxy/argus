---
name: argus-formal-verification
description: Argus 按需子技能。在深度代码探索遇到多事件交错、并发、重试、回调或状态机难题时，使用真实 Java+TLC（tlc_runner.py）执行 TLA+ 模型检查，并将反例或未验证结论落地到测试用例与待确认事项。
---

# 形式化验证与边界用例（按需执行）

先读 [共享契约](../../references/contracts.md) 和 [形式化按需触发准则](../../../decision-router/references/formal-routing.md)。由 Argus 或 prd-to-cases **按需**调用，复用冻结角色与预算。模型、配置、TLC 输出与反例报告全部写本 run 的 `formal/`，项目源码只读。

## 1. 检查并准备真实 TLC 环境

每次运行前先探测本机 Java 11+ 与 `tla2tools.jar`（纯 Python + Java 独立运行，不依赖第三方插件或 `mise`）：

```sh
python3 <本目录>/scripts/tlc_runner.py doctor
```

- 若返回 `NOT_INSTALLED`（缺 `tla2tools.jar`）且允许联网，先安装到 Argus 全局工具缓存目录（约 5MB，跨项目复用，不污染业务仓库）：
  ```sh
  python3 <本目录>/scripts/tlc_runner.py install
  ```
- 若仍缺 Java 11+、无网络或工具不可用，继续执行下方 `tlc_runner.py run`：脚本会诚实将检查记为 `UNVERIFIED`、`manifest.gates.formalVerification = BLOCKED`，并自动写入 `cases/notes.json` 标明**「形式化未验证」**，禁止假装通过或悄悄改回 `N/A`。

## 2. 编写贴近源码/协议的 TLA+ 模型

在 `<runDir>/formal/` 下写入 `<checkId>.tla` 与 `<checkId>.cfg`：

- `Init`、按真实原子边界拆分的 `Next`（用具名动作的析取 `ActionA \/ ActionB`，便于反例步进可读）、`TypeOK` 与业务安全 `INVARIANT`（不得把「先查后写」或「两次外部调用」擅自合并成单一原子动作）。
- 活性要求用 `PROPERTY` 并禁用 `SYMMETRY`；合法终态加 `Done == ... /\ UNCHANGED vars` 避免误报死锁。
- 建议同时在 `<runDir>/formal/<checkId>_fault.tla` 写一份故意去掉防护（如移除幂等锁/状态校验）的故障副本做校准，证明所写 INVARIANT 确实能抓到问题。

## 3. 运行真实 SANY + TLC 检查并提取反例

在基线冻结或用例生成前，在仓库外运行：

```sh
python3 <本目录>/scripts/tlc_runner.py run <runDir> \
  --spec <runDir>/formal/<checkId>.tla \
  --config <runDir>/formal/<checkId>.cfg \
  --check-id <checkId> \
  --ac-ids AC-1,AC-2 \
  --scenario-ids SCN-FV-1 \
  [--fault-spec <runDir>/formal/<checkId>_fault.tla]
```

脚本完全自包含完成：
1. 调用 `tla2sany.SANY` 做语法与语义校验；
2. 调用 `tlc2.TLC -tool -workers 1 -fp 0 -lncheck final` 穷举状态空间，保存原始输出 `formal/<checkId>/tlc.out`；
3. 解析 `-tool` 结构化消息，提取真实 `statesDistinct`、`statesGenerated`、违规性质与时序反例轨迹，生成操作步骤说明 `formal/<checkId>/counterexample.md`、`formal/results.json` 与 `cases/formal/findings.json`。

## 4. 把 TLC 结果真正补充到测试用例中

1. 若检出反例（`COUNTEREXAMPLE`），在生成计划冻结前先同步候选场景，使 `slice_inputs.py` 把反例轨迹自动注入生成任务包 `inputs/<taskId>.md`：
   ```sh
   python3 <本目录>/scripts/tlc_runner.py sync-cases <runDir> --emit-scenarios
   ```
2. 生成或复用用例后（`cases/cases.json` 已落地真实步骤与断言），运行：
   ```sh
   python3 <本目录>/scripts/tlc_runner.py sync-cases <runDir> --auto-match
   # 或显式指定新增/复用：
   # python3 <本目录>/scripts/tlc_runner.py sync-cases <runDir> --mark-covered FV-refund-race=CASE-12
   # python3 <本目录>/scripts/tlc_runner.py sync-cases <runDir> --reused FV-refund-race=CASE-05
   ```
3. 核对结果：
   - 新增用例：标为 `new_case_added`，反例逐步操作顺序与最终持久化/副作用断言写入 `cases.json` 与评审表；
   - 已有用例已覆盖：标为 `reused_existing`，记录 `coveredByCaseIds` 不造重复用例；
   - 未跑起来（`UNVERIFIED` / `ERROR`）：运行 `--emit-notes` 确保在 `cases/notes.json` 与评审表「待确认事项」清晰标明「形式化未验证」。
4. `phase_gate.py --phase design` 会核对：`formal/results.json` 必须有真实 TLC 退出码与去重状态数，且所有 `COUNTEREXAMPLE` 必须绑定到 `cases/cases.json` 中真实存在的用例，杜绝空壳过关。
5. 真实应用/API/数据库回放仍须通过第 4.1 人工用例评审门禁后在第 5 阶段执行，不能用随机 `sleep` 替代交错控制。
