# 协议与实现说明

本文记录本插件所依赖的 MRS 3 内部接口的实测行为，以及桥接器的实现方式。MRS 的 `mrs-ide-tools` 不是公开 API，后续版本可能变化。

## 1. 总体链路

```text
DSH
  └─ @deepseek-ai/dsh-mcp-client（stdio 传输）
       └─ bridge/mrs_sse_bridge.py（标准 MCP stdio 服务）
            ├─ MRS 窗口 A 扩展宿主上的 mrs-ide-tools（legacy HTTP+SSE；默认构建也走这里）
            ├─ MRS 窗口 B 扩展宿主上的 mrs-ide-tools（legacy HTTP+SSE）
            ├─ ...（更多 MRS 窗口；v0.2.0 支持多实例发现与 mrsTarget 路由）
            └─ 已弃用（DEPRECATED）的 mrs-silent-build 兼容工具：仅旧调用保留
```

DSH 内置的 `@deepseek-ai/dsh-mcp-client` 只支持 `stdio` 和 `streamable-http`，不支持 legacy SSE。桥接器在 DSH 侧模拟一个 stdio MCP 服务，发现多个 MRS 窗口的 SSE 端点，并把 `tools/list` / `tools/call` 转发给选定实例。编译使用 MRS 自己的 `ide-build-project` / `ide-rebuild-project`；`mrs-silent-build` 已弃用，仅为向后兼容保留，默认不会被自动使用，也不应再使用。

## 2. MRS 本地 MCP 端点（实测）

MRS 的 `mrs-ide-tools` 服务只监听 `127.0.0.1`，以 **legacy HTTP+SSE** 暴露：

| 路径 | 方法 | 行为 |
|---|---|---|
| `/health` | GET | 返回 JSON，例如 `{"status":"ok","protocol":"mcp","version":"2024-11-05","transport":"sse","tools":[...]}`，包含全部工具名 |
| `/sse` | GET | 建立 SSE 长连接；首先返回 `event: endpoint`，`data:` 是形如 `http://127.0.0.1:<port>/message?sessionId=<uuid>` 的消息地址；之后以 `event: message` 推送 JSON-RPC 响应 |
| `/message?sessionId=<uuid>` | POST | 发送 JSON-RPC 消息。普通请求通常返回 `202 {}`，真正响应通过 SSE 推送；无 SSE 客户端时也可能直接返回 JSON |
| `/mcp` | POST | 404 `MCP Server: Not Found`，不是 Streamable HTTP |

实测握手：

- `protocolVersion`: `2024-11-05`
- `serverInfo`: `{"name":"mrs-ide-tools","version":"1.0.0"}`
- capabilities: `tools`
- 工具数量：MRS 自身测试时为 87 个（具体数量随 MRS 版本可能变化）；桥接器还会在 `tools/list` 中加入 `mrs-discover` 并保留已弃用的兼容工具 `mrs-silent-build`，DSH 侧共暴露 89 个。

当前测试环境中，`/health`、`/sse`、`/message` 不需要鉴权，并且响应头带 `Access-Control-Allow-Origin: *`。因此：

- 只适合作为本机内部接口使用；
- 不要将端口转发/暴露到局域网或公网；
- 不要假设其它进程不能访问它。

## 3. 端口发现与多实例映射

MRS 的 IDE MCP 端口不是固定的。测试中曾观察到：

- 扩展宿主进程的 MCP 端口在一次窗口重载后从 `52283` 变为 `53492`；
- `%USERPROFILE%\.config\opencode\mrs-serve-state.json` 可能缺失；
- `%USERPROFILE%\.config\opencode\mcp-bind\*.json` 可能保留旧端口；
- MRS 扩展宿主还会监听模型鉴权端口（例如 `53493`），不能误当作 MCP 端口。
- 多个 MRS 窗口各自有扩展宿主进程和独立 MCP 端口；一个窗口的扩展宿主 PID 可通过父进程链映射到该窗口的主进程/窗口标题（尽力而为）。
- 实测（MRS 3.0.0，两个 CH592F 窗口）：多个窗口可以共享**同一个 MRS 主进程**（同一 `windowPid`）和同一个 `MainWindowTitle`；扩展宿主进程与 SSE 端口各自独立（例如 PID 34936/端口 56749 与 PID 21592/端口 56790）。此时窗口标题/PID 不能区分两个实例，映射与路由依赖 SSE 端点、扩展宿主/端口和活动工程查询结果。
- `mcp-bind` 文件记录 `dir`/`port`/`pid`，旧条目可能残留；只有通过 `/health` 校验且属于活动实例的端口才会被采用。

