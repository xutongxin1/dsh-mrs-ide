# 验证记录

验证日期：2026-12-14（v0.1.0）；2026-12-15（v0.1.1 静默构建、v0.1.2 原 MRS 构建与构建窗口调查、v0.1.3 弃用 mrs-silent-build）

环境：Windows；MounRiver Studio 3（安装版本 3.0.0；当前工程 `obj/makefile` 头部为 `MRS Version: 3.1.0`）；DeepSeek Harness `0.3.0-rc.2`；CH592F 测试工程；CH587W 活动工程。

## 已验证

### 1. MRS 内部 MCP 端点

- `GET /health` 返回 `protocol: mcp`、`transport: sse` 及工具名列表。
- `POST /mcp` 返回 404，确认不是 Streamable HTTP。
- 通过 `GET /sse` + `POST /message?sessionId=...` 完成 `initialize`、`tools/list`。
- 初始化结果：`protocolVersion: 2024-11-05`，`serverInfo: mrs-ide-tools / 1.0.0`，capabilities 为 tools。
- 测试时工具数为 **87**。
- 三个独立 SSE 会话并发执行 `initialize` / `tools/list` / `ide-get-root-type` 均成功。

### 2. 插件加载与工具调用（v0.1.0）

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

### 3. 修改文件与编译（v0.1.0）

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

### 4. 可移植配置与 skill 自动注册（v0.1.0）

使用一份临时 release-test 副本（与发布包结构相同；仅修改 package name、serverName、skill name 以避免与现有本地插件冲突）验证：

- `engines.dsh: ^0.3.0-rc.2` 通过 DSH 版本检查并成功激活；
- `cordis.patch.yml` 中的 `!!js` 表达式在 DSH Host 中求值成功，能够从 profile 的 `node_modules` 路径定位随包 bridge 脚本；进程实际以 profile 路径启动；
- `index.js` 能从 `skills/.../SKILL.md` 解析 frontmatter 并通过 `ctx.skills.register` 注册 skill，新 skill 出现在 DSH skill 目录；
- 对应 MCP 服务连接成功并暴露工具。

验证后已卸载临时 bundle 并清理测试文件。生产版 `SKILL.md` 的 frontmatter 也已用相同解析逻辑单独验证，能正确解析 `name` 与 `description`。

### 5. 后台静默构建与工具映射（v0.1.1，历史；v0.1.3 起弃用）

v0.1.1 曾通过直接启动桥接器（stdio JSON-RPC）在 CH592F 测试工程上验证：

| 检查 | 结果 |
|---|---|
| `initialize` | `serverInfo: mrs-ide-bridge / 0.1.1` |
| `tools/list` | 88 个工具：MRS 87 个 + 桥接器 `mrs-silent-build`；旧构建工具曾被自动映射 |
| `mrs-silent-build`（CH592F，`clean: true`） | 返回 taskId；轮询 `running` → `success`；日志含 `make clean` / `make all`；`FLASH 2820 B`、`RAM 2728 B` |
| `mrs-silent-build` 指向无 makefile 的临时目录 | 返回 `isError` 和缺 makefile 说明，不触碰 MRS 界面、不自动回退 |
| MRS 远程异步任务 `ide-get-project-chipType`（活动工程） | 提交 taskId 并经 `ide-get-task-status` 正确转发；`pending` → `success`，结果 `CH587W` |
| 活动工程是否被测试改动 | `CH587W.elf` 修改时间前后一致；未执行活动工程构建 |

说明：v0.1.1 曾把 `ide-build-project` / `ide-rebuild-project` 自动改走静默 make；**v0.1.2 已移除该自动映射**，恢复为原 MRS 构建流程；**v0.1.3 起 `mrs-silent-build` 标记为 DEPRECATED**，仅保留兼容调用。上述结果仅作为历史记录保留；v0.1.2/v0.1.3 未重新执行 CH592F 静默构建测试。

### 6. 原 MRS 构建与构建窗口调查（v0.1.2）

目标：在保留原 MRS 构建方式的前提下，避免构建窗口跳到前台，并确认可行设置。

#### 6.1 源码与机制检查

- 正常构建 `mrs-vscode.build` → `buildFromSourceProgressMonitor()` 使用 `withProgress`，位置由 `mrsplugin.build.progressbarType` 决定：默认 `Progress Window` 使用 `viewId: "MRSModalProgressbar"`；`Notification` 使用 `ProgressLocation.Notification`。
- MRS workbench 将 `MRSModalProgressbar` 映射到 `MRSDialogScrolled`（值 99），并调用 `createProgressWindow(...)` 创建独立进度窗口。
- 正常构建还会调用 `buildOutputChannel.show(true)` 显示构建输出面板，并通过原始 `child_process.spawn("make", ...)` 启动 make。

