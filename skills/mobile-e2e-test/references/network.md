# 网络观测与故障注入

用 mitmproxy 记录每个用例的请求，并按规则注入延迟、超时、错误码和断连。代理注入的故障结论标注为「真机 + 受控网络」，与纯真机验收分开报告。并发与负载属于性能测试范围，这里只看单次交互。

## 1. 写规则

脚本生成阶段写出 `<runDir>/network-rules.json`，主机、路径和字段名来自本 run 的用例与配置：

```json
{
  "schemaVersion": 1,
  "observe": [{"name": "list", "host": "api.example.test", "path": "/v1/items", "method": "GET"}],
  "faults": [
    {"match": {"host": "api.example.test", "path": "/v1/items"}, "cases": ["C-2"], "status": 503},
    {"match": {"host": "api.example.test", "path": "/v1/items"}, "cases": ["C-4"], "onRequests": [1], "status": 503},
    {"match": {"host": "api.example.test", "path": "/v1/items/\\d+"}, "cases": ["C-3"], "delayMs": 3000}
  ],
  "redact": {"keys": ["memberNo"], "patterns": ["SN-\\d+"]}
}
```

- `path` 是完整匹配的正则，`method` 可省略。
- 每条故障只对 `cases` 中列出的用例生效，效果取 `delayMs`、`status`（可带 `body`）、`timeoutMs`、`disconnect` 之一。同一用例内只需对第 N 次请求注错（如先成功再失败、或先失败后重试成功）时，用 1 基整数数组 `onRequests` 限定生效序号；每次进入新用例自动重置计数。
- 超时类用例测的是 App 自身的客户端超时：先从被测源码或配置读出该接口的超时值（读不到就实测），让 `delayMs` 或 `timeoutMs` 大于它，断言等待窗口取客户端超时加余量。`timeoutMs` 到点由代理断开连接，比客户端超时短时测到的是断连，且 OkHttp 可能静默重发同一请求（记录里同一请求的参数与签名出现多次）。诊断「超时后仍在加载」前，核对观察时长已超过客户端超时。
- 令牌、Cookie、密码、账号、手机号和邮箱默认脱敏，`redact` 追加本 run 的字段名与正则；脱敏在写盘前完成。

## 2. 启动代理并指向设备

1. 确认 `mobile-private.json` 的 `proxy` 已按 `probe.py` 补齐，端口已登记进探测租约。
2. 观测 HTTPS 需要设备信任 mitmproxy CA，且 Android 7+（`targetSdkVersion >= 24`）测试包须通过 `networkSecurityConfig` 信任用户 CA（root 设备装入系统证书时传 `--system-ca`）。测试包未信任用户 CA 时保持 [只读与权限隔离](../../argus/references/contracts.md#文件与状态)，停止代理配置并按 `probe.py` 返回的 `userActionRequired` 与 [阻塞问答](../../setup-argus/references/interaction.md) 请用户选择：提供支持用户 CA 的新包、确认 `--system-ca` 或显式跳过代理（`--allow-missing-proxy`，相关用例保留 BLOCKED）。安装证书和改代理前向用户说明设备、改动项和恢复方式，取得同意；装好后把 `proxy.caInstalled` 设为 true。iOS 普通真机的 CA 只能由用户在设备上安装描述文件、输入锁屏密码并在「证书信任设置」里开启信任，脚本无法代劳，每台设备做一次。`caInstalled` 只是声明，iOS 以 `set-proxy` 的 HTTPS 探针为准：握手失败时输出 BLOCKED 并让 Safari 经代理从探针域名下载描述文件（地址以 `userActionRequired` 为准；Safari 会把 `mitm.it` 升级为 HTTPS 绕过代理，所以证书由探针域名的纯 HTTP 提供），按 `userActionRequired` 请用户完成安装与信任后重跑 `set-proxy`；期间保持代理设置，结束仍由 `clear-proxy` 恢复。
3. 按 [启动与运行](harness.md#启动与运行) 启动代理并指向设备，校验项与能力写入 `capabilities.json` 以脚本输出为准。代理仅拦截 `network-rules.json` 声明的主机，其余 HTTPS 流量直通（由 `netproxy.py start` 自动设置）。iOS 的 `set-proxy` 经 WDA 填写 Wi-Fi 代理，并用 Safari 先后以 HTTP、HTTPS 探测核对代理可达与 CA 信任，前提是 WDA 已在 `wdaLocalPort` 应答（预签名 WDA 模式先跑 `wda.py start`）且设备与主机同网；设置页文案与设备不符时补充 `scripts/iossettings.py` 的 `LABELS`。

## 3. 读取记录

harness 在每个用例开始时写入当前 caseId，请求与客户端 TLS 握手失败均记录到 `evidence/network/<caseId>.jsonl`，用例之外的流量记入 `_unassigned.jsonl`。测试脚本可直接用 `network_summary()` fixture 读取，或在命令行汇总：

```text
python3 <this-skill>/scripts/netproxy.py summary <runDir> <caseId>
```

按 `observe.name` 给出调用次数、各次参数、状态码和耗时；若发生证书不被信任或 pinning 导致的握手失败，额外返回 `_tlsErrors`。耗时起点是代理收齐请求，终点是代理收齐响应，不含设备渲染；界面响应时间另用 UI 时间点测量。

## 4. 切换网络

`devicenet.py network ... --mode offline|airplane|online --user-consented`，慢网用 `delayMs` 规则模拟。iOS 的 `offline` 是 go-ios 施加的 100% 丢包，系统仍显示 Wi-Fi 已连接；测「无网络」提示页用 `airplane`（经 WDA 切设置开关）。

## 5. 恢复

用例结束后按 [启动与运行](harness.md#启动与运行) 逆序清理（含异常路径）；`clear-proxy` 输出 BLOCKED 时请用户在设备上手动恢复并写进报告。
