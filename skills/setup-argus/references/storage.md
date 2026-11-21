# 本机配置与工作区

Argus 按本机单用户使用，所有配置与产物都在 Git 仓库之外。被测仓库只读：项目里的 Playwright 配置、fixture、依赖和锁文件保持原样，Argus 的执行配置始终在自己的 harness 中独立创建；项目配置只用于了解页面和业务断言。

## 每个 Agent 一份配置

配置保存在当前 Agent 根的 argus-model.json：Codex 为 ${CODEX_HOME:-~/.codex}/argus-model.json，Grok 为 ${GROK_HOME:-~/.grok}/argus-model.json，pi、Claude、agy、Cursor 的根目录按 [宿主适配](hosts.md) 解析，`--runtime-dir` 可显式指定。字段见 [配置规范](config.md)。每次 Skill 启动显式读取此文件，Agent 原有的 config.toml、settings.json 和 AGENTS.md 保持原样。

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

**run 身份。** runId 由 ensure-run 生成随机 UUID，每个独立任务唯一。同项目的宿主会话通过私有会话映射绑定到当前任务，重复调用返回原 run；Codex 自动识别会话，其他宿主传 `--session-id`，拿不到会话 ID 时用 `--run-id` 指定首次返回的 runId；同会话开始独立新任务时加 `--new-task`。跨 Agent 恢复同一任务按 [恢复契约](../../argus/references/resume.md) 沿用原 runId 和目录。同项目的累计表跨 Agent 共享时使用发布锁，各 run 的快照和证据相互独立。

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

旧版的 `playwright-private.json` 不再读取。项目目录里只有旧文件时，告知用户把内容填入新生成的 `web-private.json`，旧文件由用户自行删除。
