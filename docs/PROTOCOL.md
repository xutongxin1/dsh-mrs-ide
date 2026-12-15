# 协议与实现说明

本文记录本插件所依赖的 MRS 3 内部接口的实测行为，以及桥接器的实现方式。MRS 的 `mrs-ide-tools` 不是公开 API，后续版本可能变化。

## 1. 总体链路

```text
DSH
  └─ @deepseek-ai/dsh-mcp-client（stdio 传输）
       └─ bridge/mrs_sse_bridge.py（标准 MCP stdio 服务）
            ├─ MRS 扩展宿主进程上的 mrs-ide-tools（legacy HTTP+SSE；默认构建也走这里）
            └─ 已弃用（DEPRECATED）的 mrs-silent-build 兼容工具：仅旧调用保留
```

DSH 内置的 `@deepseek-ai/dsh-mcp-client` 只支持 `stdio` 和 `streamable-http`，不支持 legacy SSE。桥接器在 DSH 侧模拟一个 stdio MCP 服务，再把 `tools/list` 和 `tools/call` 转发给 MRS 的 SSE 端点。编译使用 MRS 自己的 `ide-build-project` / `ide-rebuild-project`；`mrs-silent-build` 已弃用，仅为向后兼容保留，默认不会被自动使用，也不应再使用。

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
- 工具数量：MRS 自身测试时为 87 个（具体数量随 MRS 版本可能变化）；桥接器还会在 `tools/list` 中保留已弃用的兼容工具 `mrs-silent-build`，DSH 侧共暴露 88 个。

当前测试环境中，`/health`、`/sse`、`/message` 不需要鉴权，并且响应头带 `Access-Control-Allow-Origin: *`。因此：

- 只适合作为本机内部接口使用；
- 不要将端口转发/暴露到局域网或公网；
- 不要假设其它进程不能访问它。

## 3. 端口发现

MRS 的 IDE MCP 端口不是固定的。测试中曾观察到：

- 扩展宿主进程的 MCP 端口在一次窗口重载后从 `52283` 变为 `53492`；
- `%USERPROFILE%\.config\opencode\mrs-serve-state.json` 可能缺失；
- `%USERPROFILE%\.config\opencode\mcp-bind\*.json` 可能保留旧端口；
- MRS 扩展宿主还会监听模型鉴权端口（例如 `53493`），不能误当作 MCP 端口。

桥接器的发现流程：

1. 读取 `~/.config/opencode/mrs-serve-state.json` 的 `mcpPort`（存在时）。
2. 读取 `~/.config/opencode/mcp-bind/*.json` 的 `port`（存在时）。
3. 通过 `tasklist` 找出 `MounRiver Studio 3.exe` 的 PID，通过 `netstat`（失败时用 PowerShell `Get-NetTCPConnection`）列出这些 PID 在本机回环上监听的端口。
4. 对每个候选端口请求 `/health`，确认：
   - `protocol == "mcp"`
   - `transport == "sse"`
   - 工具列表包含 `ide-get-root-type`
