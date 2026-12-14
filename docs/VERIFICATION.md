# 验证记录

验证日期：2026-12-14（v0.1.0）；2026-12-15（v0.1.1 静默构建）

环境：Windows；MounRiver Studio 3（3.0.0；当前工程 `obj/makefile` 头部为 `MRS Version: 3.1.0`）；DeepSeek Harness `0.3.0-rc.2`；CH592F 测试工程。当前活动工程为 CH587W（路径从略），在 v0.1.1 验证中仅做只读查询/路径探测。

## 已验证

### 1. MRS 内部 MCP 端点

- `GET /health` 返回 `protocol: mcp`、`transport: sse` 及工具名列表。
- `POST /mcp` 返回 404，确认不是 Streamable HTTP。
- 通过 `GET /sse` + `POST /message?sessionId=...` 完成 `initialize`、`tools/list`。
- 初始化结果：`protocolVersion: 2024-11-05`，`serverInfo: mrs-ide-tools / 1.0.0`，capabilities 为 tools。
- 测试时工具数为 **87**。
- 三个独立 SSE 会话并发执行 `initialize` / `tools/list` / `ide-get-root-type` 均成功。

### 2. 插件加载与工具调用

通过 `plugin_manager` 以本地目录安装 bundle（`application: applied`）；bridge 进程由 DSH 的官方 MCP 客户端经 stdio 启动；MCP 服务 `mrs_ide` 连接成功。

> 说明：下面的工具行为、改码与编译验证使用的是与发布包共用同一 bridge 的本地原型插件；发布包本身的 `engines.dsh`、路径自动解析与 skill 自动注册在第 4 节用临时 release-test 副本单独验证。

通过 DSH 原生 MCP 工具（`mcp__mrs_ide__*`）验证：

| 项目 | 结果 |
|---|---|
| `mcp__mrs_ide__load_tools` | 按需加载工具成功 |
| `ide-get-root-type` | 单工程 CH592F |
| `ide-get-projectToOperate` | 返回 CH592F 测试工程路径 |
| `ide-get-project-chipType` | 异步任务成功，CH592F |
| `ide-get-projectStructure` | 异步任务成功，返回工程逻辑树 |
| `ide-get-project-basic-property` | 异步任务成功 |
| `ide-get-project-build-property` | 异步任务成功 |
| `ide-get-template-structure` | 异步任务成功，返回本地 SDK 模板结构 |
| `ide-get-installed-toolchain` | GCC8 / GCC12 / GCC15（RISC-V）、ARM |
| `ide-check-link-status` | 返回“未找到 WCH-Link!”（测试时未接调试器） |

异步任务机制：从返回文本中提取 taskId；以 ≥10 秒间隔调用 `ide-get-task-status`；轮询到 `success` 后读取日志与结果。测试中未遇到 `waiting_user`（规则已在实现与文档中处理）。

### 3. 修改文件与编译

在测试工程 `CH592F` 上：

1. 通过 `ide-edit` 在 `User/Main.c` 的 `#include "CH59x_common.h"` 前插入测试注释：
   - 任务状态：`success`。
   - 文件从 2771 字节变为 2821 字节。
   - 原有 GB18030 编码与 CRLF 换行保持不变。
2. 通过 `ide-build-project` 增量编译：
   - 任务状态：`success`，警告列表为空。
   - `FLASH: 2820 B / 448 KB (0.61%)`；`RAM: 2728 B / 26 KB (10.25%)`。
3. 通过 `ide-edit` 移除测试注释：
   - 任务状态：`success`。
   - `Main.c` 的 SHA-256 恢复为原始值 `37e658ff89643b58bfcf8e9aa6954ab777fffad41277e878c7a70a96b8387252`。
4. 再次 `ide-build-project`：成功；`Main.o`、ELF、HEX 的生成时间晚于恢复后的 `Main.c`，确认修改已重新编译。

整个过程中，MRS 操作均通过 `mcp__mrs_ide__*` 完成；没有使用 MRS CLI、窗口激活、焦点切换或键鼠自动化。

