---
name: argus-page-exploration
description: 按批准用例探索 Web、Android 或 iOS 页面并交付经探针验证的页面地图。用于 Argus 探索阶段、用户只要页面地图，或脚本缺定位信息、地图失效需要定点补探时。
---

# 页面探索

目标是给每个 UI spec 交付一份**经过真实探针验证的页面地图**，让脚本只用验证过的定位器。本技能不写业务脚本，不判定业务通过。

地图格式、预算与诊断见 [地图、预算与诊断契约](../../references/page-diagnostics.md)，通用规则在 [共享契约](../../references/contracts.md)，用到哪条读哪节。输入是批准用例、必需矩阵、授权目标、冻结预算和 spec 分配。独立调用时按 [工作流组合](../../references/workflows.md) 补齐前置；只探索就交付全量 check、地图和证据后结束。

协调者独占写计划、地图、事件和快照，worker 使用 `page_exploration` 角色，按 [页面探索提示词](../../references/agents.md#页面探索) 只返回回执。平台探针按 [Web](../../../web-e2e-test/SKILL.md#页面探针) 或 [Mobile](../../../mobile-e2e-test/SKILL.md#页面探针) 的隔离与授权规则操作，不递归启动整套执行技能。

## 步骤

1. **映射需求。** 人工评审通过后，把每个 UI 用例的每个 step 和 assertion 映射到页面状态、必要元素和矩阵。API/DB 断言或无元素的导航写 `nonUIReason`，保留原索引。动态需求写 `dynamic=true`，同样关联原用例、受同一预算约束。纯 API 跳过本技能。
2. **出计划。** 先按 [探索前轻量校验](../../references/page-diagnostics.md#探索前轻量校验) 核实环境，再运行：
   ```bash
   python3 <argus>/scripts/exploration.py plan <私有输入.json> > evidence/exploration-plan.json
   ```
   退出 2 或 BLOCKED 就停，补齐映射或在授权范围内调整预算。
3. **按依赖探测。** 只访问需要的页面状态。先查缓存候选，再用定位器探针验证；成功即复用，缺失才采集相关区域。截图只为视觉断言、歧义或必需证据采集。预期与观察不符时按 [探索异常与归因](../../references/page-diagnostics.md#探索异常与归因) 保存证据。
4. **每个动作都过预算。** 执行前调用 `allow`，结束后立即记录事件，失败也记。同一浏览器页面或 Appium session 串行。
5. **按 spec 放行。** 每次地图更新后对受影响 spec 运行 `check`，`caseIds` 等于该 spec 的全部用例，`cases` 传全部批准用例。PASSED 才释放该脚本任务，返回 missing 只补所列元素。无关页面未完成不阻塞已就绪 spec，调度见 [探索与脚本生成重叠](../../references/scheduling.md#探索与脚本生成重叠)。
6. **交快照。** 脚本 worker 拿到本任务不可变的地图快照及哈希、批准用例、check 回执和证据指针，缺信息找协调者，不自己遍历页面。相关条目失效时停止受影响 worker 并按新计划重新校验；只增补无关条目不使已有快照失效。
7. **全量 check。** 地图定稿后保持 `evidence/exploration-plan.json` 与 `evidence/page-map.json` 为最终版本，执行前由 `phase_gate.py --phase cases` 按全部批准用例重算 check。

完成标准是 cases 门禁的全量地图 check PASSED，覆盖所有 UI 步骤、断言和必需矩阵。局部 PASSED 只允许生成对应脚本。

## 补探与失效

- 脚本 worker 缺定位信息时交回 caseIds、页面状态、元素和证据，协调者定点补探后重新 check。
- 执行失败先按诊断契约分类，确认地图失效才调用本技能。继承原预算和首次失败证据，不重置预算，不自动重放非幂等操作。
- 用例或预期变化交回 prd-to-cases 重新评审。
- 缺口或预算耗尽时保留 partial/BLOCKED 和未完成项。地图完成不代表业务通过。
