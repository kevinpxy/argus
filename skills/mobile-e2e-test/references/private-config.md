# 移动端私有配置

`projectDir/mobile-private.json` 保存移动端私有配置，仅在 mobile 路由时需要，格式见 [MobilePrivateConfig](../../argus/references/schemas.json)。mobile 的探索或执行阶段，ensure-run 在文件缺失时创建权限 0600 的模板并返回缺失字段；先按下面的步骤探测与补齐，再运行校验，用户拿到的是已经自动填好的文件。

## 字段

| 字段 | 用途 | 取值来源 |
|---|---|---|
| `appium.serverUrl` | Appium server 地址，端口也登记进设备租约 | 模板默认 `http://127.0.0.1:4723`，本机已占用时换空闲端口 |
| `targets[].platform`、`deviceId`、`appId`、`appPath`（可选） | 设备与被测 App（`appPath` 为本机包） | 第 2～4 步 |
| `targets[].virtualDevice` | 模拟器为 `true`，缺省为真机；模拟器只用于脚本调试，不算真机验收 | 探测 |
| Android `systemPort`（必填）、`chromedriverPort`、`mjpegServerPort` | 每台设备独占的驱动端口。WebView 填 `chromedriverPort`，通过 Appium 画面流录屏填 `mjpegServerPort` | 选本机空闲端口，各设备互不相同 |
| iOS `wdaLocalPort`（必填）、`mjpegServerPort` | 每台设备独占的 WDA 本机端口 | 同上 |
| iOS 真机 `prebuiltWDABundleId` | 预签名 WDA 模式：设备上企业证书签名的 WDA Runner bundle ID，由 go-ios 启动，测试主机可用 Windows、Linux 或 macOS | 团队分发的 WDA IPA 的 bundle ID |
| iOS Xcode 模式 `derivedDataPath`（必填） | WDA 构建目录（绝对路径，放私有工作区） | 私有工作区 |
| iOS Xcode 模式真机 `xcodeOrgId`、`xcodeSigningId`、`updatedWDABundleId` | WebDriverAgent 签名；`xcodeSigningId` 通常为 `Apple Development` | 用户的 Apple 开发团队 ID 与可签名的 Bundle ID |
| `proxy.host`、`proxy.port`、`proxy.caInstalled` | 用例涉及网络观测或故障注入时必填，其余场景可选，见 [网络观测](network.md) | `probe.py` 自动探测的本机局域网地址与空闲端口；证书经用户同意安装并确认后才为 `true` |
| `service.baseUrl`、`accounts`、`accountPools` | 业务 API 与登录账号 | 第 5 步 |

全部端口（Appium、各设备、代理）互不相同。

## 探测与补齐

1. **复用已有配置。** 按 projectDir 读取已有 `mobile-private.json`，对照本次范围和用户已提供的信息，有效值直接复用，应用名称不作为必填项。当前目录没有配置时，只读枚举本机 Argus 项目目录中的移动配置，按已授权设备和应用标识匹配：唯一匹配时用 `ensure-run --project-id <已有ID>` 复用；多个匹配时比较已知目标和设备证据，仍有歧义只展示非敏感区别请用户选择；无匹配才引导补充。用户指出的已有配置或测试项目优先使用，凭据只在所属项目内使用。
2. **识别设备。** Android 用 `adb devices -l`，只考虑状态为 `device` 的真机，再用 `adb -s <serial>` 查询系统版本、已安装应用及版本。iOS 优先用 go-ios（`ios list`、`ios info --udid=<udid>`），没有 go-ios 而本机有完整 Xcode 时用其设备工具；枚举已配对真机并核对连接、信任状态和 UDID，只用真机。本机没有完整 Xcode 时 iOS 目标走预签名 WDA 模式，向用户索取团队分发的 WDA IPA 及其 bundle ID。工具缺失、未授权、离线或未信任时给出对应指引，完成后重新探测。用户指定的设备优先；未指定且所选平台只有一台可用真机时自动填写 `platform`、`deviceId`；多台时展示型号与脱敏标识请用户选择。识别设备不代表允许安装、重置或清除数据。
3. **核对应用。** 已配置的 `appId` 是目标应用标识，在指定设备上核对安装状态和版本，通过后直接使用。只有 `appId` 缺失、对应不上已授权目标或与用户指定冲突时，才结合设备安装信息和可用的源码配置排查；无法唯一确定时只问缺失或冲突项。应用以确切标识匹配。系统版本和应用版本只留在受保护的探测证据中，配置只写 schema 定义的字段。
4. **安装包路径（可选）。** 设备已装目标 `appId`（如 TestFlight/商店分发）时可省略 `appPath`。需安装更新、版本对齐或 Android HTTPS 抓包预检时，复用用户提供或 `mobile-private.json` 中有效的本机 APK/IPA 路径；设备 `codePath` 仅作核对。按 [只读与权限隔离](../../argus/references/contracts.md#文件与状态) 保持仓库只读，探测阻断项按 [阻塞问答](../../setup-argus/references/interaction.md) 请用户在设备安装或提供本机包。
5. **服务与账号。** `service.baseUrl` 只取已授权的测试环境配置或用户明确指定的地址，无法确定时请用户在私有文件填写完整测试服务 URL，并说明它用于业务 API 验证。需要登录时，用户在 `accounts` 中按 Web 的角色/租户格式自行填写，Agent 只给出文件路径和缺失字段名；无需登录时用空对象。移动端账号独立于 Web。已有 `credentialsRef` 保留以兼容旧配置，新配置用 `accounts`。
6. **网络代理。** 用例涉及请求观测、弱网/超时或服务异常注入时，先按 [探测与租约](harness.md#探测与租约) 运行 `probe.py`，依据返回的 `suggestedProxy`、证书预检与 `userActionRequired` 按 [启动代理并指向设备](network.md#2-启动代理并指向设备) 向用户确认后补齐 `proxy` 或显式跳过。
7. **写入。** 唯一且有证据的结果写入私有文件。新文件权限 0600；已有文件只补空字段，其他平台、目标与用户设置保持原样。已填值与实时探测冲突时列出冲突请用户选择。写前核对文件未被其他会话修改，原子保存并读回校验。
8. **剩余缺项。** 缺失、无效或冲突的必填项一次性列出字段名、用途、原因、获取方式和填写位置，按 [阻塞问答](../../setup-argus/references/interaction.md) 请用户提供。非敏感选择经回复后写入私有配置，敏感值留在本机文件；未选平台的字段不阻断。缺项期间只做独立的只读准备，补齐并校验通过后进入测试。
