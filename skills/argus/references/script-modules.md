# 脚本模块维护契约

适用于 Web/H5、Appium 脚本的规划、生成和修复。沿用目标平台语言、runner 及现有页面封装，不导入被测项目的认证状态或运行配置。

## 四类职责

| 职责 | 内容 | 边界 |
| --- | --- | --- |
| locator | 页面/组件元素定位描述，关联 page-map 条目和页面状态 | 来源为已验证地图或当场探针；不执行业务操作 |
| page | 登录、填写、提交等页面动作及必要等待，返回可观察状态 | 可验证动作就绪、页面到达；具体用例的验收结论留给 test/assertion |
| flow | 组合多个页面/API 动作，完成创建、提交、审批等业务流程 | 显式接收角色和数据、返回业务标识/结果；不隐藏最终业务断言或跨用例共享可变状态 |
| test / assertion | test 选择数据和路径、声明预期并调用真实断言；assertion 封装重复的业务核验 | 期望来自批准用例；断言调用须等待完成，不以探索观察改写期望 |

单次、简单脚本可内联，仍区分上述职责。多个用例重复同一页面动作时提取 page；重复跨页面流程时提取 flow；重复断言时才提取 assertion。定位器可集中在 page 内，无需单独 locator 文件。fixture 管理隔离和资源生命周期；DB helper 继续遵守独立 SQL agent 核验规则。

例如：两个用例共享 loginPage.login(account)，分别在 test 中断言允许登录或拒绝登录；创建→提交→审批被多例复用时才提取 flow，不能把整个业务验收塞入 loginPage。

## 任务与发布

脚本计划沿用 cases/scripts/plan.json。每个任务一个 specFile，相对 harness/tests，唯一写入者；共享文件也使用该字段。按需使用 pages/、flows/、assertions/ 等 runner 不自动发现的辅助文件名，具体扩展名和目录遵循平台惯例。

- UI 共享模块的定位证据取所有消费者所需页面状态的并集；使用消费者的真实 caseIds 做地图 check，不以共享任务的空 caseIds 发起检查。纯 fixture/API helper 无 UI 元素时说明原因。
- moduleRole：test、locator、page、flow、assertion、fixture、db-helper；省略时为 test，保持既有单文件计划有效。
- test 的 caseIds 非空；其余角色 caseIds=[]、discoveredTitles={}，不进入业务用例分母或生成虚假 runner 测试。
- dependsOn：直接导入的共享任务 ID；依赖必须存在、无环，任何模块均不依赖 test。共享模块可依赖其他共享模块。相对导入按发布后的路径编写。
- result.json.dependencyHashes：直接依赖 taskId → 已发布文件 SHA-256；无依赖可省略。消费者读取已发布模块及其接口，冻结这些哈希后再生成。协调者按相同依赖将任务接入 scheduler，依赖发布完成后才结束该生成任务。
- 其他回执字段和 publish/bind/discovery 顺序沿用生命周期契约。依赖先 publish，消费者再 publish；发布和 bind 均核对依赖源码、发布回执、正式文件及哈希快照。模块修改或缺失时阻断其消费者。

```json
[
  {"taskId":"login-page","moduleRole":"page","caseIds":[],"specFile":"pages/login.ts"},
  {"taskId":"login-tests","moduleRole":"test","caseIds":["C1","C2"],"specFile":"login.spec.ts","dependsOn":["login-page"]}
]
```

以上是 tasks 数组示意。消费者回执增加 dependencyHashes，例如 {"login-page":"实际已发布文件的 SHA-256"}；不填写占位哈希。

## 生成与变更检查

协调者在派发前登记共享接口、所有者和消费者，复用现有任务的 notesFile，不新增重复清单。每个 worker 完成后在 notesFile 记录：定位证据、内联/抽取依据、依赖接口、用例到业务断言调用的对应关系，以及真实语法/导入检查命令和结果。协调者核对重复操作是否共享、page/flow 是否混入用例预期、所有断言是否实际调用；无法确认时保留缺口，不仅凭 moduleRole 宣称分层合格。

发布后运行平台现有语法/导入检查及真实 runner discovery，确认辅助模块未注册多余测试。源码不支持静态检查时记录替代验证与限制。哈希门禁验证完整性，不验证函数语义；职责边界必须结合实际代码检查。

定位变化只修对应定位/page；操作变化修 page；流程变化修 flow；验收规则变化回到用例重新评审，再更新 test/assertion。共享模块变化按 dependsOn 传递闭包确定受影响消费者，重新检查、生成、发布并定向回归其 caseIds 和必需矩阵；不重放无关用例。已发布文件保留，不原地覆盖：建立新计划/任务和新输出路径，重建相应回执及绑定；计划哈希变化后重新校验全部回执，无关文件可核对后复用。保留首次失败和原断言意图。
