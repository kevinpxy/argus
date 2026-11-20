# 按复杂度调度影响探索

由宿主执行本流程，不新增角色或后台服务。索引和探索 worker 派发冻结的 generation 角色；合并冲突与义务判定派发 reasoning。影响探索在场景冻结前进行，与后续用例生成分开，两者可以共用 generation 绑定。项目源码、文档及既有用例只读，不执行业务测试或数据库核验。

## 1. 决策表

决策表 `cases/decision-table.json` 适用于任意业务，分两步成表。探索前只从本轮来源提取决定行为的条件变量、取值和约束，作为探索任务书的核查项（例如某个角色或动作在源码里是否还拆成子类型），不逐格裁定、不跑门禁。代码探索（`light`/`deep`）完成后，把会改变流程或状态的子类型按下文映射回轴的取值，再逐格裁定并跑门禁；`none` 模式在影响分析后直接成表。分母同时来自需求来源和代码中真实存在的分支，不先按来源定格、探索后再整表返工。示例只演示结构；业务名称、角色、状态、操作及预期均从当前输入提取。

### 定义变量和取值

- 一条决策轴是一个会改变适用性、业务结果或关键副作用的条件变量，写入 `dimensions[].name`。逐条回查 PRD、接口契约或已确认业务规则；代码只证明分支存在，不自动成为业务预期。主体、状态、输入、配置时点、权限、操作顺序、并发和边界仅作发现提示，按实际业务选择。
- `dimensions[].values` 是该变量在本轮范围内的离散取值或等价类，至少两个且不重复。同一轴使用同一判定口径，取值互斥并覆盖来源规定的范围；数值与时间按规则边界划分。父类别和其子类型不并列成互斥取值。缺失、空值或异常值仅在会影响规则时加入。
- 固定前置放进 fixture；操作结果写进 `expected`；不影响决策的界面检查单独写场景。三者都不作为额外轴参与相乘。存在不同快照时点或先后顺序时，把条件中的时点写清。
- `family` 和 `axes` 是可选分类与引用元数据，不增加组合，也不要求逐族声明或补豁免。真正参与相乘的只有 `dimensions` 中的变量及其 `values`。
- 仅合并有证据表明条件、结果及副作用等价的取值。业务耦合条件分别保留并交叉检查；取值之间有约束时，先保留组合，再按约束裁定，不能把依赖关系当成独立性证明。**谨慎收敛无关轴**：只有当省略某条轴后**前置条件、触发角色、执行流转链及持久化记录均完全无差异**时，才允许在决策表用通配行加 `sameOutcome` 收口为代表用例；**严禁**用 `sameOutcome` 折叠不同操作主体/角色差异，或折叠源码中已有不同执行链路/阶段的子类型。

### 组合和裁定

若第 i 条轴的取值集合为 Vᵢ，则候选组合为 V₁ × V₂ × … × Vₙ，格数为各轴取值数相乘。每格从每条轴各取一个值。例如文件格式两类、输入内容两类，共 2 × 2 = 4 格。以下示例假定来源已确认两种格式的导入与校验规则，四格分别绑定独立场景：

```json
{"dimensions": [{"name": "文件格式", "values": ["CSV", "JSON"]},
                {"name": "输入内容", "values": ["字段完整", "缺必填字段"]}],
 "rows": [{"values": {"文件格式": "CSV", "输入内容": "字段完整"},
           "status": "covered", "scenarios": ["SCN-01"],
           "expected": "导入 CSV 并创建业务记录",
           "sideEffects": ["新增本次导入的记录"], "notExpectedToChange": ["已有记录保持不变"]},
          {"values": {"文件格式": "JSON", "输入内容": "字段完整"},
           "status": "covered", "scenarios": ["SCN-02"],
           "expected": "导入 JSON 并创建业务记录"},
          {"values": {"文件格式": "CSV", "输入内容": "缺必填字段"},
           "status": "covered", "scenarios": ["SCN-03"],
           "expected": "拒绝导入 CSV，指出缺失字段，现有记录保持不变"},
          {"values": {"文件格式": "JSON", "输入内容": "缺必填字段"},
           "status": "covered", "scenarios": ["SCN-04"],
           "expected": "拒绝导入 JSON，指出缺失字段，现有记录保持不变"}]}
```

