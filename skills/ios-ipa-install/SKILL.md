---
name: ios-ipa-install
description: 免 Xcode 将用户指定的 IPA（被测 App 或预签名 WDA）保留数据安装到 USB 连接的 iPhone 并核对版本。用于安装 IPA、预装 WDA 或换设备重装；范围止于安装与版本核对，构建、签名、发布与业务验收交给对应流程。
---

# iOS IPA 安装

目标：用户指定的 IPA 以保留数据的方式装到选定 iPhone，装后版本与包内一致。沿当前对话解析“上述 IPA”；缺少路径时请用户提供，旧会话里的路径先确认仍存在再用。工具统一用 go-ios（命令 `ios`，macOS、Windows、Linux 通用）。

## 1. 确认产物、签名和设备

- 检查 IPA 存在、非空，记录绝对路径、修改时间及 SHA-256。
- `ios` 缺失时说明用途并征得同意后执行 `npm install -g go-ios`，再用 `ios version` 核验。
- 执行 `ios list` 取得已配对设备 UDID。列表为空时让用户用数据线连接、解锁并在手机上点“信任”；Windows 需安装 Apple Devices（或 iTunes），Linux 需 `usbmuxd` 服务。连接变化后重新执行。
- 只有一台设备且用户未指定时选它；多台时用 `ios info --udid=<udid>` 列出型号请用户选择。
- 运行签名预检：

  ```bash
  python3 -I <this-skill>/scripts/ipa_check.py "<absolute-ipa-path>" --udid <udid>
  ```

  `status` 为 BLOCKED 时按 `reasons` 报告并停止，需要的新包或重签由开发提供。`isWDA` 为 true 时记下 `bundleId`，供 `prebuiltWDABundleId` 使用。

完成条件：预检 INSTALLABLE，且唯一目标设备已确定。

## 2. 保留数据覆盖安装

执行 `ios install --path="<absolute-ipa-path>" --udid=<udid>`。等待这一次安装进程退出，记录退出码和输出后再决定下一步。

失败时按实际错误处理：

| 错误证据 | 下一步 |
| --- | --- |
| `ApplicationVerificationFailed`、签名或描述文件无效 | 重跑预检核对签名类型与 UDID；需要重签时请开发处理 |
| 版本降级、bundle 冲突 | 报告冲突；卸载会删除数据，取得明确授权后才执行 `ios uninstall <bundleId> --udid=<udid>` |
| 设备未配对、锁屏、断开 | 返回第 1 步设备确认；连接状态改变后重试 |
| 存储不足、用户取消 | 报告设备侧原因；不清空用户数据 |

完成条件：退出码为 0，且 `ios apps --udid=<udid>` 中该 `bundleId` 的 `CFBundleShortVersionString`/`CFBundleVersion` 与预检版本一致，否则报告失败或结果未知。

## 3. 回报

给出 IPA 路径、签名类型、设备型号与 UDID、安装后的版本。首次运行企业签名包前，提醒用户在“设置 > 通用 > VPN 与设备管理”信任该企业开发者；装的是 WDA 时，提醒运行它还需开启开发者模式。用户仅要求安装时到此结束，明确未验证启动和业务功能；要求运行或自动化验证时，再进入 [mobile-e2e-test](../mobile-e2e-test/SKILL.md)。

完成条件：回报包含上述各项，且明确写出已验证到哪一步。
