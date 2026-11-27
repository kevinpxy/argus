# 网络观测与故障注入

用 mitmproxy 记录每个用例的请求，并按规则注入延迟、超时、错误码和断连。代理注入的故障结论标注为「真机 + 受控网络」，与纯真机验收分开报告。并发与负载属于性能测试范围，这里只看单次交互。

## 1. 写规则

`<runDir>/network-rules.json`，主机、路径和字段名来自本 run 的用例与配置：

```json
{
  "schemaVersion": 1,
  "observe": [{"name": "list", "host": "api.example.test", "path": "/v1/items", "method": "GET"}],
  "faults": [
    {"match": {"host": "api.example.test", "path": "/v1/items"}, "cases": ["C-2"], "status": 503},
    {"match": {"host": "api.example.test", "path": "/v1/items/\\d+"}, "cases": ["C-3"], "delayMs": 3000}
  ],
  "redact": {"keys": ["memberNo"], "patterns": ["SN-\\d+"]}
}
```

- `path` 是完整匹配的正则，`method` 可省略。
- 每条故障只对 `cases` 中列出的用例生效，效果取 `delayMs`、`status`（可带 `body`）、`timeoutMs`、`disconnect` 之一。
- 令牌、Cookie、密码、账号、手机号和邮箱默认脱敏，`redact` 追加本 run 的字段名与正则；脱敏在写盘前完成。

## 2. 启动代理并指向设备

1. 确认 `mobile-private.json` 的 `proxy.host` 是设备可达的本机地址，端口已在探测租约中。
2. 观测 HTTPS 需要设备信任 mitmproxy CA。安装证书、设置代理前向用户说明设备、改动项和恢复方式，取得同意；装好证书后把 `proxy.caInstalled` 设为 true。
3. 启动：`mitmdump -s <this-skill>/scripts/netproxy.py --listen-host <proxy.host> --listen-port <proxy.port> --set argus_run=<runDir>`
4. Android 设置代理并回读：`python3 <this-skill>/scripts/devicenet.py set-proxy <mobile-private.json> <runDir> --device <id> --user-consented`。能力是否写入 `capabilities.json` 以脚本输出为准。iOS 由用户在 Wi-Fi 设置里手动配置，记录用户确认后再手动加入这两项能力。

## 3. 读取记录

harness 在每个用例开始时写入当前 caseId，请求记录写到 `evidence/network/<caseId>.jsonl`，用例之外的流量记入 `_unassigned.jsonl`。

```text
python3 <this-skill>/scripts/netproxy.py summary <runDir> <caseId>
```

按 `observe.name` 给出调用次数、各次参数、状态码和耗时。耗时起点是代理收齐请求，终点是代理收齐响应，不含设备渲染；界面响应时间另用 UI 时间点测量。

## 4. 切换网络

Android：`devicenet.py network ... --mode offline|airplane|online --user-consented`。慢网用 `delayMs` 规则模拟。iOS 的飞行模式和网络开关由用户手动操作。

## 5. 恢复

用例结束后执行 `devicenet.py clear-proxy ... --user-consented`，输出 BLOCKED 时请用户在设备上手动恢复，并写进报告。最后停止 mitmdump。
