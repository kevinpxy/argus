# 配置规范

本文定义 argus-model.json 的字段与开关语义。文件位置和私有文件见 [存储规则](storage.md)，模型角色见 [模型映射](models.md)，提问方式见 [阻塞问答](interaction.md)。

## 结构与保存

当前 Agent 根只有一份 argus-model.json，本机单用户使用。顶层字段为 schemaVersion、roles、defaultEffort、execution、projects：模型角色与强度作用于当前 Agent，`projects.<projectId>` 保存目标、覆盖、表格与交付等项目设置。Playwright 目标及账号的执行来源是 [web-private.json](storage.md#运行产物)，与模型配置和运行快照分开存放。

写入只有两条路径，都经同一把锁读取、合并、校验并原子写入，其他项目和未修改的角色原样保留：

- `host_config.py ensure-run` 保存本阶段问题的回答，配置齐全后从最新持久设置写出新 run 快照。
- `host_config.py save` 保存用户确认的修改而不启动测试。`--overrides` 写顶层 roles/defaultEffort/execution，`--project-overrides` 写当前 projects 条目。

生效优先级为：当前 Agent 顶层配置 > 当前项目条目 > Skill 默认。顶层 execution 与项目同名字段冲突时，先和用户确认保存范围。继承别名规范化为 mode=delegate、model=inherit-parent，角色条目整体替换。快照随 run 冻结；已有 run 的调整走 [配置变更路由](../../decision-router/references/config-changes.md)，只作用于后续调用。

```sh
python3 <skill>/scripts/host_config.py doctor --host codex --project <仓库>
python3 <skill>/scripts/host_config.py save --host claude --project <仓库> --project-overrides <私有目标设置.json> --overrides <角色覆盖.json>
python3 <skill>/scripts/host_config.py ensure-run --host claude --project <仓库> --stage execute --platform web --session-id <会话ID>
```

用户通过结构化问答做选择，参数和私有输入文件由 Agent 生成。并发写入要求 Python 3.11+ 与 macOS/Linux POSIX 本地文件系统，条件不满足时自动持久化 BLOCKED。

## 人工用例评审开关

`execution.requireHumanCaseReview` 默认 `true`，缺少字段时同样开启。开启时生成用例后按 [人工用例评审门禁](../../argus/references/contracts.md#人工用例评审门禁) 等待人员批准。

关闭需要真实的用户授权记录，保存为后续默认值需要用户明确授权这一保存范围。每个 run 按 [评审证据契约](../../argus/references/case-review.md#本地证据契约) 关联关闭依据，持久化的 false 本身只是设置，授权以证据为准。关闭后其余已授权流程自动继续，来源核对、scripts 真实入口核对和安全门禁照常执行。开关随快照冻结，更改后的值从下一个 run 开始生效。

## Web 辅助选择

`execution.webAssistant` 取值 `none` 或 `ego`，缺省执行效果为 `none`。缺失字段与明确选择 none 是两种状态：仅 macOS 的 Web/both 探索或执行阶段会对缺失字段提问。回答保存为项目偏好并随新 run 冻结；它只记录选择，依赖就绪与安装授权按 [ego 引导](ego.md) 单独记录。

## 执行并发

`execution.parallelEnabled` 缺失或为 false 时，新 run 固定 executionConcurrency=1。用户选择启用后，引导其在本机私有文件准备 [专用并发账号池](storage.md#专用并发账号池)，并可填写正整数 `maxConcurrency` 作为上限。

上限优先级为 maxConcurrency > 旧 executionConcurrency > 旧 workers，无上限时依据实际资源；已有 workers=2 不等于并行授权，新默认也不注入 workers。generationConcurrency 独立计算。布尔开关严格校验，四个并发数值字段只接受正整数。实际 executionConcurrency 在资源与任务就绪后由 [共享调度规划器](../../argus/references/scheduling.md#新-run-执行规划必需) 计算并冻结到 queue/plan.json，运行中和恢复时都沿用该计划。

## 字段与验证

运行前由宿主补齐并校验以下字段，未知字段报错。目标、账户和发布设置只存在本机。

| 字段 | 约束 |
| --- | --- |
| schemaVersion | 固定 1 |
| host | 只在运行快照元信息中记录当前宿主 |
| roles | reasoning/generation/bug_analysis/vision；mode 为 delegate/api |
| defaultEffort / roles.*.effort | 默认强度与角色覆盖；取 session/model-default 或该模型实际支持的档位，各宿主用各自的级别；决策模型强度 N/A |
| delegate 模式 | 绑定 provider/model，先验证宿主模型委派 API 与授权，缺少时 BLOCKED |
| api 模式 | provider/model/protocol、baseUrl 与 baseUrlEnv 恰一、endpointPath 与 endpointPathEnv 恰一、认证环境引用；与 inherit 互斥 |
| vision | requires 包含 image-input，需要实测或可信的宿主能力证据 |
| prdPath | 用户指定、完整可读的实际文件，更换 PRD 需用户明确指定 |
| baseUrlEnv | 合法环境变量名，运行时解析后校验 allowedHosts |
| allowedHosts | 项目设置中的精确主机白名单；Playwright 私有文件省略时只允许 baseUrl 主机，显式填写时重定向每跳校验 |
| decision | 已停用。语义判断由宿主按 decision-router 规则完成，旧值忽略 |
| coverage | 已停用。规则覆盖由 `cases_tool.py lint` 要求每条规则有用例或写进 outOfScope，旧值忽略 |
| execution | workers 正整数，retries 0..1，资源与数据隔离实测；requireHumanCaseReview 布尔值，默认 true |
| execution.exploration | 可选；预算与缓存字段及默认值由 [探索工具](../../argus/scripts/exploration.py) 的 limits 校验，流程见 [探索契约](../../argus/references/page-diagnostics.md)；随 run 冻结，与 runner retries 相互独立 |
| bugPublisher | provider 与 method 分开；provider 为企微、飞书、其他实际平台或 local，method=auto/mcp/api/cli/browser/webhook/local，tableAction=create/existing/import；默认未启用，所选方式需能力验证 |
| delivery | mode=online/local/both，requiresReadback=true；本地也是正式交付，both 两边都要完成；onFailure=ask/local/stop，默认 ask；online/both 需要在线通道 |

环境变量名匹配 `[A-Za-z_][A-Za-z0-9_]*`。URL 只接受预期协议，并拒绝用户信息和 token 查询；执行目标限制在授权主机与路径。密钥以环境变量名引用，config 和输出中都只出现变量名；headers 只记录头名与 secretEnv 引用。

角色覆盖示例：generation 走独立 API 时指定 mode=api、provider、model、protocol=openai-chat、baseUrlEnv、endpointPathEnv、apiKeyEnv，其他角色保持 inherit-parent 子 Agent。委派沿用宿主现有认证。执行方式验证通过后才标为已切换。

doctor 需列出实际工具版本、targetFingerprint、testedAt 与证据路径；只发现二进制、配置项或模型名时标未验证。本包不含供应商专用 Laya、办公 CLI 或通用配置校验运行时，宿主按上表验证，未知协议 BLOCKED。

## Bug 记录设置

记录方式及回退以 [通道规范](../../bug-reporter/references/channels.md) 为准。method=auto 只在已验证的能力中选择。目标用 targetEnv 或非敏感 targetUrl 引用，含认证信息的 Webhook 只用安全引用。本地 CSV 输入和回执路径由 run 快照推导。记录方式的变更从新 run 开始，或在本次 manifest 中记录明确的回退选择。

传给 `save --project-overrides` 的本地表格设置片段如下，Agent 会把它写入 `projects.<projectId>`：

```json
{
  "schemaVersion": 1,
  "delivery": {"mode": "local", "requiresReadback": true, "onFailure": "ask"},
  "bugPublisher": {"provider": "local", "method": "local", "tableAction": "create", "enabled": true}
}
```

在线通道可选 method=mcp/api/cli/browser/webhook 或 auto，真实能力与权限验收后才执行。both 的在线部分走在线通道，本地表格由本地脚本维护。发布成功以读回回执为准；配置成功、LOCAL_NOT_VERIFIED 和 NOT_VERIFIED 都只是状态。
