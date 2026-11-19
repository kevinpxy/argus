# 形式化工具（Java + TLC）安装与验证

用于按需 TLA+ 模型检查。`tla2tools.jar` 是单个约 5MB 的纯 Java 工具包，默认缓存在 Argus 仓库外全局目录 `<stateRoot>/tools/tla2tools.jar`（默认 `~/.local/state/argus/tools/tla2tools.jar`），纯 Python + Java 独立执行，跨项目、跨 run 复用，不修改任何业务代码仓库，也不依赖额外技能插件或包管理器。

## 安装策略

- **完整 setup / doctor**：默认并发探测 Java 11+ 与 `tla2tools.jar`。缺少 `tla2tools.jar` 时征询授权后执行安装与 1 秒冒烟检查，确保后续深度探索遇到并发/状态交错难题时即使离线也能直接跑通 TLC。
- **仅用例设计 / 导入**：只做只读探测，不因未安装 `tla2tools.jar` 阻断普通需求用例设计；仅当实际按需启用 TLA+ 且确实缺失时，再安装或将对应检查标为「未验证」。

## 命令

```sh
# 1. 只读探测 Java 11+ 与 tla2tools.jar 状态
python3 <argus>/skills/formal-verification/scripts/tlc_runner.py doctor

# 2. 下载（SHA-256 校验）并运行一次最小模型冒烟检查
python3 <argus>/skills/formal-verification/scripts/tlc_runner.py install
```

- 也可通过环境变量 `TLA2TOOLS` 与 `JAVA` 指定本机已有路径。
- 缺少 Java 11+ 时给出安装指引，不自动运行 `sudo`；未安装或冒烟失败时标为 `NOT_INSTALLED` / `UNAVAILABLE`，不影响普通非形式化测试。
