# Appium 执行骨架

技术栈是 Python + pytest + Appium-Python-Client，全部放在 run 目录。用到哪节读哪节；脚本输出的状态与原因为准。

## 搭建与发现

1. 搭建骨架：

   ```text
   python3 <this-skill>/scripts/scaffold.py <runDir>
   ```

   生成与保留的文件以脚本输出为准。恢复旧 run 时，按 `differsFromTemplate` 检查会话建立、超时、取证和真机操作标记。待在途设备任务结束、下次执行开始前合入缺失的修复，保留自定义的发现与绑定逻辑。按 [Python 依赖](appium.md#安装移动测试依赖) 准备共用 venv。
2. 生成的测试文件放 `harness/tests/`，每个测试恰好一个 `@pytest.mark.case("<caseId>")`；依赖请求观测或故障注入时分别加 `@pytest.mark.needs("network-observe")`、`@pytest.mark.needs("network-fault")`，照常编写完整步骤、断言（可用 `network_summary` fixture 读代理汇总）和 `<runDir>/network-rules.json`，独立于执行期 `<runDir>/env/capabilities.json`。执行时缺少对应能力，用例自动记为 BLOCKED 并写进原始输出。
3. 需要登录的用例使用 `login_as(role, tenant)` fixture，同角色多个实例用 `instance` 按绑定顺序选第几个账号（从 0 起）；App 的登录步骤写在 `harness/tests/app_login.py` 的 `login(driver, account)`，账号来自 claim 绑定，只在内存中使用。前置标为 `data` 的用例用 `precondition_ids` fixture 取记录 ID，返回 `{前置序号: [ID, ...]}`。复用只读页面前置用 `mobile_state` fixture（`mobile_state.ensure(...)`），前例失败、会话重建、切号或传 `keep=False` 时自动失效。
4. 用真实 runner 收集并写出 `cases/discovered.txt`：

   ```text
   python3 <this-skill>/scripts/discover.py <runDir> --python ~/.cache/argus/mobile-venv/bin/python
   ```

   BLOCKED 原因以脚本输出为准；是否与批准用例一致由 scripts 门禁判定。

完成条件：discover 输出 `WRITTEN`，scripts 门禁 PASSED。

## 探测与租约

只对用户授权的设备传 `--authorize`：

```text
python3 <this-skill>/scripts/probe.py <projectDir>/mobile-private.json <runDir> --authorize <deviceId>
```

检查项与 BLOCKED 原因以脚本输出为准；用户明确放弃代理时加 `--allow-missing-proxy`，已装系统证书的 root 设备加 `--system-ca`。产物 `env/probe.json` 填入 `manifest.target.probeEvidence`，`env/mobile-inventory.json` 直接作为 `execution.py --inventory`。默认 `hostSlots` 为 `["local"]`；允许多台设备并行时，按主机能力补充槽位后再冻结。

模拟器和虚拟设备用于调试脚本，验收结论来自真机。

## App 安装与重置

- 探测报「未安装」「缺包」或「版本不一致」时，无匹配 `appPath` 按 [安装包路径](private-config.md#探测与补齐) 处理；已有匹配 `appPath` 时列出设备、App 和路径，取得同意后安装（Android `adb -s <id> install -r <apk>`；iOS 预签名 WDA 模式 `ios install --path=<ipa> --udid=<udid>`，Xcode 模式 `xcrun devicectl device install app --device <udid> <app>`），再重新探测。
- 默认 `noReset`，保留 App 数据与登录态，由用例自己登录或登出。清数据、卸载和 `fullReset` 每次单独征得同意。
- 用例需要干净登录态时，在用例内通过 App 界面登出，或用 `mobile_kit.restart` 冷启动。

## 启动与运行

```text
python3 <this-skill>/scripts/appium_server.py start <projectDir>/mobile-private.json <runDir>
# iOS 预签名 WDA 模式：用 go-ios 启动设备上的 WDA 并转发到 wdaLocalPort
python3 <this-skill>/scripts/wda.py start <projectDir>/mobile-private.json <runDir> --device <deviceId>
# 存在 <runDir>/network-rules.json 且已配置 proxy 时同启代理与设备指向（见 references/network.md）：
python3 <this-skill>/scripts/netproxy.py start <projectDir>/mobile-private.json <runDir>
python3 <this-skill>/scripts/devicenet.py set-proxy <projectDir>/mobile-private.json <runDir> --device <deviceId> --user-consented
cd <runDir>/harness && ~/.cache/argus/mobile-venv/bin/python -m pytest --mobile-private <projectDir>/mobile-private.json \
    --device <deviceId> --binding <binding.json> [--permissions manual]
# 结束时按逆序停止服务并释放运行临时文件（Android 与 iOS 通用，异常路径同样执行）：
python3 <this-skill>/scripts/cleanup.py <runDir> [--config <projectDir>/mobile-private.json --user-consented]
```

- 清理项与服务停止以 `cleanup.py` 及 `report` 门禁输出为准。通过的 attempt 的录屏在清理时删除，`gates/interaction-review.json` 引用的录屏保留；失败、出错、阻塞的录屏全部保留。iOS Xcode 模式的外部 `derivedDataPath` 跨 run 保留复用，避免重复编译 WDA。
- `wda.py start` 返回 BLOCKED 时按其 `diagnosis`、`hints` 与 `logRef` 排查；会重启设备或改设备设置的步骤（如开启开发者模式）先征得用户同意。
- 已有 Appium 服务会被复用并保持运行。服务日志在 `raw/appium/server.log`，代理日志在 `raw/network/proxy.log`。
- 每次 pytest 调用在 `raw/appium-results.json` 追加一轮记录；重跑失败用例即为新 attempt。
- 汇总为 `results.json`：`python3 <this-skill>/scripts/results.py <runDir>`。失败或出错的 attempt 指向 `evidence/<caseId>/diagnosis-<n>.md`，按 [失败诊断](../../argus/references/page-diagnostics.md) 写好后再跑 execution 门禁。

## 生命周期与权限

`mobile_kit` 提供：`to_background`（切后台再回来）、`restart`（杀进程冷启动，保留数据）、`open_deeplink`、`answer_permission`。

- `--permissions auto`（默认）通过 caps 自动授予权限，适合权限不是被测点的用例。
- 权限弹窗本身是被测点时用 `--permissions manual`，在用例里调用 `answer_permission(driver, platform, accept)` 显式点击，并断言拒绝后的界面。
- Android 会话运行期间自动暂闭系统横幅悬浮通知（`heads_up_notifications_enabled`），会话退出时按原值恢复。

## 定位、输入与列表

- `locate` 按 accessibility → id → uiautomator → predicate → classChain → xpath 顺序尝试，匹配多个即失败。RN 优先 `testID`/`accessibilityLabel`，Flutter 优先 Semantics 标签，原生优先 resource-id / accessibility identifier。Android `id` 按字面 resource-id 匹配，原生控件写完整的 `<appId>:id/<name>`，RN testID 原样写。
- 显式等待与收键盘：`wait_any`（多锚点）、`wait_gone`（消失）、`wait_until`（条件）、`hide_keyboard_if_shown`（仅可见时收起）。
- 文案、遮挡和对齐使用 `mobile_assertions` fixture，调用方式见 [机器断言](assertions.md#文案遮挡与对齐)；字号、行高与墨迹高度使用 `measure_typography` fixture，见 [视觉规则](assertions.md#视觉规则)。
- `edge_inputs(base, max_length)` 给出空、纯空格、首尾空格、换行、恰好上限、超上限和特殊字符输入；`set_clipboard` 写剪贴板、`paste` 粘贴（iOS 真机自动切 WDA 到前台写入再切回）。
- 长列表用 `collect_list`：按业务 ID 去重，`mode="scroll"` 用于无限滚动（连续 `settle_rounds` 轮无新 ID 判定到底），`mode="pages"` 用于翻页（跨页重复即记为 duplicates）。`reachedEnd` 为 false 表示轮数预算耗尽，按未完成处理。

## 证据

- Android 的 `screenrecord` 无法写入设备时，按[私有配置字段](private-config.md#字段)启用 `mjpegServerPort`，并让 runner 的 `PATH` 能找到带 `libx264` 的 FFmpeg，以保存无声 MP4。恢复旧 run 时，按 [Mobile 执行规划](../../argus/references/execution-planning.md#mobile-执行)核对录屏端口租约。
- 每个用例的录屏、失败截图、page source 与设备日志（logcat/syslog）存放在 `evidence/<caseId>/<轮次>/`，路径写进原始输出；失败或跳过记录同时写入 `foregroundApp`（实际与预期应用标识及是否匹配），Session 能力记录在 `raw/sessions/`。
- Toast：Android 先用 `read_toast` 读节点文本；读不到或在 iOS 上，截取出现时刻的截图交给 `vision` 子代理，按 [视觉检查](../../argus/references/agents.md#视觉检查) 判断。