桥接器的发现流程（v0.2.0）：

1. 通过 PowerShell/CIM 获取 `MounRiver Studio 3.exe` 进程的 PID、父 PID 与带 `MainWindowTitle` 的窗口；失败时回退到 `tasklist`。
2. 通过 `netstat`（失败时用 PowerShell `Get-NetTCPConnection`）列出这些 PID 在本机回环上监听的端口，形成 `port → PID` 映射。
3. 读取 `~/.config/opencode/mrs-serve-state.json` 的 `mcpPort` 与 `mcp-bind/*.json` 的 `port`；这些端口仅作为候选（用于状态/绑定兜底），仍需 `/health` 校验。`mcp-bind` 中与活动端口匹配的 `dir` 作为工程归属提示。
4. 若设置了 `MRS_IDE_MCP_PORTS`，候选集合被限定为该逗号分隔列表；否则若设置了 `MRS_IDE_MCP_PORT`，限定为该单端口；否则使用全部候选。未设置时自动发现所有活动 MRS 端点。
5. 对每个候选端口请求 `/health`，确认：
   - `protocol == "mcp"`
   - `transport == "sse"`
   - 工具列表包含 `ide-get-root-type`
6. 对每个有效端口创建临时 SSE 会话，只读调用 `ide-get-root-type` 与 `ide-get-projectToOperate`（不传 `projectName`，不切换活动工程），解析根类型/工程名与活动工程路径。
7. 解析 MRS 最近工作区：`%APPDATA%\MounRiver Studio 3\User\workspaceStorage\*\workspace.json` 指向的 `.mrs-workspace` 文件；解析其 `folders` 与 `mrs.workspace.type`。`mcp-bind` 目录、活动工程目录、关联工作区目录及 `%USERPROFILE%\mounriver-studio-projects` 等作为 `.wvproj` 扫描根。
8. 在扫描根下查找 `.wvproj`（跳过 `.git`/`node_modules`/`obj`/`build` 等，深度上限默认 3、最多 500 个），工程名优先取 `.project` 的 `<name>`，否则取 `.wvproj` 文件名；并关联到实例，生成 `instances`、`mappings`、`unmappedProjects`。

映射规则：

- 每个实例的**当前活动工程**产生一条权威映射（`source: "active-project"`），这是单工程窗口的严格 1:1 映射。
- 解决方案窗口（`rootKind: "solution"`）会基于 `bindDir`、关联工作区和根类型中的工程名，尝试把同窗口其它工程也映射到该实例；这不是严格 1:1。
- 活动工程探测失败时，会回退到 `mcp-bind` 目录与根类型工程名进行映射，并在 `error`/`warnings` 中说明。
- 同一工程匹配多个实例时，保留先到映射并写入 `warnings`；活动工程冲突也会写入 `warnings`。
- 窗口标题/PID 为尽力识别，仅作展示；路由依赖实例 ID/端口/工程路径，不依赖标题。

`mrs-discover` 可传 `roots`（额外扫描的绝对目录）与 `maxDepth`（0–6，默认 3）。默认扫描不会遍历整个磁盘；未在 MRS 窗口打开的 `.wvproj` 只进入 `unmappedProjects`。

发现是只读的：不构建、不下载、不调试、不打开/切换工程，也不激活 MRS 窗口。

## 4. 异步任务约定

很多 MRS 工具不是直接返回结果，而是立即返回一段提交文本，例如：

```text
任务已提交 (ID: task_ide-get-project-chipType_..._xxxxxxxx)。请使用 get-task-status 查询进度：查询间隔不少于 10 秒；若返回 waiting_user，请立即停止轮询并告知用户在 IDE 中完成确认。
```

- taskId 在文本里，不在结构化字段中。
- 使用 `ide-get-task-status` 轮询，MRS 任务建议 ≥10 秒间隔；返回文本包含 `任务状态: success|failed|...` 和日志。
- `mrs-silent-build` 已弃用；为兼容旧调用，桥接器仍会在其被显式调用时创建本地任务，提交文本会带 DEPRECATED 警告并注明“本地静默构建任务”；`ide-get-task-status` 先查桥接器本地任务表，未命中再转发给 MRS。新任务不应再使用它。
- 遇到 `waiting_user` 停止轮询，等待用户在 MRS 界面确认/保存。
- 提交任务不代表完成。