5. 唯一有效端口即目标；多个有效端口时报错并列出候选，要求设置 `MRS_IDE_MCP_PORT`。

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
- 支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call` 等基础方法。
- `initialize` 会根据客户端请求返回协议版本、`serverInfo`（`mrs-ide-bridge` 0.1.3）和简要 instructions。
- 在收到 `tools/list` / `tools/call` 时再连接 MRS，避免在 DSH 尚未请求工具时占用 SSE 会话。
- 一次只维护一个到 MRS 的 SSE 会话；连接失败时关闭会话，下次调用重新发现并连接。
- 对 SSE 的 `endpoint` 事件做本地回环校验，拒绝非回环或非同端口的消息地址。
- 子进程调用（`tasklist` / `netstat` / PowerShell）使用 `CREATE_NO_WINDOW`，避免弹出控制台。
- `tools/list` 在 MRS 的 87 个工具之后保留已弃用的 `mrs-silent-build`，其描述以 `DEPRECATED —` 开头。它**不会**改写或替换 `ide-build-project` / `ide-rebuild-project`；这两个工具原样转发给 MRS。
- 只有显式调用 `mrs-silent-build` 时，桥接器才会创建本地构建任务；提交文本和任务日志都会带弃用警告。`ide-get-task-status` 优先匹配本地任务，其余转发给 MRS。
- 不调用 MRS CLI、窗口管理或焦点相关 API。

### 5.1 已弃用（DEPRECATED）的本地 make 兼容工具

`mrs-silent-build` 已弃用，仅为向后兼容旧调用保留；不应再被加载或使用。其旧实现仍然存在（参数：可选 `projectPath`、可选 `clean`）：

1. 读取 `<project>/obj/makefile`，从其中的 `*-gcc` 命令解析所需工具链；在 MRS 安装目录的 `resources/app/resources/win32/components/WCH/Toolchain/*/bin` 中定位对应的编译器（支持 GCC8/12/15、ARM）。MRS 根目录优先取 `MRS_ROOT`，其次从正在运行的 MRS 进程可执行路径推导，最后回退到 `C:\MounRiver\MounRiver_Studio3`。
2. 使用 MRS 自带的 `others/Build_Tools/Make/bin/make.exe`，并用 Git for Windows 的 `usr\bin` 补充 `cmp`、`tr`、`sort`、`mv` 等 makefile 所需工具。
3. 子进程以 `CREATE_NO_WINDOW` 运行，`cwd=<project>/obj`；默认执行 `make -j4 all`，`clean=true` 时先执行 `make clean`。
4. 将 stdout/stderr 合并捕获（UTF-8，替换无效字节）；任务日志只保留最后 12000 字符用于回报。成功/失败取决于 make 退出码。
5. 若 `.cproject` 比 `obj/makefile` 新，在日志中给出 makefile 可能过期的警告；不会自行改写 makefile。`obj/makefile` 缺失时直接返回 `isError`。

该工具不调用 MRS 的构建命令，也不使用 MRS 的构建编排；它不是默认编译方式，已标记为 DEPRECATED，调用会返回弃用警告。

### 5.2 MRS 构建进度窗口机制（代码与实测）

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
- `MRS_ROOT` 透传给桥接器（仅已弃用的 `mrs-silent-build` 兼容工具使用）。

这些行为在 DSH 0.3.0-rc.2 上验证过。MRS 的 SSE 协议本身为未公开接口，若未来 MRS 修改传输协议或路径，桥接器需要同步更新。

## 7. 参考的实测覆盖

- MCP `initialize` + `tools/list`：MRS 87 个工具；桥接器暴露 88 个工具（含已弃用的 `mrs-silent-build`）。
- 只读调用：`ide-get-root-type`、`ide-get-projectToOperate`、`ide-get-installed-toolchain`、`ide-check-link-status`、多个工程属性查询和 `ide-get-template-structure`。
- 写操作：`ide-edit` 修改工程内 `Main.c` 注释后 `ide-build-project` 编译成功（随后移除了测试注释）。
- 原 MRS 构建防弹窗：设置 `mrsplugin.build.progressbarType = "Notification"` 后，在 CH587W 活动工程执行原 MRS 增量构建成功（`make -j16 all`，2.274s）；100ms 窗口监控未发现新窗口或前台切换。
- 静默构建（v0.1.1 历史验证，v0.1.3 起弃用）：在 CH592F 测试工程上验证 `mrs-silent-build`（clean 重编）与旧自动静默映射均成功；v0.1.2 起自动映射已移除，v0.1.3 起该工具标记为 DEPRECATED，仅保留兼容调用。
- 并发：3 个独立 SSE 客户端同时调用 `initialize` / `tools/list` / `ide-get-root-type` 成功。
- 具体记录见 [VERIFICATION.md](VERIFICATION.md)。
