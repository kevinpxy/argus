# 本机配置与工作区

Argus 按本机单用户使用，所有配置与产物都在 Git 仓库之外。被测仓库只读：项目里的 Playwright 配置、fixture、依赖和锁文件保持原样，Argus 的执行配置始终在自己的 harness 中独立创建；项目配置只用于了解页面和业务断言。

## 每个 Agent 一份配置

配置保存在当前 Agent 根的 argus-model.json：Codex 为 ${CODEX_HOME:-~/.codex}/argus-model.json，Grok 为 ${GROK_HOME:-~/.grok}/argus-model.json，pi、Claude、agy、Cursor 的根目录按 [宿主适配](full-setup.md#宿主适配) 解析，`--runtime-dir` 可显式指定。字段见 [配置规范](config.md)。每次 Skill 启动显式读取此文件，Agent 原有的 config.toml、settings.json 和 AGENTS.md 保持原样。

## 运行产物

同项目的新任务按 [setup-argus 第 2 步](../SKILL.md#2-调用-ensure-run) 由 ensure-run 沿用项目身份和私有文件，只新增独立的 run 目录。产物根取 `--state-dir` > `ARGUS_HOME` > `${XDG_STATE_HOME:-~/.local/state}/argus`，必须位于任何 Git 仓库之外。

```text
<Agent根>/argus-model.json
<产物根>/projects/<projectId>/
  web-private.json
  mobile-private.json
  mysql-private.json
  runs/<runId>/
    argus-model.json
    manifest.json
    capabilities.json
    doctor.md
    cases/
    harness/
    evidence/
    results.json
    bugs.json
    publish.json
    report.md
  tables/bugs.csv
  tables/runs.csv
```

只创建实际需要的文件。脚本返回 configPath、projectId、workspacePath 和 runConfigPath，后续一律使用返回值。configPath 是唯一的持久配置，runConfigPath 是只读运行快照；同 ID 异内容的快照保持原样。配置文件权限 0600，工作区按敏感资料管理。

**项目身份。** 已有项目上下文（用户指定、已有 run 或测试上下文）优先，用 `--project-id` 复用。没有上下文时按当前工作目录分配：projectId 默认取目录名，冲突时加递增序号（如 `project-01`），不安全字符替换为连字符；以真实绝对路径的 SHA-256 指纹关联，分配在项目锁内完成。目录不要求是源码或 Git 仓库，换目录视为独立项目。已有项目沿用原目录和配置，历史按原样保留。

**run 身份。** runId 由 ensure-run 生成随机 UUID，每个独立任务唯一。同项目的宿主会话通过私有会话映射绑定到当前任务，重复调用返回原 run；Codex 自动识别会话，其他宿主传 `--session-id`，同会话开始独立新任务时加 `--new-task`。跨 Agent 恢复同一任务按 [恢复契约](../../argus/references/resume.md) 沿用原 runId 和目录。同项目的累计表跨 Agent 共享时使用发布锁，各 run 的快照和证据相互独立。

## Web 私有配置

`projectDir/web-private.json` 是该项目的 Argus 专用本机配置，由用户在本机填写。Web 的探索或执行阶段，ensure-run 在文件缺失时创建权限 0600 的空白模板，并在 `privateFiles` 返回绝对路径和缺失字段；已有文件保持原样。默认只需填写测试地址、用户名和密码：

```json
{
  "baseUrl": "",
  "accounts": {
    "default": {
      "username": "",
      "password": ""
    }
  }
}
```

公开页面无需账号时 `accounts` 设为 `{}`；多角色时按角色增加账号项，可加 `tenant`。默认只访问 `baseUrl` 的精确主机，确需跨主机跳转时再添加 `allowedHosts` 数组，目标仍需授权。运行前只检查文件位于仓库外、是权限 0600 的普通文件、字段完整且目标在授权范围；缺项时告知路径和字段名，等用户补齐。文件内容只供本机执行进程读取。

## 只读执行

运行前记录 Git 状态。在 workspacePath/harness 创建本 run 专用的 Playwright 配置与测试脚本，显式设置目标、账号引用、outputDir、reporter、trace、认证状态、缓存和浏览器 profile。执行进程从 `web-private.json` 读取目标及账号并在内存中传给 Playwright；项目的 .env、storageState、globalSetup 和共享浏览器会话都留在项目内。依赖安装在外部 harness 中，输出留在 harness。运行后核对 Git 状态与生成目录，用户已有的改动原样保留。

## MySQL 项目配置

MySQL 与 Web、Mobile 共用同一个 projectDir，使用 `projectDir/mysql-private.json`，由 projectId 隔离项目。执行时使用 host_config.py 返回的 projectDir；已有 run、Web 或 Mobile 上下文的 projectId 直接复用，用户指定的已有项目同样复用。上下文无法唯一确定且有多个候选时，展示可辨认的非敏感目标并请用户选择。项目切换只按用户的明确指定进行，凭据只在本项目内使用。

ensure-run 的执行阶段只报告 MySQL 配置状态。用户要求配置时，文件缺失才创建权限 0600 的空模板：`{"host":"","port":3306,"database":"","username":"","password":"","tls":{"enabled":true,"caFile":""}}`。用户在本机填写连接信息，Agent 只报告绝对路径和缺失字段名。按实际环境设置 TLS，启用时验证服务器身份，需要指定 CA 时填写 caFile。执行进程直接读取该文件，内容只留在文件中。缺少配置只表示 MySQL 尚未就绪，不需要数据库的用例照常执行。

**连接验证的时机。** 只在显式 setup 中首次配置完整、连接信息变更后，或用户明确要求测试连接时执行。普通测试准备和 doctor 只检查本地配置完整性。验证时用宿主提供的 MySQL 工具，没有时用已安装的 MySQL 客户端或私有环境驱动执行 `SELECT 1`，该查询只读。配置不完整为 `NOT_CONFIGURED`，连接失败为 `ERROR`，实际连接与查询成功才为 `READY`。连通性成功不代表账号只读；执行需要查库的用例前，由数据库侧确认账号只有目标表或视图所需的 `SELECT` 权限。

**验证记录。** 宿主在 `projectDir/mysql-verification.json`（0600）保存最近一次验证的 status、testedAt，以及配置文件和所引用 CA 文件的本地版本标识（绝对路径、inode、size、mtime_ns、ctime_ns），记录中只有这些元数据。检查前后版本一致才接受结果；无法证明版本未变时按待验证处理。setup 只在记录缺失、版本变化或用户要求时探测一次，失败保留 ERROR，用户明确重试后再验证。普通准备展示「配置完整，历史验证通过／待验证／历史验证失败」及时间，历史结果只作参考；运行时 SQL agent 仍要验证实际连接目标和只读授权。

旧的独立 MySQL 配置需用户指出后才处理：先确认其所属 Argus 项目和目标，再迁移到对应 projectDir，已有文件和原文件都保留，直到用户明确要求移除。

## 移动端私有配置

`projectDir/mobile-private.json` 保存移动端私有配置，仅在 mobile 路由时需要，格式见 [MobilePrivateConfig](../../argus/references/schemas.json)。先完成下面的探测与补齐，再运行移动端配置校验；用户拿到的是已经自动填好的文件，而非空白模板。

1. **复用已有配置。** 按 projectDir 读取已有 `mobile-private.json`，对照本次范围和用户已提供的信息，有效值直接复用，应用名称不作为必填项。当前目录没有配置时，只读枚举本机 Argus 项目目录中的移动配置，按已授权设备和应用标识匹配：唯一匹配时用 `ensure-run --project-id <已有ID>` 复用；多个匹配时比较已知目标和设备证据，仍有歧义只展示非敏感区别请用户选择；无匹配才引导补充。用户指出的已有配置或测试项目优先使用，凭据只在所属项目内使用。
2. **识别设备。** Android 用 `adb devices -l`，只考虑状态为 `device` 的真机，再用 `adb -s <serial>` 查询系统版本、已安装应用及版本。iOS 用已安装 Xcode 的设备工具，先看 help，枚举已配对真机并核对连接、信任状态和 UDID，只用真机。工具缺失、未授权、离线或未信任时给出对应指引，完成后重新探测。用户指定的设备优先；未指定且所选平台只有一台可用真机时自动填写 `platform`、`deviceId`；多台时展示型号与脱敏标识请用户选择。识别设备不代表允许安装、重置或清除数据。
3. **核对应用。** 已配置的 `appId` 是目标应用标识，在指定设备上核对安装状态和版本，通过后直接使用。只有 `appId` 缺失、对应不上已授权目标或与用户指定冲突时，才结合设备安装信息和可用的源码配置排查；无法唯一确定时只问缺失或冲突项。应用以确切标识匹配。系统版本和应用版本只留在受保护的探测证据中，配置只写 schema 定义的字段。
4. **安装包路径。** `appPath` 优先复用已有有效路径或用户提供的路径，有源码项目时再检查明确的构建产物目录。本机安装包存在、包标识一致、版本满足要求且候选唯一时自动填入绝对路径；设备上的 `codePath` 是另一回事。校验器要求安装包，缺失时说明原因，引导用户提供本机 APK/IPA 或生成产物；构建、下载和安装由用户决定。
5. **服务与账号。** `service.baseUrl` 只取已授权的测试环境配置或用户明确指定的地址，无法确定时请用户在私有文件填写完整测试服务 URL，并说明它用于业务 API 验证。需要登录时，用户在 `accounts` 中按 Web 的角色/租户格式自行填写，Agent 只给出文件路径和缺失字段名；无需登录时用空对象。移动端账号独立于 Web。已有 `credentialsRef` 保留以兼容旧配置，新配置用 `accounts`。
6. **写入。** 唯一且有证据的结果写入私有文件。新文件权限 0600；已有文件只补空字段，其他平台、目标与用户设置保持原样。已填值与实时探测冲突时列出冲突请用户选择。写前核对文件未被其他会话修改，原子保存并读回校验。
7. **剩余缺项。** 一次性给出简短清单，每项包含字段名、用途、无法自动确定的原因、获取方式和填写位置。非敏感选择可以在聊天中回答，由 Agent 写入；敏感值留在本机。只报告缺失、无效或与本次指令冲突的字段，未选平台的字段不阻断。缺项期间继续独立的只读准备，补齐后重新验证连接、应用与配置，校验通过才进入测试。

## 专用并发账号池

启用执行并行时，引导用户在现有 `web-private.json` 或 `mobile-private.json` 中本地编辑 `accountPools`，格式为角色 → 租户 → 账号数组，无租户用空字符串。文件保持权限 0600，密码只存在于这些文件和 runner 内存中。创建模板只增加空字段。

```json
{
  "accountPools": {
    "admin": {
      "tenant-a": [
        {"username": "", "password": "", "principalId": "", "loginPolicyVerified": false}
      ]
    }
  }
}
```

模板空值需本地补齐，或移除可选的 principalId 后再校验。principalId 是同一实际登录主体的稳定标识，Web/Mobile 用别名登录同一账号时填相同值。登录策略与身份映射验证通过后才把 loginPolicyVerified 设为 true，并在私有 run 留下不含凭据的证据；未知时为 false，调度保守串行。即使为 true，同一账号仍互斥。每个 worker 分配独立专用账号或完整角色组合，认证缓存各自独立。

旧 accounts 按角色和可选 tenant 继续可用，缺省 tenant 为空字符串。同一角色/租户存在 accountPools 时以池为准，空池表示该组合不可用；没有池的组合才用 accounts。池不足时降低并行数，需要登录却完全没有匹配组合时阻塞该任务。无需登录的任务标 requiresLogin=false，可用空 accounts。移动校验器和 execution.py 共用同一账号校验逻辑，错误信息只描述字段。

## 迁移

Web 配置旧名为 `playwright-private.json`。发现旧文件且 `web-private.json` 不存在时，先核对旧文件位于仓库外、是权限 0600 的普通文件，再原子重命名并保留内容和权限。两者同时存在时告知用户冲突并等待选择。

旧命名和人员目录只在明确的迁移操作中处理。核实当前 Agent 的旧模型和项目设置后合入 argus-model.json，已有新配置优先，项目设置合并到 projects 并保留其他项目。旧工作区整体迁出人员分层，历史证据与冻结内容保留；继续测试时新建 run 并引用历史来源。删除旧路径前核对备份、源文件未变化且目标内容一致；只处理当前 Agent 自己的文件，skills 根目录保持原样。
