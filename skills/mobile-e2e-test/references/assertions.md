# 列表对账与视觉规则

## 列表对账

UI 采集到的列表与接口在同一参数下返回的列表逐项对账：

1. 用 `collect_list` 采集 UI 业务 ID 存为 JSON；用相同筛选、排序和账号调用接口，存原始响应。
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

## 视觉规则

有颜色、尺寸、间距等视觉断言时，执行前确定并写进 run：

- **基线来源**：设计稿的文件与版本、页面或切图名称。
- **颜色**：设计色值（如 `#1A73E8`）和容差，默认每个 RGB 通道 ±8；截图取样避开抗锯齿边缘。
- **尺寸换算**：设计稿逻辑像素按设计宽度换算。Android dp = 设计 px × 360 ÷ 设计宽度，iOS pt = 设计 px × 375 ÷ 设计宽度；再按设备密度（`adb shell wm density` / 设备 scale）换算成截图像素，容差 ±1 dp/pt。
- **基线设备**：选与设计宽度最接近的已授权真机，记录型号、分辨率和密度；其他设备只断言布局关系。

截图判断交给 `vision` 子代理，按 [视觉检查](../../argus/references/agents.md#视觉检查) 提供原图或裁剪图与上述数值；业务状态断言仍然必需。