### 4. 可移植配置与 skill 自动注册

使用一份临时 release-test 副本（与发布包结构相同；仅修改 package name、serverName、skill name 以避免与现有本地插件冲突）验证：

- `engines.dsh: ^0.3.0-rc.2` 通过 DSH 版本检查并成功激活；
- `cordis.patch.yml` 中的 `!!js` 表达式在 DSH Host 中求值成功，能够从 profile 的 `node_modules` 路径定位随包 bridge 脚本；进程实际以 profile 路径启动；
- `index.js` 能从 `skills/.../SKILL.md` 解析 frontmatter 并通过 `ctx.skills.register` 注册 skill，新 skill 出现在 DSH skill 目录；
- 对应 MCP 服务连接成功并暴露工具。

验证后已卸载临时 bundle 并清理测试文件。生产版 `SKILL.md` 的 frontmatter 也已用相同解析逻辑单独验证，能正确解析 `name` 与 `description`。

### 5. 后台静默构建与工具映射（v0.1.1）

通过直接启动更新后的 `bridge/mrs_sse_bridge.py`（stdio JSON-RPC）在 CH592F 测试工程上验证。MRS 使用当前运行的 3.0.0 实例；活动 CH587W 工程在测试期间未被构建：

| 检查 | 结果 |
|---|---|
| `initialize` | `serverInfo: mrs-ide-bridge / 0.1.1` |
| `tools/list` | 88 个工具：MRS 87 个 + 桥接器 `mrs-silent-build`；`ide-build-project` / `ide-rebuild-project` 描述包含静默映射说明 |
| `mrs-silent-build`（CH592F，`clean: true`） | 返回 taskId；轮询 `running` → `success`；日志含 `make clean` / `make all`；`FLASH 2820 B`、`RAM 2728 B` |
| `ide-build-project`（CH592F，测试时传入可选 `projectPath`） | 被路由到静默 make；taskId 前缀 `task_ide-build-project_`；轮询 `success` |
| `mrs-silent-build` 指向无 makefile 的临时目录 | 返回 `isError` 和缺 makefile 说明，不触碰 MRS 界面、不自动回退 |
| MRS 远程异步任务 `ide-get-project-chipType`（活动工程） | 提交 taskId 并经 `ide-get-task-status` 正确转发；`pending` → `success`，结果 `CH587W`（验证本地任务表未命中时仍转发 MRS） |
| 活动工程解析（`ide-get-projectToOperate`） | 成功解析到当前 CH587W 工程（路径从略）；`obj/makefile` 存在 |
| 工具链/环境探测 | CH592F → GCC8 `riscv-none-embed-gcc`；当前活动工程（CH587W）→ GCC12 `riscv-wch-elf-gcc`；MRS make 与 Git `usr\bin` 均定位成功 |
| 活动工程是否被测试改动 | `CH587W.elf` 修改时间前后一致；未执行活动工程构建 |

静默构建不调用 MRS 的 `mrs-vscode.build` 或其它界面命令；make 子进程使用 `CREATE_NO_WINDOW` 在后台运行。测试期间未使用窗口激活、焦点切换或键鼠自动化，桥接器仅连接 MRS 回环 SSE 进行工具发现和只读查询。

说明：本轮未做屏幕录制/人工目视的“无弹窗”断言，也未在大型的 CH587W 活动工程上执行完整静默构建（避免干扰用户当前工作）；“无窗口”结论来自不调用 MRS 构建界面和隐藏子进程实现，实际体感需用户确认。

### 6. DSH 安装态端到端验证（v0.1.1）

将 v0.1.1 的桥接器与 skill 同步到当前 DSH profile 实际使用的本地原型插件（`@local/dsh-mrs-ide`）及用户级 `mrs-ide` skill，并重载 MCP 服务：

