# 测试数据准备与回滚

业务差异全部写在 run 内的 `<runDir>/fixtures.json`，创建、删除和回读的业务调用写在 run 的 harness 里；`fixtures.py` 只提供通用的校验、前缀、校准、可见等待、登记和回滚。

## 1. 声明数据

```json
{
  "schemaVersion": 1,
  "fixtures": [
    {"id": "many-items", "cases": ["C-1", "C-2"], "data": "运行前缀下 60 条列表数据",
     "create": {"via": "api", "ref": "fixtures/create-items.md"},
     "cleanup": {"via": "api", "ref": "fixtures/delete-items.md"},
     "locks": [{"domain": "catalog", "scope": "tenant-a"}]},
    {"id": "approval-role", "cases": ["C-3"], "data": "Web 端新建的审批角色与流程配置",
     "create": {"via": "ui", "platform": "web", "ref": "fixtures/create-role-web.md"},
     "cleanup": {"undeletable": true, "reason": "只追加的流程配置记录"}}
  ]
}
```

数据库只读，造数与清理走真实业务流程，`ref` 指向 run 内说明操作步骤或接口的文件；`create.platform` 与已核对的造数计划一致，跨端造数按 [跨端造数任务](../../argus/references/execution-planning.md#跨端造数任务) 执行。字段校验以 `python3 <this-skill>/scripts/fixtures.py check <runDir>` 输出为准。

完成条件：`check` 输出 `VALID`。

## 2. 隔离

- 运行前缀：`make_prefix(exists)` 按 [运行前缀格式](../../argus/references/contracts.md#前置数据证据) 生成，`exists` 由 harness 查询目标系统是否已有数据使用它。前缀会进入名称匹配、相似度这类计算，参与计算的字段按第 3 节用带前缀的完整值校准，命中判断看登记的业务 ID，不看名称。
- 查询范围：用现有数据还是专用造数，按 [现有数据与专用数据](../../argus/references/contracts.md#前置数据证据) 判断；专用数据的名称带上面的运行前缀。
- 业务锁：多个 run 或设备会争用同一业务范围时，在 `locks` 声明。`fixtures.py locks --case <caseId>... <runDir>` 输出 `business:<domain>:<scope>`，写入执行任务的 `resources`，调度器据此互斥。

## 3. 计算值校准

阈值、分数、相似度这类由系统算出的值，用真实计算校准：

1. 准备若干带运行前缀、即实际要写入的候选值，`calibrate(candidates, evaluate, accept, algorithmVersion, prefix)` 用真实接口逐个试算，取第一个达标的输入。
2. `freeze_calibration` 把输入、观测值、算法版本和前缀冻结到 `fixtures/calibration.json`，边界用例使用冻结的输入。
3. 每次运行先用 `frozen_calibration(runDir, name, 当前算法版本, prefix)` 取值；返回空表示算法版本或前缀变了，重新校准。

## 4. 等数据可见

造数接口返回成功后，被测端可能因异步落库、搜索索引或缓存要过一会才能查到。用例开始前用 `wait_visible(find, timeout, interval)` 轮询：`find` 走用例读取数据的同一入口（列表、搜索或查询接口），命中登记的业务 ID 才返回。返回的 `attempts` 与 `waitedSeconds` 记入前置证据；超时时该前置未就绪，受影响用例记 blocked，并附最后一次查询结果。

## 5. 登记与回滚

- 每创建一条数据就 `Registry(runDir).register(fixtureId, kind, businessId)`；批量创建用 `register_batch`；删不掉的数据登记时带 `undeletable=原因`。
- 收尾调用 `rollback(delete, read_back)`，`delete` 与 `read_back` 由 harness 用真实业务流程（UI 或业务接口）实现；中断后可直接重跑。
- 回滚结果以 `fixtures.py report <runDir>` 为准，failed 与 isolated 原样写进报告。
