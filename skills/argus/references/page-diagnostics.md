# 页面探索与失败诊断

适用于 Web UI、H5 和移动端；纯 API 用例跳过页面地图。探索涉及真实业务操作时，先通过共享契约的人工用例评审门禁及授权检查。阶段入口、交接和完成条件由 [页面探索子技能](../skills/page-exploration/SKILL.md) 负责，本文件定义工具输入、地图、预算和失败诊断，平台 Skill 提供实际探针操作。

## 先规划，再按需探索

### 探索前轻量校验

评审门禁放行后，在已授权目标和平台隔离约束内校验。先读该目标已配置的共享属性或本轮已确认的回答（包括“否”）；缺值且需要确认多人共享时，按 setup 的[问答规则](../../setup-argus/references/interaction.md#工具选择)一次询问“该测试环境是否多人共用？”。未知如实记录，只执行可安全隔离的探测。

Web 沿用 `phase_gate.py --phase target` 的目标来源和证据要求；移动端按原真机与应用授权核验。轻量检查目标可达、批准角色能登录、目标功能入口在所需状态下可访问，记录时间、角色、caseId/矩阵、可达结果及脱敏证据。共享环境还核对测试数据归属与隔离边界。部署 SHA、其他小组提交清单和全站扫描都不需要；部署 SHA 与地图构建指纹用途不同，地图照常走真实探针及身份校验。

### 探索异常与归因

观察与批准用例不符时先记录 `OBSERVED_MISMATCH`，关联 caseId、矩阵、角色、步骤、预期依据、实际页面和前后状态，按可获得性引用同时间段的脱敏截图/节点、请求与响应、业务状态证据，缺项写明。只探测入口、定位器和必要的安全前置；归因所需之外的完整交易和非幂等操作留给执行阶段。

仅在需要解释异常时，核对权限、数据、开关和当前服务状态，必要时查与该用例相关的构建、部署或变更记录。保留原观察，另记归因与证据引用：

| 归因 | 所需证据 |
| --- | --- |
| TARGET_DEFECT | 复现与批准预期的偏差，并有证据定位到本需求实现。 |
| ENVIRONMENT_ISSUE | 配置、账号、数据或服务状态能解释该偏差，例如恢复正确角色后入口可达。 |
| CONCURRENT_CHANGE_CONFLICT | 确认并行变更已作用于该环境，且其行为与受影响用例有可验证的因果联系。多人共享或部署时间接近均不足以归因。 |
| UNKNOWN | 缺乏因果证据或仍有多种解释，保留待核问题。 |

是否阻断单独判断。必要入口、账号、状态或定位证据不可得，或操作可能越权、破坏共享数据时，停止受影响动作和依赖它的 spec；安全且不依赖该缺口的探测继续。能完成地图的非阻断偏差交给执行阶段验证。探索记录只产出地图与证据，业务通过/失败和已批准预期都保持原样。

### 工具输入契约

`exploration.py` 只用标准库，可直接导入，也可由任意 runner/宿主通过 CLI 传 JSON。输入输出放 run 的受保护目录。入口 `python3 <argus>/scripts/exploration.py <plan|check|allow|cache|recover|report> <input.json>`；字段与取值由脚本校验，报错即按提示补齐。退出 0 后还要看具体结果，READY/PLANNED/cache reusable 都与业务通过无关。

`plan` 输入如下；示例只有一条动作和断言，实际传全部批准用例与完整矩阵。refs 用原数组的零基索引，cases 原文不变。

```json
{
  "cases": [{"caseId":"C1","suite":"ui","steps":[{"action":"登录"}],"assertions":[{"expected":"欢迎提示"}]}],
  "request": {
    "runId":"run-1", "requiredMatrix":["desktop"], "matrixPlatforms":{"desktop":"web"},
    "requirements":[
      {"caseId":"C1","matrixId":"desktop","platform":"web","page":"login","state":"signed-out","scope":"role-tenant-frame-env","element":"submit","refs":[{"kind":"steps","index":0}],"screenshot":false},
      {"caseId":"C1","matrixId":"desktop","platform":"web","page":"home","state":"signed-in","scope":"role-tenant-frame-env","element":"welcome","refs":[{"kind":"assertions","index":0}],"screenshot":false}
    ], "budgets":{}
  }
}
```

`dependsOn` 为上游任务 ID（`digest({platform,page,state,scope})`）。多步登录、弹窗、滚动或导航前置写成依赖与进入条件，不同状态各占一个任务，即使 URL 相同。scope 绑定角色/租户、设备/浏览器、视口/方向/语言、frame/native/WebView context，用非敏感标识或哈希。

- `check`：`{plan,cases,map,caseIds?}`。非空 caseIds 选一个 spec 的全部用例，输出 scope=cases；省略时 scope=all。map 是本次校验的固定快照 `{schemaVersion:1,runId,entries:[...]}`，每条含 taskId、element、platform/page/state/scope、runId、targetHash、buildHash、environmentHash、stateFingerprint、locator、strategy、confidence、evidenceRef、current、probe。confidence 未实测写 unknown。
- `cache`：`{entry,current,probe,budgets}`。current 是本次运行的完整身份和新 observationId；probe 来自本次真实探针，带同一 observationId、runId、observedAt、stateFingerprint、locatorHash 和 matches/usable 结果。可见、可操作等唯一性以外的条件由平台探针按实际动作验证。
- `allow`：`{plan,events,operation}`。operation 含 taskId、category、elapsedMs、pageElapsedMs；开始一次页面探索置 visitStart=true，定位器重试加 locatorRetry=true 与 element，恢复加 caseId/matrixId。READY 返回 timeoutMs，平台 timeout 取自身上限与它的较小值。elapsedMs 是从分析开始累计的活跃探索墙钟（审批暂停不计），恢复时继承已用值。
- `recover`：`{error,evidence,used,budgets}`，used 是该 caseId+matrixId 已用恢复次数，结果含义见下方失败诊断。
- `report`：`{events:[...]}`，返回 web/android/ios 各自统计，汇入现有 run 报告。

## 页面地图

在 `workspacePath` 的受保护目录保存本 run 的 `page-map.json`（`schemaVersion: 1`）。首次探索前记录 runId、目标和应用构建版本；每个页面状态记录平台、页面标识、进入条件、角色/租户标识、设备或浏览器及版本、视口/方向/语言、native 或 WebView context、稳定定位器、可观察状态、页面转换和脱敏证据引用。缺失信息标 unknown，定位器和页面行为只来自观察。账号、令牌和真实业务数据不进地图。

按冻结用例识别需要的页面和状态，首次探索后立即写入地图。生成脚本前先读地图，多个用例共享同一已验证条目，未覆盖的页面或状态才探索。地图是定位线索，执行时仍验证真实页面和业务断言。

复用范围与失效：

- 默认只在同一 run 内复用；cache=false 时跳过候选缓存，仍做当场探针。显式开启 crossRunCache 后可从同一授权目标的旧地图读候选，每个元素重新校验，旧认证状态、业务数据和旧探针回执都留在旧 run。
- 目标、构建、设备/OS、浏览器/WebView、视口/方向/语言或角色/租户变化时相关条目失效（脚本按身份字段判定，任一为 unknown 视为未验证）。页面结构或定位器与当前证据不符时，只失效该页面状态并定点重探。旧条目及证据保留供追溯，记录失效原因和替代条目。
- stateFingerprint 取与任务相关的稳定结构/状态锚点，过滤时间戳、随机值及敏感内容，不为算哈希额外拉完整 DOM/XML。只缓存定位描述，ElementHandle 和 Appium element ID 随会话失效。

## 预算和失败诊断

开始前在 manifest 的 `budgets` 中记录探索、诊断及修复的上限和已用数量。探索默认值在 `exploration.py:DEFAULTS`，由 `allow` 强制；通过冻结的 `execution.exploration` 覆盖，记录到计划和 manifest.budgets.exploration，现有更严格上限优先。修复预算是每个 caseId+matrixId 一次有证据的脚本修复及修复后重跑；runner 重试和修复后重跑分别记录，遵守平台已有重试规则。预算耗尽时停止对应探索或修复，保留 partial/BLOCKED 和未完成的元素、用例、矩阵，覆盖分母不变。必要失败证据走独立诊断预算，不受探索截图限额裁剪。

**保留证据。** 失败时保留每次原始 runner 输出、首次失败及平台规定的完整证据，按现有脱敏和留存规则处理。建立诊断摘要，关联 caseId、matrixId、attempt、失败步骤、原始错误、定位器、前置状态、相关页面节点或片段、截图及对应时间段日志/trace 的证据引用，缺失项标 `evidence_missing`。先读摘要和相关片段，证据不足时再按需读原始文件。摘要只是索引，原始证据和断言结果保持原样。

**先查环境再查脚本。** 先检查设备、会话、服务、数据和错误发生步骤，再定位页面或断言。环境、数据和产品失败保持脚本不变。语义歧义按 [decision-router 失败归因](../../decision-router/SKILL.md#失败归因) 判断，证据不足时补针对性证据，仍不明确记 unknown，不逐元素猜测。分类不替代复现或业务断言。指纹、唯一性、预算比较这类确定性判断不调用模型；模型调用、失败及退避都计 aiDecision，usage/成本不可得写 unknown。

**确定性错误用 recover。** 脚本只在证据充分时给出恢复动作：定位错误需 correctState=true 且 locatorChanged=true 才走 local-exploration；导航/超时需 transientState=true 且 safeToRepeat=true 才 restore-state；断言失败、应用错误、Appium session 故障一律 report，走原诊断流程。超时本身不证明定位器失效。会话故障恢复后全部元素句柄失效，重验当前必要候选，非幂等业务动作只执行一次。任何恢复先消耗预算、保留首次失败，成功重跑仍为 flaky。

**修脚本。** 仅当证据表明测试脚本有误时，按 [模块维护契约](script-modules.md) 定位责任模块及传递依赖的消费者，修改与失败直接相关的定位器、等待或断言，保留原断言意图和原失败证据；记录修改依据并重跑失败用例及受影响的必要用例。修复后仍失败时停止自动修改，记录新旧错误、未解决原因及剩余范围。断言和用例保持原样，不靠删除、弱化或跳过获得通过。

## 计量

每次操作事件保存 platform、taskId、category、durationMs、command（如 getPageSource/findElements/screenshot）、status 及证据引用，按需附 visitStart、locatorRetry、element、caseId/matrixId、collected/used 元素名数组、cacheResult=hit/miss/invalid。计时用单调时钟覆盖真实调用（含失败），category 取脚本的排他分类；嵌套命令只记叶子耗时，父级墙钟另记。Android UiAutomator2 与 iOS XCUITest/WDA 分平台记录。

统计结构读取/截图/重复访问次数、定位器采集与实际使用、缓存命中与失效比例、各命令耗时，以及探索、地图命中、重探索、诊断、修复及重跑的次数和耗时，写入 run 事实与报告。脚本生成记“引用”，真实 runner 执行时才记 used。协调者另测探索墙钟与 E2E 墙钟，通过情况从 results.json 统计；事件耗时之和只是累计。未采集的平台报告 unknown。提速结论只来自相同范围、环境、版本和设备的复测，分别报告脚本准备、诊断和执行耗时；历史 1073s/30.6%/6 页面/8 截图仅作参考。