- bridge 进程在 2026-12-15 02:05:35 以新代码重新启动；DSH 重新载入的 MCP instructions 与 `tools/list` 均包含 `mrs-silent-build` 和旧构建工具的静默映射说明（共 88 个工具）。
- 通过 DSH 原生工具 `mcp__mrs_ide__load_tools` 加载 `mrs-silent-build`、`ide-get-task-status`。
- 通过 `mcp__mrs_ide__mrs-silent-build` 对 CH592F 测试工程发起一次编译（先 `touch` 了 `User/Main.c` 以强制重编）：返回本地 taskId；轮询 `mcp__mrs_ide__ide-get-task-status` 直接返回 `success`，日志包含 `FLASH 2820 B`、`RAM 2728 B`；`Main.o` 与 `CH592F.elf` 时间戳更新为 02:05:59 / 02:06:00。
- 验证期间活动 CH587W 工程的 `CH587W.elf` 修改时间仍为 01:39:10（未被测试构建触碰）。
- 同步后的用户级 skill 描述在 DSH skill 目录中变为包含 silent background builds 的新版本。

## 未验证 / 已知边界

- **未做硬件烧录和调试**：测试时 `ide-check-link-status` 报告未找到 WCH-Link；没有执行下载、擦除、读保护、启动调试等操作。相关流程只写入 skill/文档，未做真实硬件验收。
- **未做完整 DSH 退出重启回归**：安装通过 HMR 即时生效；插件持久化应由 DSH profile 管理，但未在此记录中做重启后的完整验证。
- **未验证多 MRS 窗口场景**：`MRS_IDE_MCP_PORT` 的选择逻辑已实现，但测试环境只有一个 MRS 窗口。
- **未验证非默认 MRS 安装路径**：默认 MRS Python 路径已测试；可通过 `MRS_PYTHON` 覆盖，但未对其它路径做实测。
- **未验证 Web profile 或自定义 DSH_HOME**：仅在 Desktop profile 上安装验证。
- **未验证所有 87 个工具**：覆盖了常用只读查询、工程结构/属性、编辑、编译；新建工程、下载、调试、驱动/外部工具、属性写入等未逐一验证。
- **未在活动 CH587W 工程上执行静默构建**：v0.1.1 的实际构建测试只在 CH592F 测试工程上进行；当前活动 CH587W 工程仅验证了活动工程解析、makefile 存在性与 GCC12 工具链探测，避免测试编译干扰用户正在进行的工程。
- **未端到端触发旧工具名缺 makefile 时的 MRS 回退路径**：为不在用户工作时弹出 MRS 窗口，本轮只验证了“显式 `mrs-silent-build` 缺 makefile 报错”和“有 makefile 时旧工具名静默映射”；缺 makefile 时 `ide-build-project`/`ide-rebuild-project` 转发 MRS 的行为由代码与日志实现，未实际触发。
- **未做人工目视/屏幕录制的无弹窗验证**：已确认静默构建不调用 MRS 构建命令、子进程使用 `CREATE_NO_WINDOW`，但未对屏幕窗口变化做自动捕获；需用户实际使用确认。
- **未验证 MRS 版本兼容范围**：只在 MRS 3.0.0 上测试。MRS 内部协议未公开，升级后可能变化。
- **GitHub 发布包 0.1.1 未在当前 profile 重新安装**：安装态端到端验证使用的是同步了同一份 bridge/skill 的本地原型插件；发布包的 `engines.dsh`、自动 skill 注册与可移植路径在 v0.1.0 已用临时副本验证，v0.1.1 的改动不影响这些路径解析逻辑。
- **未验证 GitHub 直接安装和 DSH CLI 安装命令**：本次只验证了通过 DSH `plugin_manager` 安装本地目录；CLI/UI/GitHub 规格的安装方式取决于用户 DSH 版本。
- **未验证多客户端同时写入**：并发测试只覆盖独立只读请求；同一工程的并行写操作应避免。

## 安全边界

- MRS 的 `mrs-ide-tools` 在测试环境中无鉴权且 CORS 为 `*`，只应在本机回环使用。
- 任何烧录、擦除、读保护、调试操作都必须先得到用户明确授权，并检查 WCH-Link。
- Agent 不应把 MRS 切到前台；本插件和桥接器未实现任何窗口激活/键鼠自动化。