#### 6.2 受控构建与窗口监控

1. MRS 用户设置原本未设置 `mrsplugin.build.progressbarType`（默认 Progress Window）；已备份原设置并写入 `"mrsplugin.build.progressbarType": "Notification"`。
2. 桥接器恢复为原 MRS 构建路由（`ide-build-project` 原样转发；`mrs-silent-build` 在 v0.1.2 为可选工具，v0.1.3 起弃用）。DSH 原生调用加载 `ide-get-root-type`、`ide-get-projectToOperate`、`ide-build-project`、`ide-get-task-status`。
3. 通过 DSH 原生工具触发一次活动工程 CH587W 的原 MRS 增量构建：
   - `ide-get-root-type` → 单工程 CH587W；`ide-get-projectToOperate` → 当前工程路径。
   - `ide-build-project` 返回 MRS 默认提交文本（taskId `task_ide-build-project_1797301594372_7f3a6803`，非“本地静默构建任务”）。
   - 10 秒后轮询 `ide-get-task-status` → `success`；日志为 MRS 的“编译完成，警告列表：[]…”。
   - MRS 构建输出日志显示：`make -j16 all`、`make --no-print-directory main-build`、`编译完成 (耗时2s274ms)`，时间为 10:26:34–10:26:36；`makefile` 有更新时间，ELF 未变（本次为增量无需重编，属于原 MRS 构建流程）。
4. 构建期间（从构建前约 2 秒到构建后约 2 秒）以 100ms 采样运行只读窗口监控（`GetForegroundWindow` + `EnumWindows`；不调用任何焦点 API）：
   - 起点前台窗口：DeepSeek Harness。
   - 监控总时长 19.34 秒，覆盖构建提交、执行与完成。
   - 期间 **没有 `new_window` 事件**，**没有 `foreground` 切换事件**；结束时前台窗口仍为 DeepSeek Harness。
   - 未观察到 MRS 独立进度窗口、MRS 主窗口抢前台或可见 make 控制台窗口。
5. 构建后 MRS 用户设置仍为 `{"mrsplugin.build.progressbarType": "Notification"}`。

#### 6.3 结论与限制

- 证据支持：“原 MRS 构建 + `mrsplugin.build.progressbarType=Notification`”可避免默认独立进度窗口并保持前台不切换；本次 100ms 窗口监控未见任何新窗口。
- 未做反向对照（把设置改回 Progress Window 再构建）以免再次打扰用户；“默认会创建进度窗口”由 MRS 源码路径和用户此前观察支持。
- 本次为原 MRS 增量构建（2.274s，无需重新编译源文件，ELF 未变），未做大型 clean 编译下的窗口监控；进度窗口机制与是否重编无关，但长构建下的实际体感仍需用户确认。
- 未做屏幕录制/人工目视确认，使用窗口枚举与前台窗口采样；隐藏窗口或未进入可见窗口列表的窗口不在监控范围。该限制已记录。

### 7. DSH 安装态同步（v0.1.2）

- 已将 v0.1.2 的桥接器、用户级 `mrs-ide` skill 与本地原型插件同步并重载 MCP 服务；DSH 重新加载的 MCP instructions 说明原 MRS 构建流程、`Notification` 设置和可选 `mrs-silent-build`。
- 用户级 skill 目录中的描述更新为“minimizing MRS window disruption”；
- DSH 原生工具完成上述第 6 节构建与窗口监控；安装态 MCP 服务未使用静默 make 接管。
- 当前 profile 使用的是本地原型插件（`@local/dsh-mrs-ide`，已同步 v0.1.2 bridge/skill），不是从 GitHub 重新安装的 0.1.2 发布包。

### 8. `mrs-silent-build` 弃用（v0.1.3）

- 桥接器版本：`0.1.3`；`tools/list` 仍暴露 88 个工具（MRS 87 个 + 已弃用的 `mrs-silent-build` 兼容工具）。
- `mrs-silent-build` 的工具描述以 `DEPRECATED — do not use for normal compilation; retained only for backward compatibility...` 开头；MCP `initialize.instructions` 明确写明 `mrs-silent-build is DEPRECATED... do not use it`。
- 通过直接启动桥接器（stdio）验证：
  - `serverInfo: mrs-ide-bridge / 0.1.3`；
  - `initialize.instructions` 包含弃用说明；
  - `tools/list` 中 `mrs-silent-build` 的描述带 `DEPRECATED` 前缀；
  - 用一个无 `obj/makefile` 的临时目录调用 `mrs-silent-build`：返回 `isError: true`，响应文本以 `DEPRECATION WARNING: ...` 开头并提示改用 MRS 构建（未启动任何构建）。
