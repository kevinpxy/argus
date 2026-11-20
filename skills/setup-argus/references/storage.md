# 本机配置与工作区

按本机单用户使用，不设置 testerId、用户 profile 或人员选择问题。被测仓库只读：不生成 .argus、探测脚本、个人配置或报告，不为本机浏览器/CDP/凭据修改项目 Playwright 配置、fixture、依赖或锁文件。Argus 的 Playwright 执行配置始终独立创建；项目配置仅供只读了解页面和业务断言，不导入或继承。

## 每个 Agent 一份配置

直接保存到当前 Agent 根的 argus-model.json：Codex 为 ${CODEX_HOME:-~/.codex}/argus-model.json，Grok 为 ${GROK_HOME:-~/.grok}/argus-model.json；pi、Claude、agy、Cursor 的根目录按 [宿主适配](full-setup.md#宿主适配) 解析。--runtime-dir 可显式适配安装位置。

该文件顶层保存 roles、defaultEffort、execution 和 projects。projects.<projectId> 保存该项目的环境、目标、覆盖、发布及交付设置；不同项目不会互相覆盖，但不再单独生成项目配置文件。每次 Skill 启动显式读取此文件，不改 Agent 原有 config.toml/settings.json/AGENTS.md。

## 运行产物

同项目新任务按 [新 run 复用入口](../SKILL.md#2-调用-ensure-run) 由 `host_config.py ensure-run` 沿用项目身份和私有文件，仅新增独立运行产物。下面按 cwd 分配身份的规则仅用于没有已有项目上下文的首次发现；新聊天目录变化不覆盖用户明确的项目身份。

根目录：--state-dir > ARGUS_HOME > ${XDG_STATE_HOME:-~/.local/state}/argus。配置与产物都必须在 Git 仓库外，不能用 .gitignore 隐藏污染。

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

只创建实际需要的文件。新项目的 projectId 默认使用项目目录名称；名称冲突时加递增序号，例如 `project-01`、`project-02`。名称中的不安全字符替换为连字符。以真实绝对路径的 SHA-256 指纹关联并复用该目录，分配在项目锁内完成。未指定项目时使用当前工作目录，不要求是源码或 Git 仓库；换目录视为独立项目。已有项目继续使用原目录和配置，不自动迁移历史。`--project-id` 可显式复用已有项目。runId 由 ensure-run 生成随机 UUID，历史 run 不重命名。同项目的宿主会话与当前任务通过私有会话映射绑定，重复创建返回原 run；Codex 自动识别会话，其他宿主须传 `--session-id`，同会话确需独立新任务时使用 `--new-task`。旧 run 不会自动绑定或迁移。每个独立任务的 runId 唯一；跨 Agent 恢复同一任务按[恢复契约](../../argus/references/resume.md)共用原 runId 和目录，不因 cwd、宿主或模型变化重新分配。跨 Agent 同项目共享本机累计表时使用发布锁，各 run 的快照和证据独立。配置文件 0600，工作区按敏感资料管理。

`projectDir/web-private.json` 是该项目的 Argus 专用本机配置，用户自行在此填写，不通过聊天收集值。Web 的探索或执行阶段，ensure-run 在文件不存在时创建权限 0600 的空白模板，并在 `privateFiles` 返回绝对路径与缺失字段；已有文件不得覆盖。默认只需填写测试地址、用户名和密码：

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

## MySQL 项目配置

MySQL 与 Web、Mobile 共用同一个 Argus projectDir，使用 `projectDir/mysql-private.json`，由现有 projectId 隔离项目。执行时使用 host_config.py 返回的 projectDir；已有 run、Web 或 Mobile 测试上下文的 projectId 直接复用。用户指定已有测试项目或配置时复用其 projectId；上下文无法唯一确定且存在多个候选时展示可辨认的非敏感目标并询问选择，不索取源码或项目目录。不从当前目录变化推断要切换已有测试项目，也不跨项目读取或复用凭据。

ensure-run 的执行阶段只报告 MySQL 配置状态，不创建文件也不连接。用户要求配置 MySQL 时，文件不存在才创建权限 0600 的空模板，已有文件不覆盖。模板：`{"host":"","port":3306,"database":"","username":"","password":"","tls":{"enabled":true,"caFile":""}}`。用户自行在本机填写连接信息；只报告绝对路径和缺失字段名，不在聊天索取或回显凭据，不从项目配置推断。按实际环境设置 TLS，启用时验证服务器身份；caFile 在需要指定 CA 时填写。执行进程读取配置，不复制到 run 快照、脚本、日志或证据。缺少配置只表示 MySQL 尚未就绪，不阻断不需要数据库的用例。

连接验证只在显式 setup 中首次配置完整、连接信息变更后，或用户明确要求测试连接时执行；普通测试准备和只读 doctor 仅检查本地配置完整性，不连接数据库，即使没有历史验证记录也不补做探测。符合验证条件时，用当前宿主提供的 MySQL 工具验证连接；没有专用工具时用已安装的 MySQL 客户端或私有环境驱动执行 `SELECT 1`。该查询只验证连通性，不修改数据库。必要依赖不可用时报告缺项；配置不完整为 `NOT_CONFIGURED`，连接失败为 `ERROR`，仅实际连接与查询成功才标 `READY`。连通性成功不证明账号没有写权限；执行需要数据库核验的用例前，由数据库侧确认账号仅有目标表或视图所需 `SELECT`，不授予写入、DDL 或存储过程执行权限。setup 的连接检查不代表后续用例都要查库。

宿主在 `projectDir/mysql-verification.json`（0600）保存最近一次连接验证的 status、testedAt，以及配置文件和所引用 CA 文件的本地版本标识（绝对路径、inode、size、mtime_ns、ctime_ns）；不保存凭据或配置副本，不提交 Git。检查前后版本一致才接受本次结果。setup 仅在记录缺失、版本变化或用户要求时探测一次；失败保留 ERROR，配置不变时不自动反复重连，用户明确重试后再验证。无法证明版本未变时按待验证处理。普通准备仅展示「配置完整，历史验证通过／待验证／历史验证失败」及时间，不把历史结果当作当前 READY。运行时 SQL agent 仍须验证实际连接目标和只读授权；历史连通性不替代业务核验。

旧独立 MySQL 配置不自动读取或合并；若用户指出已有文件，先确认其所属 Argus 项目和目标，再迁移到对应 projectDir。不覆盖已存在文件，不回显内容，保留原文件直至用户明确要求移除。

`projectDir/mobile-private.json` 保存移动端私有配置，仅在 mobile 路由时需要。格式见 [MobilePrivateConfig](../../argus/references/schemas.json)。先执行下述探测与补齐，再运行移动端配置校验；不要把空白模板直接交给用户填写。

### 移动端自动识别与缺项引导

1. 先按脚本返回的 projectDir 读取已有 `mobile-private.json`，逐项对照本次范围和用户已明确提供的信息，再只读探测本机连接设备。配置中的有效值直接复用；不得把应用名称当作额外必填项。无源码的会话工作目录变化会产生不同 projectId；当前目录没有配置时，先只读枚举本机 Argus 项目目录中的移动配置，按本次已授权设备和应用标识匹配，不输出账号或密码。唯一匹配时通过 `host_config.py ensure-run --project-id <已有ID>` 复用该配置；多个匹配时比较已知目标和设备证据，仍有歧义只展示非敏感区别并询问选择，不要求源码路径；无匹配才引导补充缺项。若用户指出已有配置或先前测试项目，使用对应工作区，不得因当前目录不同而忽略它或自行合并其他项目的凭据。Android 使用 `adb devices -l`，仅考虑状态为 `device` 的真机；通过显式 `adb -s <serial>` 查询系统版本、已安装应用及版本。iOS 使用已安装 Xcode 的设备工具，先查看其 help，枚举已配对真机并核对连接、信任状态和 UDID；不能用模拟器代替。工具缺失、未授权、离线或未信任时，给出对应的连接、解锁、授权或安装指引，完成后重新探测。
2. 用户指定的设备优先。没有指定且只有一台符合所选平台的可用真机时，自动填写 `platform`、`deviceId`。多台时展示型号与可区分的脱敏标识，让用户选择；不默认取第一台。设备连接只支持识别，不代表允许安装、重置或清除数据。
3. 已配置 `appId` 是目标应用标识；在指定设备上核对安装状态和版本，通过后直接使用，不再询问应用名称或重新确认身份。仅当 `appId` 缺失、无法对应已授权目标、或与用户明确指定的目标发生冲突时，结合设备安装信息及可用的源码配置排查；无法唯一确定时只询问缺失或冲突项。不能凭包名关键词猜测。系统版本和应用版本留在受保护的探测证据中，不向配置添加 schema 未定义字段。
4. `appPath` 优先复用已有有效路径或用户提供的路径，有源码项目时再检查明确的构建产物目录。仅当本机安装包存在、包标识与目标一致、版本满足本次测试要求且候选唯一时自动填入绝对路径。设备上的 `codePath` 不是本机安装包路径。当前校验器仍要求安装包；缺失时解释此要求，引导提供本机 APK/IPA 路径或生成产物，不自行构建、下载或安装。
5. `service.baseUrl` 仅复用已授权的测试环境配置或用户明确指定的地址。源码默认值、手机网络地址不能证明服务目标已授权。无法确定时引导用户在私有文件填写完整测试服务 URL，并说明用于业务 API 验证。需要登录时，在 `mobile-private.json` 的 `accounts` 中按 Web 的角色/租户账号格式由用户自行填写用户名和密码；只提供文件绝对路径和缺失字段名，不通过聊天收集或输出凭据。无需登录时使用空对象。执行进程读取该文件并在内存中使用账号，不自动复用 Web 账号。已有 `credentialsRef` 保留以兼容旧配置，新配置使用 `accounts`。
6. 将唯一且有证据的结果写入私有文件。新文件使用 0600 权限；已有文件仅补空字段，保留其他平台、目标与用户设置。已填值与实时探测冲突时列出冲突并引导选择，不静默覆盖。写前核对文件未被其他会话修改，原子保存并读回校验；内容不复制进快照、脚本、报告或日志。
7. 对剩余必填项一次性给出简短清单，每项包含字段名、用途、无法自动确定的原因、获取方式及填写位置。非敏感选择可在聊天中回答并由 Agent 写入；敏感值留在本机安全环境。已有有效配置和已识别字段不重复询问；仅报告缺失、无效或与本次明确指令冲突的具体字段，未选平台的字段不阻断。缺项期间继续独立的只读准备，依赖这些字段的执行等待补齐。补齐后重新验证连接、应用与配置，只有校验通过才进入测试。

公开页面无需账号时可将 `accounts` 改成 `{}`；多角色时按角色增加账号项，可加入 `tenant`。默认只允许访问 `baseUrl` 的精确主机；确需跨主机跳转时才添加 `allowedHosts` 数组，并仍须校验目标授权。文件只供本机执行进程读取，不复制进 run 快照、脚本、报告或证据，不打印内容。运行前只检查文件是仓库外普通文件、权限为 0600、字段完整且目标在授权范围；Web 配置缺失时给出文件路径和缺失字段名，等用户自行补齐；移动配置遵循上面的探测与引导流程。

脚本返回 configPath、projectId、workspacePath、runConfigPath；使用返回值，不从 cwd 拼目录。configPath 是唯一持久配置，runConfigPath 是只读运行快照。后续模型设置不改变已有快照，同 ID 异内容不可覆盖。

## 只读执行

运行前记录 Git 状态；在 workspacePath/harness 创建本 run 专用的 Playwright 配置与测试脚本，显式设置目标、账号引用、outputDir、reporter、trace、认证状态、缓存和浏览器 profile。执行进程从 `projectDir/web-private.json` 读取目标及账号，内存中传给 Playwright；不加载项目 .env、storageState、globalSetup 或共享浏览器会话。需要依赖就在外部 harness 安装，不通过 symlink 把输出回流到项目。运行后核对 Git 与生成目录，保留用户已有改动。

## 迁移

Web 配置旧名为 `playwright-private.json`。发现旧文件且 `web-private.json` 不存在时，先核对旧文件是仓库外权限 0600 的普通文件，再原子重命名并保留内容和权限。两者同时存在时不覆盖、不合并凭据；告知用户文件冲突并等待选择。

旧命名和人员目录只按明确迁移操作处理，不保留为并行活动配置。核实当前 Agent 的旧模型/项目设置，合入 argus-model.json；已有新配置优先，项目设置合并到 projects，不丢其他项目。旧工作区整体迁出人员分层，历史证据与冻结内容保留；旧快照不能当新 Argus 可执行配置，继续测试应新建 run 并引用历史来源。

删除旧路径前核对备份、源文件未变化和目标内容一致，不读取或复制其他 Agent 的凭据。不宽泛回滚项目改动，不清空 skills 根目录。

## Bug 交付

按 [通道规范](../../bug-reporter/references/channels.md) 选择 online/local/both、新建/复用/导入、工具和权限回退。所有方式都需 Bug 与每次运行汇总读回；本地是正式选项，online/both 未满足时不冒充成功。失败只补发布，不重跑业务。CSV/Excel 和证据在本机工作区，不能把本地路径当他人可访问的在线 URL。

## 专用并发账号池

启用执行并行时，引导用户在现有 `web-private.json` / `mobile-private.json` 本地编辑 `accountPools`，格式为角色 → 租户 → 账号数组；无租户使用空字符串。保持普通文件权限 0600，密码仅在这些文件及 runner 内存中，不能进入聊天、生成提示、计划、快照、报告、trace 或其他证据。创建模板只增加空字段，不覆盖已有配置。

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

模板空值需本地补齐或移除可选 principalId 后才能校验；principalId 是同一实际登录主体的稳定标识，Web/Mobile 使用别名登录同一账号时填写相同值。只有已验证登录策略与身份映射才把 loginPolicyVerified 设 true，并在私有 run 留不含凭据的证据；未知使用 false，调度保守串行。即使 true，同账号仍互斥，不依赖多登录容忍度。每个 worker 分配独立专用账号或完整角色组合，不共享认证缓存。

旧 accounts 按角色和可选 tenant 继续可用，缺省 tenant 为空字符串；同一角色/租户存在 accountPools 时以池为准，空池表示该组合不可用，不回退旧账号。没有池的组合才使用 accounts。池不足降低可并行数；需要登录却完全缺少匹配组合时阻塞该任务。无需登录的任务明确 requiresLogin=false，可使用空 accounts。移动校验器和 execution.py 使用同一账号校验逻辑，校验错误不打印配置内容。