- 每格裁定 `covered`、`not_applicable`、`out_of_scope` 或 `unknown`。规则已明确的拒绝、校验失败和非法转换也需要场景，可标 `covered`；只有来源约束证明组合不可达或规则不适用时才标 `not_applicable`。来源缺失用 `unknown`，范围外用 `out_of_scope`，两者不能互换。
- 同一条件片有共同依据时可写进 `defaults`。`rows` 与 `defaults` 共同参与匹配，限定轴最多的规则优先；显式行不天然优先于默认规则。两条同样具体的规则命中同一格时阻断，不按书写顺序选择。
- `not_applicable`、`out_of_scope`、`unknown` 可少写轴，未写的轴表示匹配该轴全部取值。`covered` 建议写全坐标，为不同有效组合分别绑定场景；同一场景实际落到同轴多个互斥取值时阻断（例如 CSV 的成功导入场景不能替代 JSON 的成功导入场景）。**非对称展开与条件作用域（`activeWhen`）约束**：（1）仅当某条 `covered` 分支下被省略的轴**不改变前置状态、操作主体、执行路径与任何持久化/展示副作用**时，才可在该 `covered` 行省略该轴并在 `sameOutcome` 中**逐轴点名**说明不受影响；（2）**操作主体轴**（`family: "subject"` / `collapsible: false`）仅应收录同一决策点真正互斥触发分支的主体，勿把一次性的配置角色或全流程共用的下游步骤发起人混入同一主体轴；除 `guardBranch: true` 外禁止用 `sameOutcome` 吞掉主体差异；（3）对于**仅在特定前提下才生效的存量枚举轴**（例如仅在关闭状态下才生效的旧策略、或仅在特定前置分支下才触发的子规则），必须在 `dimensions[]` 或 `expansions[kind="subtype"]` 上声明 `"activeWhen": {"条件轴": "触发取值"}`：在满足 `activeWhen` 的分支上强制展开并禁止吞并，在**不满足 `activeWhen` 的分支上允许用 `sameOutcome` 合并为单行**，严禁全局笛卡尔硬乘出几十条重复标题克隆行！
- 适用证据仍无法确定规则时，在 `rows` 或 `defaults` 写 `status: unknown`、`risk` 和 `reason`。会改变验收判定填 `affectsAcceptance: true`，影响无法确定时可省略该字段。已有证据表明不影响判定时填 `affectsAcceptance: false`，在 `reason` 说明依据并写 `assumption`，由 `expand` 落进 `cases/assumptions.md`。其余未知项按 [待确认事项契约](pending-items.md) 处理，含历史未声明 `affectsAcceptance` 的未知项。**严禁以“待确认/未决”为由在 covered 行中生成伪断言**：如果某一维度组合存在业务争议或待确认，应将其裁定为 `status: unknown`（并进入待确认事项），或者在基线工作假设明确的前提下给出清晰可验证的判定预期；绝对禁止在 `covered` 的 `expected` 中写入“确认前不采用唯一预期/不以XX作通过条件/只核对XX”等逃避断言的元文字！同时，存在争议时应提炼为 1~2 个典型代表场景，严禁把争议维度与无关正交维度继续全局笛卡尔硬乘产生大量重复的“xx冲突”用例！
- `covered` 必填 `scenarios`（一条以上）和 `expected`（可通过页面、接口响应、数据或事件核验的结果，必须是确定性断言，禁止防御性元语言）；其他状态写清来源约束、范围依据或未规定原因。关键副作用、不应变化的对象和禁止转移分别写在 `sideEffects`、`notExpectedToChange`、`illegalTransitions`。
- `expansions` 按 [展开四类](#展开四类) 记录实际发现，无关类别可省略；不是固定业务对象清单。
- 检查完整组合，不用二维抽样替代多条件耦合分支。`not_applicable` 从覆盖率分母扣除，`out_of_scope` 与 `unknown` 保留为未覆盖；越界签署沿用覆盖检查的 `reviewer` 与 `approvalRef` 要求。当前决策表门禁最多 1200 格；超出时先按有依据的等价类收敛或将子类型直接细化并入所属父维度取值（`valueMap`），不能删掉影响结果的变量，也不能用覆盖检查的 `--allow-large-matrix` 绕过此门禁。

探索完成、子类型映射回轴之后，在场景冻结前跑分母门禁，不通过就不冻结场景：

```text
python3 <prd-to-cases>/scripts/decision_table.py check <runDir>
```

用例合并后由同一张表展开组合矩阵，矩阵是决策表的投影，不手改：

```text
python3 <prd-to-cases>/scripts/decision_table.py expand <runDir>
```

`coverage_check.py` 会核对矩阵是否就是决策表的展开；两张表各写一套结论时阻断。决策表登记过的 `unknown` 有风险和合并口径，不算矩阵缺口；没登记的 `unknown` 仍然阻断。

### 展开四类

`expansions` 记录界面、子类型、选择分支及对象标识的展开依据。**启用代码探索（`light` 或 `deep`，即存在 `cases/exploration.md`）时，`expansions` 必须包含至少一条 `kind: "subtype"` 核查记录**（支持多条不同 `parent` 的 `subtype`），否则 `decision_table.py check` 与 `verify_all.py --draft` 直接阻断。其余无关类别可以省略。

- `surface`：来源点名的页面、弹窗、表单上，每一条可见文案、随选项变化的说明、可填字段、字数上限、按钮各占一个场景。`object` 写这个界面的名字。这些项不作为轴去乘角色。
- `subtype`（**有代码探索时必填**）：对 PRD 中作为条件轴出现的存量业务概念（对象/动作/角色/状态），在源码中定点检索枚举/常量定义及其真实调用分支。`light` 模式写出 `cases/exploration.md` 后运行 `python3 <prd-to-cases>/scripts/subtype_probe.py <runDir> --scan`，将存量枚举写入 `cases/exploration/subtypes.json`（每条含 `parent`、`values`、`evidence`、`usageSites`、`differsIn: "flow_or_state" | "same_flow" | "display_only" | "out_of_scope"`；非 `flow_or_state` 均需写 `sameFlowReason` 并提供非定义 `usageSites`，`out_of_scope` 另附可解析 `outOfScopeRef`）。`decision_table.py check` 与 `phase_gate.py` 会直接对照 `<runDir>/baseline` 与 `cases/acs.json` 核验：凡基线逻辑代码中按取值产生控制流/状态分支的子类型**严禁自标 `same_flow` / `display_only` 跳过，也严禁借「本期不修改该机制本身」或「特定前置条件下沿用旧规则」为由篡改为 `out_of_scope`**（若在特定条件下才差异生效，请标 `flow_or_state` 并用 `activeWhen` 限定作用域；仅当 PRD「明确不做」条款直接点名排除且未命中 AC、或属跨模块未闭环 `handoffId` 时才可标 `out_of_scope`，且未附 `reviewer`+`approvalRef` 签署时须进入 `cases/notes.json` 待确认事项）。在 `expansions[kind=subtype]` 中，`flow_or_state` 必须通过原生 `values`、`valueMap`（如 `{"CODE": "业务维度取值"}`，支持一对多列表细化 `{"ADD_SIGN": ["前加签处理人", "后加签处理人"]}`）或同分支等价类 `equivalenceClasses`（至少保留 2 类）映射并展开到 `dimensions`（推荐直接细化并入原所属维度取值，或配合 `activeWhen` 仅在触发分支展开；禁止多对一合并折叠，也禁止在 `out_of_scope` 上用 `sameOutcome` 掩盖）。检索后确无拆分，`evidence` 以 `检索无命中` 开头并写检索范围；整表所有维度均为原子取值时写 `waiver` 说明已核查范围。
- `both-arms`：每个用户选择都要和每个会改结果的原因交叉。`choice` 是选择所在的轴名，`arms` 是该轴上的取值，`cause` 是另一条轴上的取值。原因单独成一个取值。
- `identity`：规则依赖对象标识定位时，按来源定义会改变结果的定位状态，至少两个取值。例如存在与不存在；改名、替换或过期只有在来源区分其结果时才单列。无定位分支时省略此项，固定对象放进前置。

```json
"expansions": [
  {"kind": "surface", "object": "数据导入页", "items": [{"name": "支持格式说明", "scenario": "SCN-12"}]},
  {"kind": "subtype", "parent": "文件格式", "values": ["CSV", "JSON"], "evidence": "ImportFormat.java:12"},
  {"kind": "both-arms", "choice": "文件格式", "cause": "缺必填字段", "arms": ["CSV", "JSON"]},
  {"kind": "identity", "target": "映射模板", "values": ["存在", "不存在"]}
]
```

以上片段展示可选字段，按当前来源选择实际条目；涉及原对象定位时，需把对应取值补入本业务的维度。除单独成场景的界面项外，展开项取值必须出现在 `dimensions` 里。已有用例时，界面项的 `scenario` 必须被某条用例引用，一项一个场景。`decision_table.py check` 校验已声明条目的结构和引用，不要求补齐四类。

## 2. 决定探索方式

先根据需求形态与源码情况在 `manifest.json`（或 `cases/impact-analysis.json`）确定 `explorationMode`，避免对独立新需求空转重型全量扫描：

| 模式 | 适用场景 | 产物与门禁 |
|---|---|---|
| `none`（纯 PRD） | 无源码项目、纯新增独立功能且 PRD 已含完整 AC、或仅需快速出评审表 | 跳过基线 worktree 与代码检索，直接基于 PRD 产出 `impact-analysis.json`（含 `obligations`）与决策表；不要求 `exploration.md` 与 `timing.exploration`；须在 `manifest.explorationNoneReason` 写明理由，design 门禁会提示派生组合与存量子类型未纳入覆盖 |
| `light`（轻量摸底，默认推荐） | 有源码仓库的常规新需求或局部改动 | 1~2 分钟定向检索回答**三件事**：① PRD 提及的“沿用现有规则”现状是什么（**注：`main` 基线尚未实现本期新需求属于正常预期，严禁以“基线代码没有新字段/新枚举/新流程”或“旧实现与新 PRD 不同”为由向需求方提伪业务疑问**）；② **PRD 涉及的存量业务对象/动作/状态在源码中有哪些枚举或实现子类型**，运行 `subtype_probe.py <runDir> --scan` 辅助核查并写入 `cases/exploration/subtypes.json`（含 `usageSites` 与 `differsIn`），由基线源码校验与 `decision-table.json` 的 `expansions[kind=subtype]`（支持 `valueMap` / `equivalenceClasses`）对账；③ 有哪些跨模块调用方/消费者可能受影响（仅把真正的跨模块范围或存量风险写进 `handoffs`，无论 `receiver` 是否填模块名，设计阶段未闭环的 `handoffs` 均经 `notes_check.py` 强制进入待确认事项）。同时写出简明 `cases/exploration.md`，不强制六维全矩阵与队列计时。light 只依赖 PRD 原文的符号名，与 AC/需求整理并行：交给子 Agent 探索，主 Agent 同时整理 AC；墙钟 3 分钟，到点以 `partial` 回执交出已命中结果，缺口由主 Agent 补查，不再串行等待 |
| `deep`（深度六维 + 隐式状态机） | 存量核心链路改造、跨模块共享状态/并发/重试/回调/定时任务、资金账务，或 PRD 规则高度缺失冲突 | 冻结 `main@SHA` detached worktree，按对象×六维矩阵 + 隐式状态机扫描执行完整探索、运行 `verify_evidence.py` 与 `assemble_baseline.py impact`，并走 `scheduler.py` 队列计时 |

`light` 与 `deep` 均按 [生产基线规则](impact-analysis.md#冻结生产稳定业务基线) 只读 `main@SHA` detached worktree，禁止修改源码或切分支；回执、计划与产物写入 `runDir` 独占目录。页面地图与接口路径定位统一后移至第 4.2 阶段（人工评审通过后的脚本生成前），不在设计阶段强制产出前后端证据包或要求用例每步绑定旧代码行号。

在 `deep` 模式下，至少存在两个可基于当前快照独立读取证据的就绪任务时，按[统一派发规则](../../argus/references/scheduling.md#所有子-agent-的派发规则)并行探索。只有一个就绪任务、单槽位或预算限制时采用单 Agent 并记录原因；依赖证据不足时先继续发现，保留 unknown，不能把未发现当作简单或不相关。暂不可拆分时追踪至可拆分边界，出现独立就绪任务即补位。单 Agent 仍完整执行六维检查。

主 Agent 根据来源定位、调用链和任务输出核对依赖相关性、规则支持及义务等价；证据不足先补证据，未决冲突保留待确认，不新增语义评分或重评门禁。

索引只依赖 PRD 原文里的对象、方法和契约名，不等来源提取与清单核对结束。索引墙钟 3 分钟，到点交出已命中的 `文件:行号` 和未命中符号。按下文的基线定位规则取得调用路径和带行号的源码窗口。`deep` 模式的探索任务在该对象的行号写入任务书之后才派发。索引和探索派发前运行 `python3 <argus>/scripts/dispatch.py <runConfigPath> generation`，只传它打印的非 null 参数。generation 绑定为宿主已发现的快速模型，effort 取该模型关闭思考的档位；目录里没有关闭档时用它列出的最低档。不在任务书里另写模型名。已派发的 worker 保持原模型。

### 基线内代码定位

1. 首次检索、恢复或派发前，协调者确认本轮冻结记录的 `baselineRef=main`，基线目录的实际路径就是冻结的工作树根目录，`git -C <baseline> rev-parse HEAD` 等于 `baselineSha`，且受 Git 跟踪的文件没有改动。校验失败时标记 BLOCKED。协调者和 worker 只检索该提交跟踪的源码，证据路径解析后必须仍在基线目录内。
2. 只有基线根目录内有独立的 `.codegraph/`，且有可核验的构建记录证明该索引来自这个工作树的 `baselineSha`，才调用一次 `codegraph_explore`。显式设置 `projectPath` 为基线工作树的绝对路径，`query` 写相关符号。用基线文件核对返回的路径、行号和源码再入证据。禁止使用父目录、原检出或其他工作树的索引，也禁止复制或链接这些索引。
   基线工作树冻结后立即在后台运行 `codegraph index <baseline>`（只在基线目录内生成独立 `.codegraph/`，并把 `baselineSha`、时间写入构建记录），与 PRD 提取并行，使后续探索可直接使用索引；仍不得复制或链接其他目录的索引。
3. 索引缺失、来源不明、查询失败或结果无法核对时，跳过该索引，通过 `git -C <baseline> grep -n` 定位符号，再从同一工作树读取必要行段。未命中的符号记录为基线内未找到，禁止切换到当前分支、开发分支或测试分支补查。记录本轮使用的定位方式及跳过索引的原因。

## 3. 派发只读任务

主 Agent 在本 run 的 `cases/exploration.md` 记录方式、依据、来源指纹和任务清单。按业务对象或依赖链拆分；接口调用、数据消费者、异步链路、契约与权限可以成为任务边界，六个维度仍由主 Agent 逐对象核对。每个任务明确任务 ID、起点、负责范围、来源定位、跨任务交接对象和完成条件。所有已知依赖都有负责人；主 Agent 负责尚未归属的边界。

**隐式状态机扫描（必须执行）**：在扩展场景前，`find all of the implicit state machines in my app`。这是六维分析的**横切检查方法**，不是新增第七维；每个发现的状态或转移必须归入现有的 `data`、`inflight`、`lifecycle`、`permission`、`side_effect`、`ordering` 中，不能另建一套不受矩阵约束的结论。扫描范围限定为变更对象及其调用链、数据消费者和外部事件；不要只查名为 `status`/`state` 的字段或显式状态枚举。凡是由字段组合、布尔开关、时间/任务存在性、权限、事件、回调、重试次数、数据是否存在、页面步骤或接口先后顺序共同决定行为的，都视为候选隐式状态机。对每个候选状态机列出：状态（含初始、终态和异常/恢复态）、触发器、守卫条件、动作/副作用、持久化位置、异步/重试/并发入口、允许与禁止的转移，以及转移后的可见结果。沿调用链追踪所有写入者、读取者和外部事件，特别检查“状态已改变但没有单一 status 字段”的流转；无法证明完整性的部分登记为 `unknown`/`handoff`，并绑定到对应六维检查，不得因没有显式状态枚举而跳过。将发现的状态机和转移作为场景扩展输入，至少覆盖每条会改变业务结果的转移、非法转移、重复触发/重试、恢复/补偿和终态后的操作。完成条件是：每个变更对象都有隐式状态机扫描结论，或有带检索边界和理由的 `not_applicable`；每个结论都能映射到六维矩阵，且所有未知转移已登记。

按[共享调度的规划规则](../../argus/references/scheduling.md#规划)平衡独立业务边界、预计工作量和启动成本，并在 exploration.md 记录分组依据、槽位和预算。并发数取就绪任务数、宿主可用槽位和冻结预算允许数的最小值；共享只读输入允许并行。单槽位按相同任务清单串行调度并记录实际方式。配置角色无法调用时遵循模型规范保持 BLOCKED，不能由主会话冒充。

每次派发记录宿主 Agent 标识、任务 ID、attempt、输入指纹、状态与独占回执路径 `cases/exploration/<taskId>/<attempt>.json`。worker 只写该回执，读取完整变更对象索引及相关来源，不修改共享计划、最终影响分析或评审材料。回执逐条包含来源定位、依赖路径、六维归属、当前行为、候选义务、未知项、检索边界与停止依据；业务预期附权威依据，缺失则待确认。边界外发现作为交接项返回，不能以不属本任务为由丢弃。

主 Agent 在派发前把索引写进任务书。按对象与来源复杂度选取已经核对的 `文件:起始-结束` 窗口，数量和跨度由支持结论所需上下文决定。没有行号的对象先留在索引任务，不派给探索 worker。新发现由主 Agent 汇入索引，记录覆盖边界与未搜索区域，不作为完整性证明。

探索任务按互斥的 objectId 切分；按对象复杂度、调用链体量和预计耗时组合，短小对象可合并，大对象可单独成片。同一对象和同一调用链只进一个任务；跨任务的边写成 handoff，不在两个任务里各查一遍。`plan.json` 的每个 task 写 `objectIds`。任务书只传本任务的窗口、对象和来源定位，不继承完整探索历史。

计划写好后，按任务生成任务包，不手写契约字段。任务包必须携带 `baselineRef`、`baselineSha` 和 baseline worktree 路径；worker 回执中的每条源码证据必须能回溯到该 SHA，不能引用当前工作区或其他分支：

```text
python3 <prd-to-cases>/scripts/generation.py packet --task <taskId> --plan <plan.json> --baseline <基线工作树> --run <runDir> --prd <相对 PRD> --source-id <ID> --out cases/exploration/packets/<taskId>.json
```

packet 从 `assemble_baseline.py` 与 `merge_impact_candidates.py` 的同一份常量写出必填字段、ID 规则、`evidenceRef` 的分号字符串形状、`emptyFields`（含 reviewRef、approvalRef 留空的理由）、`copyVerbatim.sources`、窗口原文和一份最小回执。run 里已有 `cases/acs.json` 时，包里带 `acCatalog`；预期已明的义务在这份回执里写 `acIds`，不要等合并后再回填。worker 把回执写到 `packet.output`，然后原样运行 `packet.checkCommand`。失败只改这份回执。`emptyFields` 已冻结，除 `acCatalog` 要求填写的 acIds 外，留空合法，不再询问主 Agent。`windows[].text` 是必要范围的原文，`evidenceRef` 使用其中的字面量，sourceUnits 按实际业务义务组织。全部 worker 返回后运行 `python3 <prd-to-cases>/scripts/merge_impact_candidates.py --stat --plan <plan.json> --run <runDir>`。缺失或 0 字节用同一 packet 重派，再运行合并命令。在途探索任务按「当前独立就绪任务数、宿主实际可用 Agent 槽位、冻结预算允许并发数、显式配置上限（如有）」取最小值，不设固定 2 个上限；同一对象和调用链不得重复派发。计划就绪后接入共享持久队列：

未闭合的跨模块 `handoffs`（`receiver` 为空且含 `question`）必须在 `cases/notes.json` 中以 `impact-analysis.json:<handoffId>` 登记为可展示的待确认事项，由 `notes_check.py` 强制核验闭环。

```text
python3 <argus>/scripts/scheduler.py <runDir>/cases/exploration/queue/plan.json <runDir>/cases/exploration/queue/state.json prepare --leases <机器级leases> --source <runDir>/cases/exploration/plan.json --run-id <runId> [--concurrency <execution.generationConcurrency，未配置则省略>] [--host-slots <setup agentSlots.value，null 则省略>]
```

队列目录先由协调者创建。该适配器把 `objectIds` 任务识别为只读影响探索（不是 UI 探索），独占输出为 `<taskId>/<attempt>.json`，保持原探索回执目录和 `dependsOn`；claim/finish 自动写真实 exploration 阶段计时。首次等待前把可启动任务派满；每个回执验收并确认 worker 停止后立即 finish、claim 补位，不等待整批最慢任务。宿主槽位减少时少启动，恢复后在冻结上限内补位，预算或上限增加须按新计划规则处理。记录每次槽位、预算、就绪数和实际并发，不能把计划并发当实际执行数。

worker 只读这份任务包和指定的 detached baseline worktree；baseline worktree 只能读取，禁止任何写操作或会改变源码/配置的命令。已经附上原文的窗口不再执行 `sed`。shell 不超过 25 次。每条 check 按复杂度提供证据；已足以说明受影响或不受影响后停止，不再逐个调用者翻文件。点名窗口里没有该符号时，允许一次限定目录的检索（`rg --version` 含 ripgrep 才用 `rg`，否则 `grep -n`）；仍没有则写入 handoff。不从 `/` 或 `$HOME` 递归搜索，禁止 `git show <SHA>:<path>`。路径不存在时回报具体缺口，由主 Agent 核对后补发，不能猜测路径或忽略依赖。`sources` 原样复制 `copyVerbatim.sources`。

墙钟 6 分钟。到点把已完成的对象写入回执，`status` 为 `partial`，并列出未完成的 objectId 与 dimension。主 Agent 只补这些缺口。partial 不能当作探索完成。

结构化回执顶层包含 `schemaVersion: 1`、`taskId`、正整数 `attempt`、与派发一致的 `inputHash`、`status`（`complete` 或 `partial`），以及 `sources`、`sourceUnits`、`objects`、`checks`、`obligations`、`handoffs`、`candidatePaths` 七个数组（无项填空数组）。字段按 [回执模板](exploration-receipt.template.json) 填写，不改键名。标识带本任务前缀：`sourceUnits` 为 `<taskId>-U<n>`，`checks` 为 `<taskId>-C<n>`，`obligations` 为 `<taskId>-OB-<n>`，`handoffs` 为 `<taskId>-H<n>`，n 从 1 开始。`objects.objectId` 只用计划分配给本任务的 objectId。`disposition` 只能是 `covered`、`not_applicable`、`unknown`、`out_of_scope`。kind 为 prd 的 `sourceRef` 写 `run://` 加本 run 相对路径。候选可以有待确认字段，不能标成已批准。`checks.dimension` 只能是 `data`、`inflight`、`lifecycle`、`permission`、`side_effect`、`ordering`。可测性、夹具和执行成本写入 handoffs，不写入 checks，也不要使用 `kind` 或 `result` 字段。每个 handoff 包含唯一 `handoffId`、生产者、接收任务、依赖路径、证据定位和未决问题；无接收任务或未闭环保留未知。证据内容只写一次，其他项引用可定位的来源或回执，不复制长段源码。

主 Agent 写 `cases/exploration/plan.json`，包含 `schemaVersion: 1`、绑定冻结来源与任务输入的 `inputHash` 和 `tasks: [{taskId, attempt, objectIds, windows: [{objectId, refs}]}]`，每次重派更新当前 attempt。基线六维是分母下限，允许用可选 `extraDimensions: [{key, question}]` 追加本需求特有的维度（如 `compat` 存量兼容、`idempotency` 重试幂等）：`key` 不能与基线重名，`question` 写清它回答什么，10 字以上。分母只许增不许减——`plan` 减维、改名或覆盖基线都会被拒绝，`phase_gate` 也拒绝少于基线六维的 `impact-analysis.json`。`windows` 按来源复杂度选择已核对的 `文件:起始-结束`。短文档或单一规则可用一个完整窗口，跨模块、分支或调用链按需要增加窗口；以足够判断业务义务为准，不凑数量、不人为截断上下文。无源码时引用冻结文档窗口；没有可用来源时登记真实缺口。校验器只检查对象关联和有效行号，不限制数量、行跨度或理由字数。收到回执立即运行 `python3 <prd-to-cases>/scripts/merge_impact_candidates.py <plan.json> <当前回执...>`，将输出保存为候选汇总；未收到全部回执时允许 BLOCKED 的部分结果供局部整理。程序检查当前任务、attempt、输入指纹、数组/ID、`dimension`、证据条数和行跨度、任务 `objectIds`、索引窗口以及 partial 状态，按同 ID 且内容完全相同合并并保留任务映射；不同内容保留全部版本并阻断，不能按 ID、文本相似度或程序输出判定业务等价。它还核对每个声明对象的六维（加计划的扩展维度）结论：有 check 的格子若结论是 `not_applicable`/`out_of_scope`，理由简明说清为什么该维度不受影响，否则 BLOCKED。空格不再逐格阻断，而是登记成具名缺口：缺格率不超过三分之一时输出 `gaps`（每项 `GAP-<objectId>-<dimension>`），超过三分之一仍 BLOCKED，理由是先查完对象再登记。同一对象可写一条 `dimensions: [..]` 合并豁免无关联维度，但 `data`、`permission` 不许合并、一次最多 3 维、理由同样要写清，因为它们才是产生用例的维度。它不验证完整 schema、证据真实性、交接闭环或语义，也不生成最终基线；主 Agent 核验这些事项。证据真实性由 `python3 <prd-to-cases>/scripts/verify_evidence.py <merged.json> --baseline <基线工作树> --run <runDir>` 打开每条 `文件:行` 核对路径与行号，结果写 `cases/exploration/evidence-check.json`，`failed` 必须为 0。不要运行覆盖脚本。历史 Markdown 回执按原流程恢复，不转换成虚假的新回执。

收到一项结果即核对证据并处理新边界，同时整理其 sourceUnits/checks/obligations 候选，关键路径有足够证据时即可派发独立复核；最终冻结仍等待全部回执、交接闭环和跨任务复核。exploration.md 保留调度、证据索引、交接处理和未决项，细节引用独占回执，避免再完整改写全部探索结论。失败重派前停止旧 worker，增加 attempt 并使用新回执路径；迟到旧结果不合并。预算不足时保留未完成任务和缺口，不减少原范围。恢复时先核对真实 Agent 状态、来源指纹和回执，避免重复派发；来源变化按影响分析规则新建 run。

## 4. 合并与复核

主 Agent 独占最终 `impact-analysis.json`，完成以下检查才进入义务确认和场景冻结：

1. 所有任务完成且回执对应当前输入；逐项核对初始来源、变更对象和六维检查。若某对象的每个维度都是 `not_applicable`/`out_of_scope`，工具只给提示 `可能不是本次变更对象`，不阻断 —— 这类对象通常应当合并或删除。`cases/impact-analysis.json` 的六维（含扩展维度，顶层 `dimensions` 记录本次实际分母）结论由 `matrix_errors` 校验：有结论的格子理由必须成立，空格率超过三分之一视为探索未完成；其余空格由 `cases/exploration/impact-gaps.json` 逐条登记（`GAP-<objectId>-<dimension>` 加待确认问法），`cases/exploration/impact-matrix.json` 记录本次格数、各处置计数、每格 checkId 与 `gaps`。`phase_gate.py --phase dispatch`、`--phase cases`、`--phase presentation` 复核同一矩阵；`--phase presentation` 还要求每个 `gapId` 以 `impact-gaps.json:<gapId>` 出现在待确认事项的 `sourceRefs` 里——可以不查，但不能不登记。空格不许用“其他对象已覆盖”抵消。新增依赖交给已有负责人或建立后续任务，继续到有证据的停止边界。
2. 合并实际依赖和候选义务，保留所有证据引用；同条件、同结果与副作用才可合并义务。冲突回到原始代码或权威契约核查，未解决记 unknown。
3. 对跨任务交接逐条核对生产者、消费者、字段或事件语义及完整路径。任何无人接收的交接或缺回执均为未完成，不用其他任务完成率抵消。`assemble_baseline.py impact` 把 `handoffs` 原样带进 `cases/impact-analysis.json`；缺 `producer`/`path`/`evidenceRef`/`question` 或证据不合规直接报错，不静默丢弃。没有接收任务时 `receiver` 留空字符串。
4. 并行探索涉及关键数据、权限或多写入者交错时，由非原作者的 reasoning worker 独立复核该路径与停止依据；主 Agent 汇总差异，缺复核证据保持未知。单 Agent 分支由主 Agent 核对同样边界并如实记录未做独立复核。

在探索记录中保存任务到最终 sourceUnits/checks/obligations 的映射和未完成项。`cases/exploration.md` 的六维核对写成对象×维度的矩阵表：每格填 checkId、带理由的 NA 或 `GAP-<objectId>-<dimension>`，不能只写六行维度汇总；登记为 GAP 的格子必须在待确认事项里有对应条目。将完成的探索记录及回执以 observation 来源登记到影响分析，记录原始字节哈希并由 evidenceRef/reviewRef 引用；它们仅是探索过程证据，不能代替业务批准。未完成任务、未闭合交接和未解决冲突必须进入 sourceUnits 或 checks，disposition=unknown，不能当成已覆盖或完整验收。冻结后不改回执；修改按输入变化处理。unknown 检查和独立复核留在记录里，不为了少一轮派发删掉。

报告实际串行/并行方式、任务完成与缺口、分工/探索/合并/复核的耗时和调用成本。完整墙钟时间包含全部阶段；没有同输入对照实测，不报告提速比例或准确率提升。宿主负责核查未登记来源和依赖。
