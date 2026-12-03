# 模型映射与推理强度设置

本文只设置角色到模型的映射与推理强度，角色、任务与提示词见 [Argus 子代理绑定](../../argus/references/agents.md)；子 Agent 由 argus 按任务触发，在已授权且宿主具备能力时启动。

## 发现当前能力

从宿主的模型目录或工具的 model/effort 参数枚举取得可用模型、每个模型的强度档位、执行模式和图片能力；原生配置只说明声明的默认值，本轮实际值另需证据。可把结果整理成私有 model-catalog.json 传给 `--model-catalog`，只填有证据的值，ID 用宿主真实接受的 slug：

```json
{
  "schemaVersion": 1,
  "models": [
    {"id": "detected-model-id", "provider": "detected-provider", "efforts": ["low", "high"], "modes": ["delegate"], "capabilities": ["image-input"]}
  ]
}
```

当前映射以 `host_config.py doctor --format markdown` 为准（加 `--verbose` 看完整明细），无法观察的值为 unknown、不受支持项标「需重选」。会话的实际模型与强度只来自本轮元信息：Codex 由脚本读取会话记录的最后值并标明，显式传入的 `--session-model`/`--session-effort` 优先。

## 自定义映射

用户要求逐角色自定义模型时，按 [阻塞问答](interaction.md#工具选择) 逐轮提问，用 `host_config.py save --overrides` 保存：

1. 选择需要覆盖的任务角色及模型，其余继承当前会话。选项来自已发现的能力，用户另填的模型验证可用后才接受。
2. 选择默认推理强度：本次映射共同支持的档位、session（读取当前轮真实强度）或 model-default（不传强度）。
3. 只有用户需要不同强度时，再询问对应角色的覆盖值。

## 保存与执行

保存 roles 与 defaultEffort；角色的 effort 缺省时用 defaultEffort（初值 session），角色绑定整体替换。`inherit-parent`/`auto` 统一规范化为 mode=delegate、model=inherit-parent，表示继承当前会话，调用时省略 model 参数。示例档位需替换成实际发现值：

```json
{
  "schemaVersion": 1,
  "defaultEffort": "high",
  "roles": {
    "case_review": {"mode": "delegate", "model": "inherit-parent"},
    "script_generation": {"mode": "delegate", "model": "detected-model-id", "effort": "xhigh"}
  }
}
```

调用参数以 `dispatch.py` 输出的 card 为准，它已应用 [配置变更路由](../../decision-router/references/config-changes.md) 验证过的调整。delegate 用宿主子 Agent 工具（Codex 为 spawn_agent 的 model/reasoning_effort，Claude Code 为 Agent 的对应参数）。具体模型的 session 强度只用当前轮可靠元数据传入；只有最后记录值时，先问用户选固定强度还是 model-default。宿主不支持所需模型或强度、或策略禁止委派时，该角色 BLOCKED，主会话保持原模型。

恢复时沿用原冻结的角色策略：`inherit-parent` 和 `session` 在当前轮重新解析，明确指定的模型与强度保持原绑定。只更换协调者模型或宿主时沿用原 run，能力不足按 [恢复契约](../../argus/references/resume.md) 阻塞对应步骤。报告分别记录请求值、解析值和实际调用值。
