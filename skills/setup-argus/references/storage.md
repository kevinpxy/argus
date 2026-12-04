# 本机配置与工作区

Argus 按本机单用户使用，所有配置与产物都在 Git 仓库之外，项目内的 [产物视图](#产物视图) 副本除外。被测仓库只读：项目里的 Playwright 配置、fixture、依赖和锁文件保持原样，Argus 的执行配置始终在自己的 harness 中独立创建；项目配置只用于了解页面和业务断言。

## 每个 Agent 一份配置

配置保存在当前 Agent 根的 argus-model.json：Codex 为 ${CODEX_HOME:-~/.codex}/argus-model.json，Grok 为 ${GROK_HOME:-~/.grok}/argus-model.json，pi、Claude、agy、Cursor 的根目录按 [宿主适配](hosts.md) 解析，`--runtime-dir` 可显式指定。字段见 [配置规范](config.md)。每次 Skill 启动显式读取此文件，Agent 原有的 config.toml、settings.json 和 AGENTS.md 保持原样。

## 运行产物

同项目的新任务按 [setup-argus 第 2 步](../SKILL.md#2-调用-ensure-run) 由 ensure-run 沿用项目身份和私有文件，只新增独立的 run 目录。run 按用例方案（`--suite`，即需求或功能名）归组：同一需求的用例设计、各端执行和回归是同一方案下的兄弟 run，复用来源只在兄弟之间查找。产物根取 `--state-dir` > `ARGUS_HOME` > `${XDG_STATE_HOME:-~/.local/state}/argus`，必须位于任何 Git 仓库之外。

```text
<Agent根>/argus-model.json
<产物根>/projects/<projectId>/
  web-private.json
  mobile-private.json
  mysql-private.json
  performance-private.json
  security-private.json
  data-authorization.json  # 跨端造数的项目级授权，见 argus mysql.md
  suites/<用例方案>/runs/<runId>/
    run-config.json      # 运行快照（runConfigPath），只读
    manifest.json
    results.json         # 执行结果的唯一来源
    cases/               # 用例与评审原稿
    scripts/  harness/   # 生成的脚本与独立 harness
    gates/               # 设计门禁、用例评审、交互评审回执
    env/                 # probe、设备清单、capabilities.json、doctor.md
    raw/                 # runner 原始输出、探索计划、页面地图、sessions、appium/wda/network 日志
    evidence/<caseId>/   # 单条用例的前置记录、各轮截图录屏日志、diagnosis-<n>.md
    out/                 # report.md、results.<扩展名>、本地交付表、local-publish.json、publish.json
  tables/bugs.csv
  tables/runs.csv
  packages/            # 用户提供的 APK/IPA
  view/                # 关闭项目内视图或会话目录不是项目时的产物视图
```

projectDir 根目录只放上面这些条目，ensure-run 把其他条目列在 `strayEntries`。旧版平铺的 `runs/<runId>` 仍可按 runId 续接。run 内各文件的位置以 `scripts/run_layout.py` 为准；快照仍名为 argus-model.json 的旧 run 保持旧的平铺布局，不搬动，因为门禁回执的哈希锁定了其中的相对路径。

只创建实际需要的文件。脚本返回 configPath、projectId、workspacePath 和 runConfigPath，后续一律使用返回值。configPath 是唯一的持久配置，runConfigPath 是只读运行快照；同 ID 异内容的快照保持原样。配置文件权限 0600，工作区按敏感资料管理。

**项目身份。** 已有项目上下文（用户指定、已有 run 或测试上下文）优先，用 `--project-id` 复用。没有上下文时按当前工作目录分配：projectId 默认取目录名，冲突时加递增序号（如 `project-01`），不安全字符替换为连字符；以真实绝对路径的 SHA-256 指纹关联，分配在项目锁内完成。目录不要求是源码或 Git 仓库，换目录视为独立项目。已有项目沿用原目录和配置，历史按原样保留。

**run 身份。** runId 由 ensure-run 生成随机 UUID，每个独立任务唯一。同项目的宿主会话通过私有会话映射绑定到当前任务，重复调用返回原 run，传参见 [setup-argus 第 2 步](../SKILL.md#2-调用-ensure-run)。跨 Agent 恢复同一任务按 [恢复契约](../../argus/references/resume.md) 沿用原 runId 和目录。同项目的累计表跨 Agent 共享时使用发布锁，各 run 的快照和证据相互独立。

## 产物视图

run 目录面向机器和门禁，给人看的副本由 `publish_view.py <runDir>` 同步到产物视图；design、review、execution、delivery、report 门禁通过时自动同步，视图可删除后重新生成。端目录的执行结果、报告和失败证据都以 run 的 results.json 为准，run 还没有执行结果时只同步用例表。

```text
<视图根>/
  README.md                      # 全部方案与各端入口
  <用例方案>/
    用例-评审版(V版本).xlsx|.xmind|.csv   # 各端共用的唯一用例原稿
    ios|android|web|api/                # 该端最近一次全量执行
      执行结果.xlsx、测试报告.xlsx、report.md
      失败证据/<caseId>/                 # 只含未通过用例的截图、录屏、日志与诊断
      回归/<北京时间 YYYYMMDD-HHmm>-<runId前8位>/   # 只执行部分用例的回归或定向执行，每次一份
      历史/<北京时间 YYYYMMDD-HHmm>-<runId前8位>/   # 被更新的全量执行替换下的旧结果
```

全量与部分执行的判定、命名和归档以 `publish_view.py` 为准。

视图默认放在当前会话项目的 `<项目>/.argus/`，项目是否在 Git 中都一样，方便人直接打开查看。该目录自带内容为 `*` 的 `.gitignore`，在 Git 项目中不进入远程仓库。会话目录是家目录或文件系统根，或在本机配置页关闭 `viewInProject` 时，视图在 `projectDir/view`。快照缺少视图位置的旧 run 沿用同项目最新 run 记录的位置。日志、page source、原始结果等排查文件只留在 run 目录。

## 布局迁移

旧版平铺的 run 用 `migrate_layout.py` 归入用例方案。归组结果以预览输出为准，确认后加 `--apply`；`--view-root <项目>/.argus` 让迁移后的视图直接出现在项目里。`deliverables/`、`artifacts/` 等旧目录只在 `strayEntries` 中列出，由用户确认后自行删除。

```bash
python3 <setup-argus>/scripts/migrate_layout.py <产物根>/projects/<projectId> [--apply] [--view-root <项目>/.argus]
```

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

公开页面无需账号时 `accounts` 设为 `{}`；多角色时按角色增加账号项。`tenant` 只在被测系统是多租户（同一角色分属不同租户或组织）时填写，其他留空。同一角色需要多个账号见 [账号池](../../argus/references/execution-planning.md#账号池)。默认只访问 `baseUrl` 的精确主机，确需跨主机跳转时再添加 `allowedHosts` 数组，目标仍需授权。缺失字段与权限状态以 ensure-run 返回的 `privateFiles` 为准，目标授权由 web-e2e-test 执行时校验。文件内容只供本机执行进程读取。

旧版的 `playwright-private.json` 不再读取。项目目录里只有旧文件时，告知用户把内容填入新生成的 `web-private.json`，旧文件由用户自行删除。
