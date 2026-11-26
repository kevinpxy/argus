---
name: cases-to-xmind
description: Converts an existing test-case Excel or CSV in prd-to-cases' default columns into an XMind mind map, keeping every cell verbatim and skipping case regeneration. Use when someone already has a cases Excel/CSV and wants it as XMind.
---

# 用例表转 XMind

目标：把已有的用例 Excel/CSV 直接转成与 [prd-to-cases](../prd-to-cases/SKILL.md) 同结构的 XMind，用例内容逐字保留，省去重跑用例生成。

## 1. 转换

```bash
python3 <本目录>/scripts/table_to_xmind.py <用例表.xlsx|.csv> [--out <目录>]
```

输入是 prd-to-cases 默认导出的表，或保留了默认表头的人工修改版，原文件直接传给脚本；隐藏列、合并单元格和列顺序由脚本识别。

按脚本输出处理：

- 缺少列：转述报错，请用户把表头改成默认列名后重跑；用例内容由用户决定，照原样转换。
- 同名 XMind 已存在：问用户是否覆盖，同意后加 `--force` 重跑。

完成条件：脚本输出转换摘要。

## 2. 交付

交付消息照转换摘要转述。CSV 只含用例主表，摘要里待确认与本轮不测为 0 属正常，需要时提示用户改用 Excel 转换。

完成条件：交付消息含摘要中的条数与文件路径。
