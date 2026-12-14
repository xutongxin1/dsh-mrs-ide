# 协议与实现说明

本文记录本插件所依赖的 MRS 3 内部接口的实测行为，以及桥接器的实现方式。MRS 的 `mrs-ide-tools` 不是公开 API，后续版本可能变化。

## 1. 总体链路

```text
DSH
  └─ @deepseek-ai/dsh-mcp-client（stdio 传输）
       └─ bridge/mrs_sse_bridge.py（标准 MCP stdio 服务）
            └─ MRS 扩展宿主进程上的 mrs-ide-tools（legacy HTTP+SSE）
```

DSH 内置的 `@deepseek-ai/dsh-mcp-client` 只支持 `stdio` 和 `streamable-http`，不支持 legacy SSE。桥接器在 DSH 侧模拟一个 stdio MCP 服务，再把 `tools/list` 和 `tools/call` 转发给 MRS 的 SSE 端点。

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
- 工具数量：测试时为 87 个（具体数量随 MRS 版本可能变化）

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
- 使用 `ide-get-task-status` 轮询，建议 ≥10 秒间隔；返回文本包含 `任务状态: success|failed|...` 和日志。
- 遇到 `waiting_user` 停止轮询，等待用户在 MRS 界面确认/保存。
- 提交任务不代表完成。

## 5. 桥接器行为

`bridge/mrs_sse_bridge.py`：

- 标准输入/输出使用换行分隔的 JSON-RPC；stdout 仅输出 MCP 消息，日志均写 stderr。
- 支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call` 等基础方法；工具列表与调用全部转发给 MRS。
- `initialize` 会根据客户端请求返回协议版本、`serverInfo`（`mrs-ide-bridge` 0.1.0）和简要 instructions。
- 在收到 `tools/list` / `tools/call` 时再连接 MRS，避免在 DSH 尚未请求工具时占用 SSE 会话。
- 一次只维护一个到 MRS 的 SSE 会话；连接失败时关闭会话，下次调用重新发现并连接。
- 对 SSE 的 `endpoint` 事件做本地回环校验，拒绝非回环或非同端口的消息地址。
- 子进程调用（`tasklist` / `netstat` / PowerShell）使用 `CREATE_NO_WINDOW`，避免弹出控制台。
- 不调用 MRS CLI、窗口管理或焦点相关 API。

工具调用超时默认 60 秒（单次 HTTP 请求）；如果 MRS 工具本身是异步的，它会在超时前返回 taskId，由调用方继续轮询。

## 6. 插件与 skill 注册

`cordis.patch.yml` 插入两行：

- `mrs-ide-bridge`：官方 MCP 客户端，`serverName: mrs_ide`，通过 stdio 启动桥接器，并设置 `toolLoading: on-demand`。
- `mrs-ide-skill`：相对路径 `./index.js`，读取随包的 `skills/mrs-ide/SKILL.md`，通过 `ctx.skills.register` 注册 `mrs-ide` skill。

路径解析使用 DSH Loader 的 `!!js` 表达式在挂载时求值：

- `MRS_PYTHON` 环境变量，或 MRS 3 默认 Python 路径；
- `MRS_BRIDGE` 环境变量，或扫描 `DSH_HOME` / `%USERPROFILE%\.dsh` 下各 profile 的 `node_modules/dsh-mrs-ide/bridge/mrs_sse_bridge.py`。

这些行为在 DSH 0.3.0-rc.2 上验证过。MRS 的 SSE 协议本身为未公开接口，若未来 MRS 修改传输协议或路径，桥接器需要同步更新。

## 7. 参考的实测覆盖

- MCP `initialize` + `tools/list`：87 个工具。
- 只读调用：`ide-get-root-type`、`ide-get-projectToOperate`、`ide-get-installed-toolchain`、`ide-check-link-status`、多个工程属性查询和 `ide-get-template-structure`。
- 写操作：`ide-edit` 修改工程内 `Main.c` 注释后 `ide-build-project` 编译成功（随后移除了测试注释）。
- 并发：3 个独立 SSE 客户端同时调用 `initialize` / `tools/list` / `ide-get-root-type` 成功。
- 具体记录见 [VERIFICATION.md](VERIFICATION.md)。
