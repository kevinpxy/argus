# 模型映射与推理强度设置

本文是 setup 的模型选择阶段，只记录角色到模型的映射；子 Agent 在任务已授权且宿主具备能力时才由 argus 启动。角色按自动化测试职责划分。

## 发现当前能力

从本宿主的模型目录或工具 model/effort 参数枚举取得可用模型、每模型推理档位、执行模式和图片能力。原生配置只说明已声明的默认值，本轮实际值和独立调用能力另需证据。只读选定字段，配置原文和私有 OAuth 凭据都留在原处。

模型列表取本次发现值，截图或示例中的型号只用于说明格式。inherit-parent/auto 表示继承当前会话，持久化为 mode=delegate、model=inherit-parent，实际子 Agent 调用省略 model 参数。自定义 API 模型另做协议和能力验证。

宿主可将发现结果规范化为私有 model-catalog.json，传给 `--model-catalog`。示例只示意格式，名称替换为真实发现值：

```json
{
  "schemaVersion": 1,
  "models": [
    {"id": "detected-model-id", "provider": "detected-provider", "efforts": ["low", "high"], "modes": ["delegate"], "capabilities": ["image-input"]}
  ]
}
```

efforts/modes/capabilities 只填有证据的值，其余留空。模型 ID 与宿主枚举一致，不同 Provider 用宿主真实接受的唯一 slug。low/medium/high/xhigh/max/ultra、none/minimal/deep 等档位只在该模型实际支持时提供。

## 展示完整映射表

先读当前宿主本机的 argus-model.json，存在就作为当前选择，缺失时用默认继承。展示可用模型列表、当前角色表、来源，以及旧位置可迁移的配置。每个角色都单独列出：

| 角色 | 职责 | 模型/来源 | 强度 |
| --- | --- | --- | --- |
| reasoning | PRD 理解与复杂推理 | 本宿主当前选择或当前会话 | 默认强度或角色覆盖 |
| generation | 测试场景/代码生成 | 本宿主当前选择或当前会话 | 默认强度或角色覆盖 |
| exploration | 代码与配置路径探索 | 本宿主当前选择或当前会话 | 默认强度或角色覆盖 |
| bug_analysis | 复现与根因分析 | 本宿主当前选择或当前会话 | 默认强度或角色覆盖 |
| vision | 截图与视觉检查 | 当前选择；需验证图片输入 | 默认强度或角色覆盖 |

表中写实际模型名、执行模式、默认或覆盖的强度、解析后的值与缺口。无法观察的写 unknown，继承别名按别名展示。已不受支持的旧选择标「需重选」，等用户重新选择。

`host_config.py doctor` 的 JSON 含 modelMapping/defaultEffort/detectedModels，`--format markdown` 直接生成映射表；doctor 只读，`save` 才写入配置。Codex 优先读取当前 CODEX_THREAD_ID 对应会话文件最后一条 turn_context 的 model/effort，并标明这是最后记录值；调用者传入 `--session-model`/`--session-effort` 时以传入的本轮值为准。其他宿主传入可观察的本轮元信息。实际值只来自本轮元信息；会话记录未更新、缺失或有歧义时向宿主核实。

## 自定义映射的三轮问题

ensure-run 的 `model_mapping` 问题提供「全部继承当前会话」与「逐角色自定义」。选择自定义后按 [阻塞问答](interaction.md) 逐轮提问：

1. 映射方案：保留上表或采用建议映射、全部继承当前会话、逐角色自定义。推荐方案来自已发现能力，并保留已明确保存的选择；用户输入的额外模型验证可用后才接受。
2. 默认推理强度：展示本次映射共同支持的档位，以及可执行的 session/model-default。high 只在所选模型支持且符合用户偏好时推荐。session 读取当前轮真实强度，model-default 不传强度、由模型默认决定。
3. 是否逐角色覆盖强度：统一默认或指定角色。选择指定后，下一轮再问具体角色、模型与强度。

## 保存与执行

模型设置写入 schemaVersion、roles、defaultEffort。角色可带 effort，未设置时用 defaultEffort，初值为 session。角色绑定整体替换，切换 host/api 后只保留新绑定的字段。示例需匹配实际发现的档位：

```json
{
  "schemaVersion": 1,
  "defaultEffort": "high",
  "roles": {
    "reasoning": {"mode": "delegate", "model": "inherit-parent"},
    "generation": {"mode": "delegate", "model": "detected-model-id", "effort": "xhigh"}
  }
}
```

API 角色按 Provider 实际的 effort 参数编码，delegate 按宿主工具参数编码。pi 只接受 `Provider/模型ID:档位` 后缀串，由 dispatch.py 连同 Provider 拼好，会话模型未记录时该角色 BLOCKED。宿主不支持指定模型或强度，或当前策略禁止委派时，该角色标 BLOCKED，主会话保持原模型。

恢复时沿用原冻结的角色策略。`inherit-parent` 和 `session` 在当前轮重新解析，明确指定的模型与强度保持原绑定，用户要求的调整经配置变更路由通过后才生效。原快照的 `sessionEffective` 是创建时的记录，当前实际调用写入新的回执或 doctor.md。只更换协调者模型或宿主时沿用原 run，能力不足按 [恢复契约](../../argus/references/resume.md) 阻塞对应步骤。

每次调用按角色读取冻结配置，并应用原 run 中经 [配置变更路由](../../decision-router/references/config-changes.md) 验证的 model-adjustments.json 记录。dispatch.py 核对 runId、快照哈希、连续 revision、证据引用和可改字段，只应用通过的 revision，并在 card 中输出 `configRevision`（原快照为 0）与 `adjustmentRejection`（有拒绝时）。delegate 使用宿主子 Agent 工具，明确的模型传入 model 参数，inherit-parent/auto 省略 model 参数。Codex 使用 spawn_agent 的 model 和 reasoning_effort，Claude 使用 Agent 的对应参数，其他宿主使用已验证的等价调用。具体模型的 session 强度用当前轮可靠元数据显式传入；只有最后记录值而无法确认当前轮时，先询问固定强度或 model-default。API 按实际协议传参。

每次调用前按实际 model/effort 能力复验。报告分别记录请求值、解析值和实际调用值，modelMapping.executionStatus=NOT_INVOKED 表示尚未执行。最终展示保存位置和更新后的完整映射表，再进入后续已授权步骤。