- 调用成功路径的提交文本、任务日志和桥接器 stderr 也已加入弃用警告；v0.1.3 未为了验证而实际执行该弃用工具的成功构建。
- 已将 v0.1.3 bridge/skill 同步到当前 profile 的本地原型插件并重载；DSH 的按需工具目录显示 `mrs-silent-build: DEPRECATED — ...`，用户级 skill 已更新为“不要使用 mrs-silent-build”。
- 原 MRS 构建路由和 `mrsplugin.build.progressbarType = "Notification"` 设置保持不变；v0.1.3 未重新执行构建，沿用 v0.1.2 的构建窗口验证结论。

## 未验证 / 已知边界

- **未做硬件烧录和调试**：测试时 `ide-check-link-status` 报告未找到 WCH-Link；没有执行下载、擦除、读保护、启动调试等操作。下载/调试仍走 MRS 界面，未做静默化，也未做真实硬件验收。
- **构建窗口调查仅覆盖一次增量构建**：CH587W 原 MRS 增量构建（2.274s，无需重编）期间未发现新窗口/前台切换；未在大型 clean 编译或 `ide-build-all` 上重复监控。
- **未做反向对照**：未把 `mrsplugin.build.progressbarType` 改回 `Progress Window` 做对照构建；默认会创建独立进度窗口的结论来自 MRS 源码检查及用户此前反馈。
- **未做屏幕录制/人工目视**：窗口监控基于 100ms 采样的可见顶层窗口/前台窗口；未捕获隐藏窗口、亚采样间隔内的瞬态窗口或纯屏幕提示，实际体感需用户确认。
- **未在 DSH 完整重启后回归**：通过切换插件条目使新 bridge 进程生效；未做完整退出重启后的持久化验证。
- **未验证多 MRS 窗口场景**：`MRS_IDE_MCP_PORT` 的逻辑已实现，但测试环境只有一个 MRS 窗口。
- **未验证非默认 MRS 安装路径**：默认 MRS Python 路径已测试；可通过 `MRS_PYTHON`/`MRS_ROOT` 覆盖，但未对其它路径做实测。
- **未验证 Web profile 或自定义 DSH_HOME**：仅在 Desktop profile 上安装验证。
- **未逐一验证 MRS 的全部 87 个工具**：覆盖了常用只读查询、工程结构/属性、编辑、编译；新建工程、下载、调试、驱动/外部工具、属性写入等未逐一验证。
- **已弃用的 `mrs-silent-build` 未在 v0.1.3 执行成功构建路径**：v0.1.1 曾验证其 clean 构建成功；v0.1.3 只验证了 DEPRECATED 元数据、instructions、缺 makefile 时的弃用警告以及安装态工具目录显示，没有为验证而重新执行该工具的成功构建。
- **GitHub 发布包 0.1.3 未在当前 profile 重新安装**：安装态验证使用的是同步了同一份 bridge/skill 的本地原型插件；发布包的 `engines.dsh`、自动 skill 注册与可移植路径在 v0.1.0 已用临时副本验证。
- **未验证 MRS 版本兼容范围**：只在 MRS 3.0.0 上测试。MRS 内部协议、进度设置及构建 UI 实现均未公开，升级后可能变化。
- **未验证 GitHub 直接安装和 DSH CLI 安装命令**：本次只验证了通过 DSH `plugin_manager` 安装本地目录；CLI/UI/GitHub 规格的安装方式取决于用户 DSH 版本。
- **未验证多客户端同时写入**：并发测试只覆盖独立只读请求；同一工程的并行写操作应避免。

## 安全边界

- MRS 的 `mrs-ide-tools` 在测试环境中无鉴权且 CORS 为 `*`，只应在本机回环使用。
- 任何烧录、擦除、读保护、调试操作都必须先得到用户明确授权，并检查 WCH-Link。
- Agent 不应把 MRS 切到前台；本插件和桥接器未实现任何窗口激活/键鼠自动化。本次窗口监控也不调用焦点设置 API。
- 修改 MRS 用户设置（`mrsplugin.build.progressbarType`）属于对用户 IDE 配置的修改，本次在用户明确同意后执行并保留备份。