## 5. 桥接器行为

`bridge/mrs_sse_bridge.py`：

- 标准输入/输出使用换行分隔的 JSON-RPC；stdout 仅输出 MCP 消息，日志均写 stderr。
- 支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call` 等基础方法；`ping` 等基础方法不依赖 MRS。
- `initialize` 会根据客户端请求返回协议版本、`serverInfo`（`mrs-ide-bridge` 0.2.0）和简要 instructions（含多实例发现、`mrs-discover`、`mrsTarget`、构建与调试规则）。
- `tools/list` 触发一次强制发现，并从第一个可用的 MRS 实例获取工具列表；随后为每个 MRS 工具 schema 注入可选字符串属性 `mrsTarget`，并追加 `mrs-discover` 与已弃用的 `mrs-silent-build`（共 87 + 2 = 89 个，随 MRS 工具数变化）。`mrs-silent-build` 的描述以 `DEPRECATED —` 开头；不会改写或替换 `ide-build-project` / `ide-rebuild-project`。
- `tools/call` 先取出 `mrsTarget`（不转发给 MRS），按目标解析到 SSE 端口，再通过该端口的持久 SSE 会话转发。单实例且未传目标时默认使用该实例；多实例且无法从路径参数/任务映射推断时返回错误，不随机选择窗口。
- 每个 MRS 端口维护独立的 `MrsSseClient` 与操作锁；不同端口可并行，同一端口的操作串行化。连接失败时只关闭该端口会话，下次调用重新发现/连接。
- 发现结果在进程内缓存 20 秒；显式 `mrsTarget` 未命中、`mrs-discover` 调用、`tools/list` 会强制刷新。目标路径命中 `unmappedProjects` 时给出“工程未打开”错误。
- 对 SSE 的 `endpoint` 事件做本地回环校验，拒绝非回环或非同端口的消息地址。
- 子进程调用（`tasklist` / `netstat` / PowerShell）使用 `CREATE_NO_WINDOW`，避免弹出控制台。
- 只有显式调用 `mrs-silent-build` 时，桥接器才会创建本地构建任务；提交文本和任务日志都会带弃用警告。`ide-get-task-status` 优先匹配本地任务，其余转发给 MRS。
- 不调用 MRS CLI、窗口管理或焦点相关 API。

### 5.1 多实例目标解析（`mrsTarget`）

目标解析顺序：

1. 若调用 `ide-get-task-status` 且未传 `mrsTarget`：先查本地任务表，再查本进程记录的 `taskId → 端口` 映射；命中即路由。
2. 显式 `mrsTarget`：
   - 直接匹配 `instanceId`（`mrs-<port>`）、端口、SSE URL、唯一窗口标题；
   - 再匹配 `mappings` 中的唯一工程名、工程目录、`.wvproj`（含目录内文件路径的最长前缀）；
   - 再匹配各实例的 `activeProjectPath` / `bindDir` 前缀；
   - 未命中则刷新一次发现后重试；仍失败时，如果路径属于 `unmappedProjects` 则提示“未打开”，否则报未知目标并列出实例与映射；
   - 匹配多个实例时报歧义；不做任意选择。
3. 未传 `mrsTarget`：
   - 仅一个实例：使用该实例（兼容 v0.1.x 单窗口行为）；
   - 多个实例：从 `projectPath`、`filePath` 等字符串参数中提取路径，按最长工程目录匹配；`projectName` 参数按工程名匹配；推断失败/歧义时报错要求传 `mrsTarget`。

`mrsTarget` 只是桥接器侧的选择参数，不会出现在转发给 MRS 的 `arguments` 中。

### 5.2 并发请求与任务路由

- `serve()` 为每个带 `id` 的客户端请求启动独立守护线程（信号量上限 32）；`_send()` 使用输出锁保护 stdout。因此不同 MRS 实例的请求可并行处理并乱序返回，DSH 按 JSON-RPC id 关联。
- 每个端口有独立操作锁；同一实例即使收到多个并发请求也会串行执行。发现过程使用临时 SSE 会话，不占用持久会话锁。
- 转发任何 MRS 工具响应后，桥接器用正则 `task_[A-Za-z0-9_-]+` 提取 task ID 并记录到发起端口（最多 2000 条；超限时清理 12 小时前的条目）。`ide-get-task-status` 未传目标时优先按该映射路由。
- 任务映射只保存在当前桥接器进程内；重启后丢失，可用显式 `mrsTarget` 继续轮询。
- 桥接器不实现硬件级同步屏障；多板同步由调用方对每个 `mrsTarget` 发同一工具并核对结果完成。

### 5.3 已弃用（DEPRECATED）的本地 make 兼容工具

`mrs-silent-build` 已弃用，仅为向后兼容旧调用保留；不应再被加载或使用。其旧实现仍然存在（参数：可选 `projectPath`、可选 `clean`）：

1. 读取 `<project>/obj/makefile`，从其中的 `*-gcc` 命令解析所需工具链；在 MRS 安装目录的 `resources/app/resources/win32/components/WCH/Toolchain/*/bin` 中定位对应的编译器（支持 GCC8/12/15、ARM）。MRS 根目录优先取 `MRS_ROOT`，其次从正在运行的 MRS 进程可执行路径推导，最后回退到 `C:\MounRiver\MounRiver_Studio3`。
2. 使用 MRS 自带的 `others/Build_Tools/Make/bin/make.exe`，并用 Git for Windows 的 `usr\bin` 补充 `cmp`、`tr`、`sort`、`mv` 等 makefile 所需工具。
3. 子进程以 `CREATE_NO_WINDOW` 运行，`cwd=<project>/obj`；默认执行 `make -j4 all`，`clean=true` 时先执行 `make clean`。
4. 将 stdout/stderr 合并捕获（UTF-8，替换无效字节）；任务日志只保留最后 12000 字符用于回报。成功/失败取决于 make 退出码。
5. 若 `.cproject` 比 `obj/makefile` 新，在日志中给出 makefile 可能过期的警告；不会自行改写 makefile。`obj/makefile` 缺失时直接返回 `isError`。

该工具不调用 MRS 的构建命令，也不使用 MRS 的构建编排；它不是默认编译方式，已标记为 DEPRECATED，调用会返回弃用警告。

### 5.4 MRS 构建进度窗口机制（代码与实测）

为了在不替换 MRS 构建流程的前提下避免构建窗口抢前台，检查了 MRS 扩展（`extensions/mrs-team.mrs-vscode/out/extension.js`）与 workbench（`out/vs/workbench/workbench.desktop.main.js`）：

- 正常构建 `mrs-vscode.build` → `buildFromSourceProgressMonitor()` 使用 `withProgress`；进度位置由 `mrsplugin.build.progressbarType` 决定：
  - 默认 `"Progress Window"` → `viewId: "MRSModalProgressbar"`；
  - `"Notification"` → `ProgressLocation.Notification`。
- MRS workbench 将 `MRSModalProgressbar` 映射到 `MRSDialogScrolled`（数值 99），并调用 `createProgressWindow(...)` 创建一个独立的进度窗口；`build` 内部还会调用 `buildOutputChannel.show(true)` 显示构建输出面板，并通过原始 `child_process.spawn("make", ...)` 启动 make。
- 把用户设置改为 `"mrsplugin.build.progressbarType": "Notification"` 后，进度改用标准通知，不再调用 `createProgressWindow`。
- 受控实测（2026-12-15，活动工程 CH587W，MRS 3.0.0）：设置 `Notification` 后触发一次原 MRS 增量构建（`make -j16 all`，日志记录耗时 2.274s，任务成功）；同时以 100ms 采样监控可见窗口与前台窗口，**构建期间未出现新窗口，前台窗口保持不变**（仍为 DeepSeek Harness）。构建输出面板的更新没有导致 MRS 抢前台，且本次没有观察到 make 控制台窗口。

注意：这依赖 MRS 的设置名和内部实现；MRS 升级后需重新确认。该设置只覆盖构建进度窗口，`ide-build-all`、下载、调试等仍可能使用或显示 MRS 界面。MRS 扩展还注册了内部 `mrs-vscode.buildSilent` / `rebuildSilent` 等命令（走 `build0`，不显示进度/输出面板），但它们没有通过 `mrs-ide-tools` 暴露；本插件没有修改 MRS 文件来调用它们。

## 6. 插件与 skill 注册

`cordis.patch.yml` 插入两行：

- `mrs-ide-bridge`：官方 MCP 客户端，`serverName: mrs_ide`，通过 stdio 启动桥接器，并设置 `toolLoading: on-demand`。
- `mrs-ide-skill`：相对路径 `./index.js`，读取随包的 `skills/mrs-ide/SKILL.md`，通过 `ctx.skills.register` 注册 `mrs-ide` skill。

路径解析使用 DSH Loader 的 `!!js` 表达式在挂载时求值：

- `MRS_PYTHON` 环境变量，或 MRS 3 默认 Python 路径；
- `MRS_BRIDGE` 环境变量，或扫描 `DSH_HOME` / `%USERPROFILE%\.dsh` 下各 profile 的 `node_modules/dsh-mrs-ide/bridge/mrs_sse_bridge.py`；
- `MRS_IDE_MCP_PORTS`（逗号分隔端口列表，可选）、`MRS_IDE_MCP_PORT`（旧单端口限制，可选）与 `MRS_OPENCODE_CONFIG_DIR`（可选状态/绑定目录覆盖）透传给桥接器；
- `MRS_ROOT` 透传给桥接器（仅已弃用的 `mrs-silent-build` 兼容工具使用）。

这些行为在 DSH 0.3.0-rc.2 上验证过。MRS 的 SSE 协议本身为未公开接口，若未来 MRS 修改传输协议或路径，桥接器需要同步更新。

## 7. 参考的实测覆盖

- MCP `initialize` + `tools/list`：MRS 87 个工具；桥接器暴露 89 个工具（含 `mrs-discover` 与已弃用的 `mrs-silent-build`），MRS 工具 schema 均含可选 `mrsTarget`。
- 多实例发现与映射（v0.2.0）：
  - 真实单窗口：`mrs-discover` 找到 `mrs-52053`（PID 33196 / 窗口 PID 30004，`CH587W - MounRiver Studio`），活动工程 `C:\GitProject\CH32TidyComponent\Center`，映射 `CH587W.wvproj` ↔ `mrs-52053` ↔ `http://127.0.0.1:52053/sse`；`unmappedProjects` 找到 CH592F。
  - 两个模拟 MRS SSE 实例：验证发现、映射、目标形式（instanceId/端口/工程名/目录/`.wvproj`/SSE URL）、无目标歧义报错、未知目标/未打开工程报错、`projectPath`/`filePath` 推断、taskId 自动路由、不同实例并发（0.6s 调用重叠完成）。
  - 模拟解决方案窗口：一个实例映射两个工程（`PROJ1`/`PROJ2`）到同一 SSE 端点，非活动工程名/`.wvproj` 可路由到该实例。
- 真实双 MRS 窗口（v0.2.0 后续验证）：两个 CH592F 复制工程 `CH592F1`/`CH592F2` 分别在独立 MRS 窗口打开，SSE 端口 `56749`/`56790`；`mrs-discover` 得到两条活动工程映射；按 `instanceId`/`.wvproj` 路径路由成功，按重名工程 `CH592F` 被正确报歧义；两窗口共享主进程 PID 与窗口标题。详见 [VERIFICATION.md](VERIFICATION.md) 第 9.4 节。
- 真实多板 WCH-Link 同步调试未在测试环境中执行（无 WCH-Link/多板硬件）。
- 只读调用：`ide-get-root-type`、`ide-get-projectToOperate`、`ide-get-installed-toolchain`、`ide-check-link-status`、多个工程属性查询和 `ide-get-template-structure`。
- 写操作：`ide-edit` 修改工程内 `Main.c` 注释后 `ide-build-project` 编译成功（随后移除了测试注释）。
- 原 MRS 构建防弹窗：设置 `mrsplugin.build.progressbarType = "Notification"` 后，在 CH587W 活动工程执行原 MRS 增量构建成功（`make -j16 all`，2.274s）；100ms 窗口监控未发现新窗口或前台切换。
- 静默构建（v0.1.1 历史验证，v0.1.3 起弃用）：在 CH592F 测试工程上验证 `mrs-silent-build`（clean 重编）与旧自动静默映射均成功；v0.1.2 起自动映射已移除，v0.1.3 起该工具标记为 DEPRECATED，仅保留兼容调用。
- 并发：3 个独立 SSE 客户端同时调用 `initialize` / `tools/list` / `ide-get-root-type` 成功。
- 具体记录见 [VERIFICATION.md](VERIFICATION.md)。
