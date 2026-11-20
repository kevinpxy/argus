# 平台路由

Argus 在执行前选择 `web`、`mobile`、`both` 或 `insufficient_evidence`。用户明确的平台范围和直接调用的平台技能是硬约束，判断不能扩大授权范围。显式范围与项目证据冲突时，列出冲突并请求澄清。纯 API 场景继续走 Web Skill 的 API 路径，不启动手机。

读取项目入口、Android/iOS 工程、可执行产物和用户指定场景作为证据。两个平台工程同时存在，不等于用户授权同时测试。选择 mobile/both 时同时确定设备目标：`android`、`ios`、`both` 或 `insufficient_evidence`。

证据不足以确定平台或设备时先补项目证据；无用户回复且信息仍不足时标 `needs_clarification` 并暂停执行。

每次决定保存证据摘要、最终路由和理由。冻结路由与设备矩阵；恢复时校验项目、App、目标及设备指纹。`both` 分开执行和报告每个平台，汇总不能掩盖单端阻断。
