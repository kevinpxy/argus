# 列表对账与视觉规则

## 列表对账

UI 采集到的列表与接口在同一参数下返回的列表逐项对账：

1. 用 `collect_list` 滚动收齐全部 UI 业务 ID 存为 JSON（断言包含、排除、状态覆盖、条数或排序时均须收齐全部记录）；用相同筛选、排序和账号调用接口，存原始响应。
2. 在 run 内写映射文件，说明两边列表位置与 ID 字段：

   ```json
   {"ui": {"items": "items", "key": "id"}, "api": {"items": "data.rows", "key": "id"}}
   ```

3. 执行：

   ```text
   python3 <this-skill>/scripts/compare.py <ui.json> <api.json> --mapping <mapping.json> --out <runDir>/evidence/reconcile/<caseId>.json
   ```

   报告内容以脚本输出为准。接口顺序不代表展示顺序时加 `--no-order`。

完成条件：输出 `MATCH`；`MISMATCH` 时报告即为失败证据。

### 列表未变化与未重新查询

验证「只改输入、不点搜索时列表保持原样、不发新查询」这类预期，用两类证据：`network_summary()` 中对应 `observe` 的调用次数没有增加，以及操作前后用 `collect_list` 采集的完整业务 ID 列表一致。屏幕上可见的卡片会随滚动、回收或键盘弹出而变化，只能作佐证；仅可见卡片不同、请求次数和业务 ID 列表都未变时，不判产品失败。

## 主动观察用户操作

即使 PRD 只写了业务结果、主断言已通过，也要观察用户完成任务的过程。

1. 从用户原有状态开始，记录意图和动作。脚本需要收起控件、重试或重置才能继续时，先保留绕行前的画面。
2. 根据刚看到的状态，选一个最能验证疑点的相邻动作。例如用户返回后，刚才的选择应如何呈现？在授权和预算内用可逆操作验证，保存前后证据；需要额外写入或预算耗尽时记下待核点。
3. 协调者将动作与脱敏画面交给[视觉检查](../../argus/references/agents.md#视觉检查)，结合实际输入和状态变化核实影响。必要时安全复现。按[缺陷归因](../../bug-reporter/SKILL.md#1-分类并复现失败)处理，个人样式偏好单列为建议。

**完成条件。** 设备释放前，协调者在 `evidence/interaction-review.json` 记录所观察的路径和缺口。同一设备、路径和状态可合并记录，逐次查看各自的画面。回执按下例填写，校验以 execution 门禁输出为准。

```json
{"schemaVersion":1,"reviews":[{
  "reviewer":"观察者","scope":"设备、路径与状态","attemptHashes":["对应 attempt 的 resultHash"],
  "actions":["选择地点后查看营业时间并返回"],"observations":["返回后仍显示刚选的地点，见录屏 00:12"],
  "evidenceRefs":["evidence/cases/C1/本次执行/video.mp4"],"status":"normal","limitations":[],"findings":[]
}]}
```

发现疑点时用 `findings`，每条发现填写 `observation`、`evidenceRefs` 和 `status`。待复核记 `pending`；确认后记 `confirmed`，用 `bugFingerprint` 关联[同一缺陷](../../bug-reporter/SKILL.md#2-记录缺陷信息与指纹)。关键过程无法核实时记 `unreviewable`，在 `limitations` 写明缺失的画面或动作。报告沿用待核描述和限制原文。

## 文案、遮挡与对齐

生成脚本时，把已批准预期中需要逐字比较、完整可见或对齐的部分绑定到 `mobile_checks`，序号取批准预期在 `assertions` 数组中的零基索引。一个预期涉及多行、多字段时，每项分别调用同一序号；先执行到被测状态再取值。

```python
@pytest.mark.case("TC-001")
@pytest.mark.mobile_checks((0, "exact_text"), (1, "unobscured"), (1, "aligned"))
def test_form(driver, mobile_assertions):
    # 在此完成批准用例中的操作，并重新定位当前状态的控件。
    mobile_assertions.exact_text(0, label, "需求规定的完整文案")
    mobile_assertions.unobscured(1, [label, input_box], keyboard=keyboard_bounds)
    mobile_assertions.aligned(1, [label, input_box], edge="center_y", tolerance=2)
```

- `exact_text` 的期望取批准文案原文，保留标点与空格。
- `unobscured` 的 `viewport` 取实际内容区，`occluders` 传可能盖住目标的其他控件。验输入后展开时，确认键盘可见后直接点击，观察 App 是否自行收起键盘；键盘仍可见时传实测的 `keyboard`。可滚动选项在滚动到它时核对。矩形 `{x, y, width, height}` 与元素使用同一坐标系。
- `aligned` 比较同一记录中受影响的标签或值。按设计选择边或中心，`tolerance` 使用 Appium 坐标单位。控件合并、需要核对文字基线或缺少实测边界时，保留触发瞬间的画面交[视觉检查](../../argus/references/agents.md#视觉检查)，机器断言结果以 runner 为准。

## 视觉规则

有颜色、尺寸、间距等视觉断言时，执行前确定并写进 run：

- **基线来源**：设计稿的文件与版本、页面或切图名称。
- **颜色**：设计色值（如 `#1A73E8`）和容差，默认每个 RGB 通道 ±8；截图取样避开抗锯齿边缘。
- **尺寸换算**：设计稿逻辑像素按设计宽度换算。Android dp = 设计 px × 360 ÷ 设计宽度，iOS pt = 设计 px × 375 ÷ 设计宽度；再按设备密度（`adb shell wm density` / 设备 scale）换算成截图像素，容差 ±1 dp/pt。
- **基线设备**：选与设计宽度最接近的已授权真机，记录型号、分辨率和密度；其他设备只断言布局关系。
- **字号测量**：字号、行高与截图墨迹高度使用 `measure_typography` fixture（封装 `mobile_kit.measure_typography`），传入字段名与预期 dp，结果自动写入该用例的 attempt 证据。

截图判断交给 `vision` 子代理，按 [视觉检查](../../argus/references/agents.md#视觉检查) 提供原图或裁剪图与上述数值；业务状态断言仍然必需。
