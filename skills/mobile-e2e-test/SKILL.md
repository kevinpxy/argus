---
name: mobile-e2e-test
description: Executes supplied cases or an Argus baseline on authorized local Android and iOS physical devices with Appium. Use when cases need to run on a real Android or iOS device, directly or as a stage of an Argus workflow.
---

# Mobile E2E

目标是让范围内每条已批准用例在授权的本地真机上留下真实的业务状态断言和可追溯证据，同时对 App 仓库只读、安装包由用户提供。模拟器和云真机不在本版本范围内。通用规则在 [Argus 契约](../argus/references/contracts.md)，文件位置在 [私有存储规则](../setup-argus/references/storage.md)，平台选择在 [平台路由](../decision-router/references/platform-routing.md)，用到哪节读哪节。

输入是已批准用例、授权设备矩阵、已装被测 App（或用户提供的本机安装包）、服务目标、预算和 `workspacePath`。人工批准后才开始执行。

## 1. 确定 App 与测试范围

直接调用时按 [工作流组合](../argus/references/workflows.md) 补齐前置：已验证的 run 直接复用，外部提供的用例经 [外部用例接入](../prd-to-cases/references/existing-cases.md) 规范化并按需完成 setup。设计和人工评审先于探索与脚本生成，发现结果发布先于执行；完整 PRD 工作流保持不变。有明确可观察展示预期的真机缺陷复测走 [展示类缺陷回归](../argus/references/regression.md#展示类缺陷回归)。只请求探针时按 [页面探针](#页面探针) 的较窄边界执行。

- 确定授权的 App，阅读 PRD 和已有业务规则。源码和项目路径可选；没有仓库时，设备与 App 证据即可。
- 脚本、依赖和输出只写仓库外私有 run 目录；App 仓库只读、供包与缺项询问边界见 [文件与状态](../argus/references/contracts.md#文件与状态)。

## 2. 填写并校验私有配置

按 [移动端私有配置](references/private-config.md) 填写 `projectDir/mobile-private.json`，复用、设备与 App 识别、账号和缺字段的询问方式都以该文档为准；缺多项字段或账号时按 [本机配置页优先](../setup-argus/references/interaction.md#本机配置页优先默认) 一页补齐。然后校验：

```text
python3 <this-skill>/scripts/validate_config.py <projectDir>/mobile-private.json
```

执行进程从 `accounts` 读取角色/租户账号，只放在内存中。用例需要登录时，执行前对应账号必须存在；报告只写文件路径和缺失字段名，不打印凭据。

完成条件：校验器输出 `mobile config valid`。

## 3. 检查平台前置条件

按 [Appium 安装](references/appium.md) 安装或核验缺失的 Appium 组件。

- Android 使用 Appium UiAutomator2。检查 ADB 授权、指定设备序列号、系统版本、application ID、APK 和已装 App 版本；经用户授权安装或更新 APK 时使用 [android-apk-install](../android-apk-install/SKILL.md)。
- iOS 使用 Appium XCUITest 和 WebDriverAgent，分预签名 WDA 与 Xcode 两种模式，按 [私有配置](references/private-config.md#字段) 选择。检查 driver、UDID、系统版本、开发者模式、信任、WDA 安装或签名、bundle ID 和已装 App 版本；经用户授权安装或更新 IPA/预签名 WDA 时使用 [ios-ipa-install](../ios-ipa-install/SKILL.md)。
- 使用配置中指定的设备；缺少前置条件时该平台 BLOCKED。
- 按 [执行骨架](references/harness.md#探测与租约) 探测设备并启动 Appium server。

## 4. 隔离设备会话

按 [资源规划契约](../argus/references/execution-planning.md#新-run-执行规划必需) 冻结新 run 并申领绑定，把授权设备、实际主机端口和完整账号组合登记到主机级租约表，并核对实际能力与租约一致。设备、账号和业务资源在 run 之间互斥；一台设备同时最多承载一个可变 UI 会话，相互隔离的不同设备可以并行。超时或断连时，确认 worker 和 Session 已停止后才释放租约，不因租约时长自动改派。

直接调用时，已发布脚本、发现结果和 scripts 门禁结果按 [脚本生成](../argus/references/script-generation.md) 获取；UI 地图准备和缺失定位按 [页面探索](../argus/references/page-exploration.md) 执行。由 Argus 派发时，复用哈希一致的已完成交接。生成阶段沿用已有的 Appium 语言与框架，不占用设备；新建骨架按 [执行骨架](references/harness.md#搭建与发现)。

两阶段生成执行 `cases/execution-cases.json` 中已发布的条目；人工评审和原始计划仍绑定冻结的 `cases/cases.json`。按 [产物生命周期](../argus/references/lifecycle.md) 完成 bind 和 scripts 门禁；批准文件保持不动，由 bind 对齐 runner。

- 使用稳定的 accessibility ID 或 resource ID。
- 原生与 WebView 上下文显式切换。无法检查的 WebView 使其用例 BLOCKED，结论只来自 App 内的 WebView，外部浏览器的结果不计入。

### 页面探针

由页面探索在本技能完成配置、授权和设备/会话检查后调用。只返回探针回执；脚本交接、业务执行和整体完成不在范围内。计划、预算、共享地图和就绪检查由探索协调者负责。Android 与 iOS 的定位和原生/WebView 上下文分开维护。

- 探针用 `mobile_kit.build_caps(target, command_timeout_ms=min(20000, timeoutMs))` 传入 allow 预算，用 `with mobile_kit.open_session(server_url, caps) as driver:` 打开会话。
- 只在需求所在页面状态探测；途经页（如登录后首页）只点击下一步入口，入口定位器同样校验唯一后写入地图，用 `mobile_kit.locate` 的 timeout 等待目标锚点，不用固定 sleep。`noReset` 下先查登录锚点，已登录且角色匹配时直接复用。
- 先探测必需控件：accessibility ID、Android resource-id 或稳定的原生策略；iOS 优先 accessibility ID、predicate 或 class chain。XPath 作为兜底。校验唯一性和动作实际可用。只缓存定位描述；页面跳转或引用失效后重新获取元素，因为 Appium 元素 ID 会过期。
- 定向探测和已有证据都无法确定必需控件时，才拉取 page source。同一稳定页面上的多个需求共享这份 source 并在本地解析；全树过大或超时时，Android 用 `driver.update_settings({"snapshotMaxDepth": 40})` 限深后重取。driver 返回完整层级时，记录 getPageSource 的真实耗时，只保留脱敏后的相关证据，并报告为全树拉取。
- 探索截图只在有计划的视觉检查或存在歧义时拍摄；下文要求的 attempt/失败证据另行保存。getPageSource、findElement/findElements、截图、导航和会话命令分别计时，标注 UiAutomator2 或 XCUITest/WDA，并把命令传输时间与主机推理时间分开。
- 每条命令执行前先取得协调者 exploration.py 的 allow 结果，客户端/传输和显式等待（含隐式等待开销）都受其 timeoutMs 约束。预算只由协调者更新；相互独立的设备各自推进。
- 命令超时即视为会话故障，按 [会话卡死恢复](#会话卡死恢复) 处理后再继续。

## 5. 执行用例并核验业务状态

- 执行正常、异常/权限和跨页面用例；多角色或同角色多实例按 [多角色编排](../argus/references/multi-role.md#账号证据与收尾) 切换实例登录。
- 按 [测试数据](references/fixtures.md) 与 [前置数据证据](../argus/references/contracts.md#前置数据证据) 走真实业务流程准备、隔离、登记和回滚数据，取得 `data` 前置记录 ID；造数计划中由 Web 端造的数据按 [跨端造数任务](../argus/references/execution-planning.md#跨端造数任务) 在 Web 端 Playwright harness 中先行准备。
- 按 [列表对账](references/assertions.md#列表对账) 核对列表；存在 `<runDir>/network-rules.json` 时按 [启动与运行](references/harness.md#启动与运行) 同启同停代理，规则与恢复细节见 [网络](references/network.md)。
- 执行每条真机 UI 路径时按[主动观察用户操作](references/assertions.md#主动观察用户操作)查看真实操作过程。已批准的精确展示要求按[文案、遮挡与对齐](references/assertions.md#文案遮挡与对齐)断言。再通过接口核验最终业务状态，异步结果等到终态。
- `cases/db-checks.json` 标为 `required` 的用例（端测前按 [判断是否查库](../argus/references/mysql.md#1-判断是否查库) 核对，例外经人员处置），由主代理派发独立 SQL agent 并合并回执，业务 runner 保留业务断言并传递业务 ID 与页面观测状态。

## 6. 保存 attempt 证据

- 保存每次 attempt、首次失败、脱敏后的断言、截图、设备与 Appium 日志、page source，以及可用时的录屏。Playwright trace 不适用。
- runner 原始输出保存在 `raw/appium-results.json`，由 execution 门禁校验。目录结构和转换为 `results.json` 的方式见 [执行骨架](references/harness.md#证据)。
- 缺证据记为 `evidence_missing`；判定通过需要业务状态断言，截图只作佐证。先失败后通过的最终状态以 `results.py` 输出为准，口径见[文件与状态](../argus/references/contracts.md#文件与状态)。
- 设备释放前按[主动观察用户操作](references/assertions.md#主动观察用户操作)收齐本轮回执。

## 7. 复现失败并清理资源

- 复现失败并归类为产品、环境、数据、测试、flaky 或未知。证据选择、修复上限和运行指标按 [页面探索与失败诊断](../argus/references/page-diagnostics.md)。
- 需要改代码或新测试包时只记录缺陷/缺口，等用户提供新包后复测。
- 只清理已登记的业务资源并回读清理结果，按 [启动与运行](references/harness.md#启动与运行) 运行 `cleanup.py` 确认退出后再释放设备。恢复执行时先检查遗留资源再操作。

## 8. 核对结果与交付

- 运行 `results.py <runDir>` 生成 `results.json` 并通过 `execution` 门禁，随后按 [按终点交付](../argus/references/workflows.md#按终点交付) 与 [三类交付物](../argus/references/report.md#执行后三类交付物) 依次通过 `delivery`、`report` 门禁后交付（缺口与下一步以脚本输出为准）。
- 按平台和设备分别报告。`both` 中任一侧 BLOCKED，合并结果即为 BLOCKED。

## 完成条件

- 通过要求：冻结范围内全部必测用例及适用的正常/异常/权限义务、真机业务状态核验、失败证据、精确清理和 execution 门禁全部满足。外部用例 run 只报告该基线，并保留相关缺口和部分完成状态。
- App 能启动、生成了脚本、使用 mock 或在模拟器上运行，都不算真机验收。
- 凭据和证据保存在受保护的本地存储中。

## Android 会话排障

首次在设备上建会话会安装 Appium Settings 和 UiAutomator2 server（实测约 30 秒）；首轮 Settings 启动超时先原样重试一次，再按下文诊断。会话创建失败时，保留 Appium 的第一个报错，区分 ADB 授权、hidden API policy、Appium Settings 启动和 UiAutomator2 启动。检查所选设备序列号、连接、Appium 与 driver 版本、driver doctor、相关 Appium 日志，以及失败前后的脱敏 logcat。Appium Settings 启动失败时，检查其安装/启用状态和具体的启动或崩溃报错。后续报错作为单独的失败处理，有证据才认定原因。

如果已装的 UiAutomator2 driver 支持 `appium:ignoreHiddenApiPolicyError`，且失败恰好是 hidden API policy 修改被拒，带上该能力重试一次并记录这项限制。它只忽略这一项策略修改失败；Settings 启动和其他功能仍需各自的证据。以已装版本对应的 [UiAutomator2 driver 文档](https://github.com/appium/appium-uiautomator2-driver) 为准。

只有当观察到的报错或已核实的 driver 文档把某项设备设置或权限与失败步骤关联、且所选测试确实需要时，才请求修改。说明证据和具体设置；普通 ADB 连接问题不足以要求额外的 USB 调试安全设置。证据不足时继续做非破坏性诊断，并把原因报告为未知。重置设备、清除数据、卸载 App 和无关的权限授予都不是排障步骤。必要操作无法执行或无法核实时，受影响用例标记为 BLOCKED 并保留证据。

### 会话卡死恢复

命令超时后先结束卡住的客户端进程，再关闭旧会话：`curl -m 30 -X DELETE <serverUrl>/session/<id>`，超时也继续。随后用同一组 caps 新建会话，UiAutomator2 启动时会自动清理设备上的遗留会话并 force-stop 其服务进程。新建会话若报 systemPort 被占用，执行 `adb -s <deviceId> forward --remove tcp:<systemPort>` 后重试一次。恢复后全部元素句柄失效，从当前页面锚点重新定位。
