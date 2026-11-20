# 完整 setup 与诊断

只在用户显式要求 setup、重配、切换默认模型、reset 或 doctor 时进入。新 run 的日常准备走 [新 run 复用入口](../SKILL.md#新-run-复用入口)。范围来自用户请求；未限定范围才执行全部步骤。

解析或保存配置读 [配置规范](config.md)，收集选择读 [阻塞问答](interaction.md)，模型阶段读 [角色映射与推理强度](models.md)，宿主发现读 [适配说明](hosts.md)。

## 1. 识别宿主与配置来源

- 从当前会话元信息识别宿主，不从模型名猜。区分配置默认模型和会话实际模型。
- 先运行 `python3 <setup-argus>/scripts/host_config.py --help`。`--host` 选实际宿主，`--runtime-dir` 或原生环境变量确定 Agent 根目录，`--state-dir`/`ARGUS_HOME` 只控制产物根。
- 初次只读发现不加 `--init`。脚本只探测已知用户级候选，结果是 candidate；宿主核对 managed/user/project/profile/env/启动覆盖后，可按低到高顺序多次传 `--config`，Codex 可用 `--profile`。agy 的 JSON 候选需用已安装版本验证。无法读取的会话模型记为 unknown。
- 返回 BLOCKED 时依据 stage、reason 和本地脱敏证据排查。

## 2. 收集选择

- 默认路径是运行 `ensure-run --stage execute --platform <范围>`（范围未知时先结构化询问 Web、移动端、两者或仅 API），它只返回尚未保存的设置，包括模型映射、人工用例评审、执行并行、ego 辅助和 Bug 记录通道，按 [阻塞问答](interaction.md) 逐轮收集。
- 用户要求修改已保存的设置时，ensure-run 不会重问。按 [问答顺序](interaction.md#问答顺序) 只问要改的项，校验后用 `--init --config-only` 加 `--overrides`（roles/defaultEffort/execution）或 `--project-overrides`（项目设置）保存；二者接受私有 JSON 文件路径或不含敏感信息的内联 JSON。使用实际 schema，本地记录为 `delivery.mode=local` 与 `bugPublisher.localFormat=csv`。
- 模型选择收到后校验模型、每模型强度、执行模式和图片能力；`--model-catalog` 传宿主发现值，`--session-effort` 传本轮真实强度，`--format markdown` 生成完整映射表。
- reset 或切换模型只更新当前 runtime 的所选覆盖，已运行快照不变，需重验时使用新 runId。API Key 只保存环境变量名或安全引用。

## 3. 验证所选能力

只验证用户选择且当前范围需要的能力；未选项标 SKIPPED。

- Web：按 [Playwright 安装引导](playwright.md) 检查 Node.js/npm、隔离 harness 内的 Playwright 和浏览器；选了 ego 时按 [ego 辅助引导](ego.md) 检查。目标与账号文件按 [存储规则](storage.md) 由用户自行填写。
- 移动端：按存储规则识别设备与应用、补齐私有配置，再按 [Appium 安装引导](appium.md) 检查依赖。
- MySQL：报告当前项目配置状态；用户要求配置时按 [MySQL 项目配置](storage.md#mysql-项目配置) 创建模板，连接验证按其中条件执行。
- TLC：按 [TLC 安装引导](tlc.md) 只读探测 Java 11+ 与 `tla2tools.jar`，安装留到实际启用形式化验证时。
- Bug 记录通道：本地 CSV/Excel 在本轮临时目录验证创建、写入与读回；在线通道只读核对身份、目标和权限，未能证明写权限标未验证。k6/sysbench/ZAP 按需探测。
- 版本、help、样例与退出码是证据，found-not-verified 不能标 READY；缺少组件先取得安装授权再安装并验证。可并发执行互不依赖的只读检查。

## 4. 展示结果

按 [结果展示与产物边界](report.md) 展示配置状态表、路径表与模型表。完成条件：选中能力有真实证据或明确 BLOCKED/UNSUPPORTED，未选项 SKIPPED；未调用验证不能报模型切换成功。

## doctor

只读诊断：不弹选择、不保存、不创建私有模板、不安装或升级、不连接数据库、不触发下载。展示默认与角色覆盖、请求与解析值、执行缺口，以及各依赖的现有安装状态，结论标题用「Argus 诊断结果」。
