# Playwright 安装与验证

仅在本次范围包含 Web/H5 自动化时执行。配置和脚本在 Argus 仓库外的 `workspacePath/harness`，依赖在 `~/.cache/argus/web-harness`，不改被测仓库的依赖、配置、锁文件、浏览器数据或全局 npm。

1. 探测 `node --version`、`npm --version`、共享缓存中的 `@playwright/test` 版本，以及所选浏览器是否已安装。版本要求按所选 Playwright 版本的[官方安装说明](https://playwright.dev/docs/intro)核对；执行配置只来自 Argus 私有文件。
2. 浏览器按本次授权矩阵选择；未指定时使用 Chromium。只安装缺少的 Playwright 包和所选浏览器，复用兼容的现有版本，不自动升级已有组件。没有可复用版本时，从官方文档确认兼容的稳定版本并记录实际版本。
3. 有缺项时列出版本、安装位置、所选浏览器和用途，按 [阻塞问答](../../setup-argus/references/interaction.md) 取得安装授权；已有同范围授权时继续。拒绝时将 Web 执行标记为 `BLOCKED`，并保留已存在的环境。
4. 授权后把 `@playwright/test` 装进按版本分开、各 run 共用的缓存：`npm install --prefix ~/.cache/argus/web-harness/<版本> @playwright/test@<版本>`，再链接到本 run：`ln -s ~/.cache/argus/web-harness/<版本>/node_modules <workspacePath>/harness/node_modules`。浏览器用 `npx playwright install <browser>` 装到 Playwright 默认的共享缓存。操作系统依赖缺失时列明具体依赖；需要管理员权限的安装交由用户处理，不运行 `sudo`。
5. 用 `npx playwright --version` 和 `npx playwright install --list` 核对实际版本与浏览器，再在 harness 中启动并关闭所选浏览器做 smoke check。退出码和脱敏输出只记为内部证据，面向用户按 [面向用户的表述](../../setup-argus/references/interaction.md#面向用户的表述) 汇报结论；全部通过才标 READY，任何一步失败标 `BLOCKED`。

smoke check 的临时脚本、浏览器 profile 和输出按 setup 产物边界清理；保留共享缓存中的依赖和必要诊断证据。

该检查只证明 Playwright 运行环境可用，不证明目标站点、账号或业务用例可执行。浏览器包名与安装参数以当前 Playwright CLI 的 `install --help` 为准。
