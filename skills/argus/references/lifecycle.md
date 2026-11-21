# 产物生命周期与测量

## 状态与路径

用例只有一份 `cases/cases.json`，`cases_tool.py lint` 查结构、`render` 生成 Markdown 与评审表；lint 报错即 BLOCKED，按报错修 cases.json。设计阶段不填 automationRef。

脚本生命周期是 Draft（Worker 独占目录中的源文件 `cases/scripts/<taskId>/<specFile>`）→ Validated（publish 门禁通过）→ Published（原子写入且 published.json 绑定哈希）。Validated 是当次对真实文件的检查结果，发布在同一把 run 锁内重新检查；Published 恢复时核验内容，异内容拒绝覆盖。脚本计划字段与共享模块见 [模块维护契约](script-modules.md)。

bind 从已批准的 `cases/cases.json` 生成 `execution-cases.json`，两者只有 automationRef 不同。执行、runner 和结果映射用派生用例，计划与人工审批仍绑定原文件，原文件保持不变。

## 命令顺序

所有命令使用实际 Skill 脚本绝对路径，RUN 指本次私有 run。

```sh
python3 phase_gate.py RUN --phase review
# 生成每个任务的源 spec 与 result.json 后，由协调者执行：
python3 lifecycle.py RUN publish TASK
# 所有脚本已发布后：
python3 lifecycle.py RUN bind
# 用真实 runner --list 写 cases/discovered.txt，再执行：
python3 phase_gate.py RUN --phase scripts
```

publish 在锁内调用 publish 门禁，也可单独 `--phase publish` 做全量预检。脚本先发布才能 discovery/E2E；测试报告与在线表格的发布在执行后。原子性按单个 spec 文件保证：中断在文件落盘与回执之间时，重复命令核验同内容后补齐回执；某个 task 发布失败不回滚已成功的 task。计划、输入或依赖哈希变化仍使关联阶段失效。

## 清理

Worker 的缓存只放 RUN/tmp/<taskId>/<attempt>/。协调者确认实际进程停止后，在该目录写 owner.json：`{"runId":"...","taskId":"...","attempt":1,"state":"stopped"}`，再执行：

```sh
python3 lifecycle.py RUN cleanup TASK --attempt 1
```

身份与所有权校验以脚本输出为准，目录已不存在时幂等成功。源文件、回执、harness、报告与证据不在清理范围；浏览器认证资源只有放在该任务临时目录、进程已停止且不再用于恢复时才清理，其他位置的资源保留并报告。文件权限不是恶意 Worker 的沙箱，宿主负责落实独占目录与停止写入。

## 计时与统计

计时只进报告，不阻断任何门禁。lifecycle.py 自动记录 publish/cleanup，`scheduler.py finish` 自动记录每个 attempt 的起止与 `workerSeconds`（`--usage <json>` 可附实测 token）。宿主生成和 runner 执行是外部阶段，用 `timing.py` 包装真实进程：

```sh
python3 timing.py RUN run --stage generation --exec <生成命令及参数>
python3 timing.py RUN run --stage execution --exec <runner命令及参数>
python3 timing.py RUN summary
```

宿主子 Agent 无可包装命令时，在调度开始/完成的真实时间记录同结构事件。每个操作只选一个计时边界，避免父子耗时重复计入；并发事件时长求和不是总墙钟。缺失统计为 unknown，不补零；Token 只有 provider 返回 total_tokens 时求和。宿主重试另记 contractErrorRetries。提速比例只来自同一输入、模型、目标和门禁的真实运行。
