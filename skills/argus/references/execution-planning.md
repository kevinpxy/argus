# 执行资源规划

执行阶段把任务绑定到真实路线、设备和账号。队列领取与回收见 [调度](scheduling.md#队列契约与调用)。

## 新 run 执行规划（必需）

**冻结执行计划。** 实际任务已知后、首次执行 claim 前运行：

```text
python3 <argus>/scripts/execution.py <draft-plan.json> <runConfigPath> <inventory.json> <queue/plan.json> --web-private <projectDir/web-private.json> --mobile-private <projectDir/mobile-private.json> --cases <runDir>/cases/execution-cases.json --db-checks <runDir>/cases/db-checks.json
```

只传范围内存在的私有文件。当前阶段执行固定串行（executionConcurrency=1），随队列哈希冻结，同时记录 bindings 和缺资源任务的 blockedReason。资源不足时阻塞对应任务。命令只做规划，不启动 runner，也不代表门禁通过。

**inventory.json** 由宿主依据真实探测生成：

```json
{
  "hostSlots": ["machine:executor-1", "machine:executor-2"],
  "web": [{"id": "web-1", "ready": true, "resources": ["browser:machine:1"]}],
  "mobile": [{"id": "android-1", "ready": true, "authorized": true,
              "resources": ["device:actual-device", "port:machine:8200"]}]
}
```

- hostSlots 是本机跨 run 共用的稳定槽位，所有宿主和平台共用一个 registry。
- web 条目是已验证可建独立 Context 的槽位。mobile 条目对应已授权物理设备，端口已探测空闲，iOS 的 derivedDataPath 也登记为资源。
- route id 只是引用，凭据和认证状态留在私有文件。探测失败的 route 写 ready=false，缺资源的任务保持 blocked 并计入分母。

**执行任务字段**（生成任务不用）：

```json
{
  "requiresLogin": true,
  "accountRequirements": [{"role": "admin", "tenant": "tenant-a"}, {"role": "user", "tenant": "tenant-a"}],
  "isolationVerified": true,
  "routeIds": ["web-1"],
  "resources": ["business:environment:order-42"]
}
```

- requiresLogin 缺省 true；公开页面或 API 写 false，不受账号数量限制。
- accountRequirements 列完整角色/租户组合，整组一次性预约。
- routeIds 省略表示本平台所有已验证路线；矩阵任务限定路线。
- 业务先后用 dependsOn；共享可变对象登记跨 run 稳定的 business 资源名。
- isolationVerified 只在有隔离证据时为 true；未知时规划器给该任务全局串行锁。

规划器按依赖层和资源贪心匹配计算保守并发。账号租约同时按规范化 username 和可选 principalId 互斥，同一实际账号的别名在两个私有文件填相同 principalId。

**按 binding 启动。** claim 返回的 `binding` 是实际预约的路线、账号引用和资源，按它启动一个 workers=1 的 runner。runner 调 `execution.private_file` 和 `execution.resolve_accounts(data, binding)` 在内存解析凭据并核对身份，任务消息只含账号引用。私有文件改名、池重排或身份不匹配时用新 run。dataNamespace 再拼 worker/attempt token/caseId 隔离数据、trace、认证状态和输出。绑定和账号哈希只留在私有证据。

**宿主负责进程。** scheduler 只记账，子 Agent 和子进程由宿主创建。宿主不能并发时传一个 hostSlot 并报告串行。启动失败先证明没有遗留 worker/session 再 finish failed，证明不了就保留租约。恢复历史 running 会话前先核对原租约与执行者。

## Web 执行

生成槽位与 Playwright workers 独立。每个执行任务按 binding 启动 workers=1 的 runner，所有 runner 的 workers 之和不超过 executionConcurrency。共享账号或资源无法隔离时登记 resources 让它们串行。reporter 保留，retries=0。

审批、会签这类跨角色用例按 [多角色用例编排](multi-role.md) 设计、生成和执行。

## Mobile 执行

- 生成不占设备。需要探针时先派设备探索任务准备地图，脚本读取固定快照。
- 执行前按 mobile-e2e-test 核对已授权真机，每个矩阵任务绑定真实 deviceId。resources 至少含 `device:<deviceId>`，同一设备跨 run 互斥；不同设备且数据隔离时可并行。
- 端口统一登记为 `port:<host>:<number>`。Android 核对 udid/systemPort，用到 WebView 或录像时核对 chromedriverPort/mjpegServerPort。iOS 核对 udid/wdaLocalPort，Xcode 模式另核对 derivedDataPath 与签名。只用空闲端口。参考 [UiAutomator2](https://github.com/appium/appium-uiautomator2-driver) 与 [XCUITest](https://appium.github.io/appium-xcuitest-driver/latest/guides/parallel-tests/) 对应版本文档。
- Session ID、实际 capabilities、驱动版本写入受保护证据。无论正常还是异常，先采证据，再在 finally 中 delete session、清理资源，确认 Session 结束后 finish。单设备最多一个执行会话；设备锁管不到后端数据竞争，后端账号和数据也要隔离。

## 跨端造数任务

造数计划核对回执 `cases/db-review.json` 的 `dataAuthorized` 非空时，冻结执行计划前为每个配合端加一个造数任务，与被测端用例任务分开：

- 造数任务 `platform` 取配合端，`caseIds` 为空，`accountRequirements` 取 `dataAuthorized` 中该端各项去重后的 `role`/`tenant`。inventory 同时列出配合端路线（Web 浏览器槽位或已授权设备），`execution.py` 同时传两端私有文件。
- 被测端用例任务用 `dependsOn` 依赖造数任务。
- 造数任务在配合端技能的私有 harness 中执行：Web 端用 [web-e2e-test](../../web-e2e-test/SKILL.md) 的 Playwright harness，App 端用 [mobile-e2e-test](../../mobile-e2e-test/SKILL.md) 的 Appium harness。按 `fixtures.json` 的 `ref` 走真实流程，逐条登记 Registry 并写入 `precondition.json` 对应项（标 `platform`）。
- 被测端用例全部结束后，仍由配合端 harness 按登记 ID 逆序清理。

## 账号池

同一角色或租户需要多个专用账号时，引导用户在本机配置页该角色下点「添加账号」（保存为 `accountPools`），或在现有 `web-private.json` 或 `mobile-private.json` 中本地编辑，格式为角色 → 租户 → 账号数组，无租户用空字符串。文件保持权限 0600，密码只存在于这些文件和 runner 内存中。创建模板只增加空字段。

```json
{
  "accountPools": {
    "admin": {
      "tenant-a": [
        {"username": "", "password": "", "principalId": "", "loginPolicyVerified": false}
      ]
    }
  }
}
```

模板空值需本地补齐，或移除可选的 principalId 后再校验。principalId 是同一实际登录主体的稳定标识，Web/Mobile 用别名登录同一账号时填相同值。登录策略与身份映射验证通过后才把 loginPolicyVerified 设为 true，并在私有 run 留下不含凭据的证据；未知时为 false，调度保守串行。即使为 true，同一账号仍互斥。每个 worker 分配独立专用账号或完整角色组合，认证缓存各自独立。

旧 accounts 按角色和可选 tenant 继续可用，缺省 tenant 为空字符串。同一角色/租户存在 accountPools 时以池为准，空池表示该组合不可用；没有池的组合才用 accounts。需要登录却完全没有匹配组合时阻塞该任务。无需登录的任务标 requiresLogin=false，可用空 accounts。移动校验器和 execution.py 共用同一账号校验逻辑，错误信息只描述字段。
