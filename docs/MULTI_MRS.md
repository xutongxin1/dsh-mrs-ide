# 多 MRS / 多芯片 / 多板子同步调试

本页说明 v0.2.0 的多实例架构：如何发现多个 MRS 窗口、发现 `.wvproj` 工程文件、自动建立 **工程 ↔ MRS 实例 ↔ SSE** 的对应关系，以及如何用 `mrsTarget` 对多个芯片/板子执行同步调试。

## 1. 架构

v0.1.x 的桥接器一次只连接一个 MRS 窗口，多窗口时会报 “multiple MRS IDE MCP endpoints”。v0.2.0 改为**一个 stdio MCP 服务复用多个 MRS SSE 端点**：

```text
DSH
  └─ @deepseek-ai/dsh-mcp-client (stdio)
       └─ bridge/mrs_sse_bridge.py
            ├─ MRS 窗口 A ── mrs-ide-tools SSE 127.0.0.1:<portA>/sse ── 工程 A/CH587W
            ├─ MRS 窗口 B ── mrs-ide-tools SSE 127.0.0.1:<portB>/sse ── 工程 B/CH592F
            └─ ...（更多窗口）── ...
```

DSH 仍只看到原来的 `mrs_ide` MCP 服务；MRS 侧工具仍为 87 个、名称不变，桥接器另加 `mrs-discover` 并保留已弃用的 `mrs-silent-build` 兼容工具，共 89 个。每个 MRS 工具的 schema 增加一个可选参数 `mrsTarget`，用于选择目标 MRS 实例。

桥接器内部：

- 每个 SSE 端点有自己的 `MrsSseClient` 与操作锁；不同实例可并行，同一实例的调用串行化。
- stdio 请求由独立线程并发处理（最多 32 个并发请求），因此可以对多个目标同时发出暂停/继续/读状态等调用。
- MRS 提交任务返回的 `task_xxx` ID 会记录到对应实例；`ide-get-task-status` 默认按 taskId 自动路由。
- 每个实例的调用都走本机回环 SSE，不激活 MRS 窗口、不做窗口自动化。

## 2. 发现流程（`mrs-discover`）

调用方式（DSH 中先 `load_tools` 加载 `mrs-discover`）：

```json
{"name": "mrs-discover", "arguments": {"roots": ["C:\\GitProject"], "maxDepth": 3}}
```

`roots` 可选，表示额外扫描的绝对目录；`maxDepth` 默认 3（0–6）。省略 `roots` 时，桥接器仍会扫描以下**已知根目录**：

1. 每个活动 MRS 实例的当前工程目录；
2. `mcp-bind` 中与活动实例关联的目录；
3. MRS 最近工作区（`%APPDATA%\MounRiver Studio 3\User\workspaceStorage\*\workspace.json` 指向的 `.mrs-workspace` 文件中的工程目录）；
4. `%USERPROFILE%\mounriver-studio-projects`（MRS 默认工程目录，若存在）。

扫描 `.wvproj` 时会跳过 `.git`、`node_modules`、`obj`、`build` 等常见大目录，最多返回 500 个 `.wvproj`（超过会给出 `warnings`）。不要传入整个磁盘根目录；传入项目父目录即可。

发现过程：

1. **枚举 MRS SSE 端点**
   - 读取 `mrs-ide-tools` 监听端口（MRS 进程在本机回环的监听端口）；
   - 读取 `%USERPROFILE%\.config\opencode\mrs-serve-state.json` 与 `mcp-bind\*.json` 中的候选端口；
   - 对候选端口请求 `/health`，要求 `protocol=mcp`、`transport=sse` 且工具列表包含 `ide-get-root-type`；
   - 通过进程父子关系尽力把 SSE 监听 PID 映射到 MRS 主窗口 PID 与窗口标题。
2. **探测每个实例的活动工程（只读）**
   - `ide-get-root-type`：解析根类型（单工程/解决方案/源码目录）及工程名；
   - `ide-get-projectToOperate`：获取该窗口当前活动工程路径；
   - 不传 `projectName`，不会切换活动工程；不调用任何下载/调试/构建工具。
3. **关联 `.wvproj` 与工作区**
   - 在活动工程目录查找 `.wvproj`；工程名优先取 `.project` 的 `<name>`，否则取 `.wvproj` 文件名；
   - 解析 `.mrs-workspace` 的 `folders` 与 `mrs.workspace.type`；
   - 将活动工程、`mcp-bind` 目录、已关联工作区目录下的工程与实例关联。
4. **生成映射**
   - 活动工程映射（`source: "active-project"`）是权威映射；
   - 解决方案窗口会额外尝试把同窗口的其他工程映射到同一实例（`source: "solution-workspace"` / `"solution-name"`）；
   - 未映射到任何实例的 `.wvproj` 进入 `unmappedProjects`；
   - 冲突/歧义写入 `warnings`。

### 输出示例（实测：单 MRS 窗口，CH587W）

```json
{
  "generatedAt": "2026-12-15T18:17:56+08:00",
  "serverVersion": "0.2.0",
  "instances": [
    {
      "instanceId": "mrs-52053",
      "port": 52053,
      "endpoint": "http://127.0.0.1:52053/sse",
      "pid": 33196,
      "windowPid": 30004,
      "windowTitle": "CH587W - MounRiver Studio",
      "bindDir": "c:\\GitProject\\CH32TidyComponent\\Center",
      "rootKind": "project",
      "projectNames": ["CH587W"],
      "activeProjectPath": "C:\\GitProject\\CH32TidyComponent\\Center",
      "activeWvproj": "C:\\GitProject\\CH32TidyComponent\\Center\\CH587W.wvproj",
      "workspaceFiles": [
        "c:\\GitProject\\CH32TidyComponent\\Center\\.mrs\\CH587W-1797263914101.mrs-workspace"
      ],
      "mappedProjects": ["CH587W"],
      "error": null
    }
  ],
  "mappings": [
    {
      "projectName": "CH587W",
      "projectDir": "C:\\GitProject\\CH32TidyComponent\\Center",
      "wvproj": "C:\\GitProject\\CH32TidyComponent\\Center\\CH587W.wvproj",
      "wvprojFiles": ["C:\\GitProject\\CH32TidyComponent\\Center\\CH587W.wvproj"],
      "active": true,
      "instanceId": "mrs-52053",
      "port": 52053,
      "endpoint": "http://127.0.0.1:52053/sse",
      "windowTitle": "CH587W - MounRiver Studio",
      "rootKind": "project",
      "source": "active-project",
      "target": "mrs-52053"
    }
  ],
  "unmappedProjects": [
    {
      "projectName": "CH592F",
      "projectDir": "c:\\Users\\xtx\\mounriver-studio-projects\\CH592F",
      "wvproj": "c:\\Users\\xtx\\mounriver-studio-projects\\CH592F\\CH592F.wvproj"
    }
  ],
  "searchRoots": ["..."],
  "maxDepth": 3,
  "warnings": []
}
```

当打开第二个 MRS 窗口（如 CH592F 工程）后，`instances` 会有两条，`mappings` 会分别指向各自的 `instanceId`/`port`/`endpoint`；`unmappedProjects` 中对应的 CH592F 会消失。**请以最新一次 `mrs-discover` 的实际结果为准。**

## 3. `mrsTarget` 选择规则

`mrsTarget` 是所有 MRS 工具的可选字符串参数，桥接器消费后不会转发给 MRS。可用值：

| 值 | 示例 | 说明 |
|---|---|---|
| `instanceId`（推荐） | `mrs-52053` | 与当前 SSE 端口绑定；MRS 重启后端口可能变化，需重新发现 |
| SSE 端口 | `52053` | 等价于对应实例 |
| SSE URL | `http://127.0.0.1:52053/sse` | 同上 |
| 工程目录 | `C:\GitProject\...\Center` | 映射到该工程所在实例；目录内文件路径也可按最长前缀匹配 |
| `.wvproj` 路径 | `...\CH587W.wvproj` | 映射到该工程所在实例 |
| 唯一工程名 | `CH587W` | 仅当工程名在映射中唯一时可用；复制工程可能重名（如两个 `CH592F`），重名会报歧义 |
| 唯一窗口标题 | `CH587W - MounRiver Studio` | 仅当窗口标题唯一时可用；实测多个 MRS 窗口可共享同一主进程和标题，不要依赖标题区分多窗口 |

解析优先级/行为：

1. 显式 `mrsTarget`：先查当前发现缓存；找不到会强制刷新一次再查；仍找不到则报错并列出实例/映射。
   - 若目标路径在 `unmappedProjects` 中（磁盘上有 `.wvproj` 但未在任何 MRS 窗口打开），会明确提示“未打开”，不会猜测一个窗口。
   - 若匹配多个实例（如重名工程、路径同时落在多个关联范围且无法用最长前缀区分），报歧义。
2. 未传 `mrsTarget` 时：
   - `ide-get-task-status` 先按已知 taskId → 实例映射路由；
   - 只有一个实例：默认使用该实例（兼容旧行为）；
   - 多个实例：从 `projectPath`/`filePath` 等路径参数、`projectName` 参数按最长工程目录前缀推断；推断失败则报错要求传 `mrsTarget`，**不会随机选窗口**。

多实例时请始终显式传 `mrsTarget`，尤其是 `ide-build-project`、`ide-download-project`、`ide-start-debug-project`、`ide-debug-*` 这类没有工程路径参数的调用。

## 4. `.wvproj` 发现与未打开工程

- 发现来源：活动工程目录 + 已知工作区/默认目录 + 调用时传入的 `roots`。
- 工程名优先取 `.project` 的 `<name>`；否则取 `.wvproj` 文件名。
- 只有正在某个 MRS 窗口中打开的工程才会进入 `mappings`。其它 `.wvproj` 列在 `unmappedProjects`。
- 如果用户要调试的芯片/板子对应的工程在 `unmappedProjects`：
  1. 告知用户该工程已找到但没有在 MRS 中打开；
  2. 请用户为它打开一个独立的 MRS 窗口；
  3. 重新 `mrs-discover`，确认该工程进入 `mappings` 后再操作。
- 不要用 `ide-open-project` 擅自打开工程或改变 MRS 状态，除非用户明确要求。
- 默认扫描不会遍历整个磁盘；用户工程如果不在已知工作区/默认目录，请在 `roots` 中传入其父目录（例如 `C:\GitProject`），或让用户提供路径。

## 5. 一对一限制（重要）

| 场景 | 映射结果 | 建议 |
|---|---|---|
| 每个 MRS 窗口一个单工程 | 严格 1:1：工程 ↔ 实例 ↔ SSE | 多芯片/多板子同步调试推荐这种布局 |
| 一个 MRS 窗口打开解决方案（多个工程） | 可能 1 个实例映射多个工程 | 严格 1:1 无法保证；部分 MRS 工具只作用于该窗口的活动工程 |
| 同一工程在多个窗口打开 | 可能产生多个映射/警告 | 停止并询问用户，避免误操作 |
| `.wvproj` 存在但未打开 | 仅 `unmappedProjects` | 请用户打开对应窗口后重新发现 |

实测补充（两个复制工程 `CH592F1`/`CH592F2`）：两个 MRS 窗口可共享同一个 MRS 主进程（`windowPid` 相同）和窗口标题（`CH592F - MounRiver Studio`），两个工程的 `.project` 名也相同（`CH592F`）。桥接器仍通过各自的扩展宿主/SSE 端口和活动工程路径得到两条独立映射；操作时请用 `instanceId`（如 `mrs-56749` / `mrs-56790`）或工程目录/`.wvproj` 完整路径。用工程名 `CH592F` 作为 `mrsTarget` 会正确报歧义并列出两条映射。

**映射不等于硬件映射**：工程的 `.wvproj`/SSE 对应关系不能证明该 MRS 窗口连接的是哪块板子、哪个 WCH-Link、哪颗芯片。多板调试前必须让用户确认每个窗口的探针/板子，并逐目标执行 `ide-check-link-status`、`ide-check-mcu-type-match` 等检查。

## 6. 多芯片/多板子同步调试流程

> 以下操作仅在用户明确授权调试/烧录的目标范围内执行。

1. **发现与目标表**
   - 调用 `mrs-discover`（必要时传 `roots`）；
   - 从 `mappings` 为每个芯片/板子选一个目标（推荐 `instanceId` 或 `projectDir`）；
   - 若两个目标共享同一个 `instanceId`，先询问用户/调整为每工程一个 MRS 窗口。
2. **逐目标硬件检查**（每个目标都带自己的 `mrsTarget`）
   - `ide-check-link-status`
   - 必要时 `ide-check-mcu-type-match`、`ide-check-before-debug`
   - 任一目标无链路/型号不匹配，停止该目标并报告。
3. **逐目标启动调试**
   - `ide-start-debug-project` + 各自 `mrsTarget`；
   - 用 `ide-get-task-status` 轮询每个 taskId 到终态；不要用 A 的结果推断 B。
4. **同步操作**
   - 对每个目标调用同一调试工具并带各自 `mrsTarget`，例如 `ide-debug-pause`、`ide-debug-continue`、`ide-debug-step-over`、`ide-debug-set-breakpoint`、`ide-debug-read-variable`、`ide-debug-read-register`、`ide-debug-read-memory`、`ide-debug-read-callstack`；
   - 不同目标的工具调用可以并行发出；桥接器并发处理不同实例。对同一实例的调用会串行化，不要并行发出状态相互依赖的命令；
   - “同步暂停/单步/继续”：向所有目标发出操作后，收集并核对每个目标的返回/状态；桥接器不提供硬件级同步屏障、触发对齐或周期精确保证；
   - 任务型操作继续按 taskId 轮询（可用 `mrsTarget` 显式指定）。
5. **结束**
   - 对每个目标调用 `ide-stop-debug-project`（带对应 `mrsTarget`）；
   - 确认所有调试会话已停止，再汇报结果。

示例：两个目标 `mrs-52053` 与 `mrs-52110` 同时暂停：

```json
{"name": "ide-debug-pause", "arguments": {"mrsTarget": "mrs-52053"}}
{"name": "ide-debug-pause", "arguments": {"mrsTarget": "mrs-52110"}}
```

（在支持并行工具调用的会话中可放在同一轮发出；桥接器会并行处理。）

## 7. 并发与任务路由

- `serve()` 为每个客户端请求启动独立线程（信号量上限 32），响应写入有锁保护；MCP 响应可以乱序返回，按 JSON-RPC id 关联。
- 每个 MRS 端口有独立 SSE 客户端和操作锁；同一实例同时最多一个操作，避免 MRS 内部状态竞争。
- 任何 MRS 工具响应中出现的 `task_xxx` ID 都会记录到发起实例；`ide-get-task-status` 在未传 `mrsTarget` 时使用该映射。
- 若 taskId 来自旧会话、映射缺失或存在歧义，请显式传 `mrsTarget`（例如 `{"taskId": "...", "mrsTarget": "mrs-52110"}`）。
- 任务映射保存在桥接器进程内，最多 2000 条（超限时清理 12 小时前的条目）；重启桥接器后丢失，需要时可显式传 `mrsTarget`。

## 8. 配置与调试

- 自动发现（默认）：不设置 `MRS_IDE_MCP_PORT` / `MRS_IDE_MCP_PORTS`。
- `MRS_IDE_MCP_PORTS=52053,52110`：显式限定只使用这些 SSE 端口，适合自动发现异常或需要固定目标时；会跳过其他候选端口（仍需通过 `/health` 校验）。若设置，优先于 `MRS_IDE_MCP_PORT`。
- `MRS_IDE_MCP_PORT=52053`：旧的单端口限制；多 MRS 场景请移除。
- `MRS_OPENCODE_CONFIG_DIR`：可选，覆盖默认的 `%USERPROFILE%\.config\opencode`（状态/绑定文件目录），主要用于测试或非标准环境。
- 端口在 MRS 重启/窗口重载后会变化；`instanceId` 也随之变化。以最新 `mrs-discover` 结果为准；旧 `mrsTarget` 会报错并提示刷新/列出实例。

发现/路由是只读的：它只调用 `ide-get-root-type` 与 `ide-get-projectToOperate`，不会构建、下载、调试、打开/切换工程或让 MRS 窗口抢前台。桥接器仍需至少一个 MRS 实例在线才能提供 MCP 工具目录。

## 9. 验证状态

- 真实环境（单 MRS 窗口）：已验证 `mrs-discover` 对 CH587W（`mrs-52053`）与 `.wvproj` 的映射、按 `mrsTarget` 路由、单实例默认调用、taskId 记录/轮询。
- 模拟双实例集成测试：使用两个本地伪 MRS SSE 端点 + 两个临时 `.wvproj` 工程，验证了双实例发现、工程 ↔ 实例 ↔ SSE 映射、按实例/端口/工程名/目录/`.wvproj`/SSE URL 路由、多实例无目标时报错、未打开工程报错、按 `projectPath`/`filePath` 推断、taskId 自动路由、不同实例并发调用（两个 0.6s 调用在约 0.6s 内并发完成）。
- 模拟解决方案窗口测试：单个伪 MRS 实例返回解决方案根类型及两个工程，验证两个 `.wvproj` 均映射到同一实例/SSE，且非活动工程可用工程名或 `.wvproj` 路由到该实例。
- **真实双 MRS 窗口已验证（2026-12-15）**：两个 CH592F 复制工程 `CH592F1`/`CH592F2` 分别打开在独立 MRS 窗口中，SSE 端口 `56749`/`56790`，DSH `mrs-discover` 映射为 `mrs-56749 ↔ CH592F1`、`mrs-56790 ↔ CH592F2`；按实例/`.wvproj` 路径路由成功，按重名 `CH592F` 路由被正确拒绝为歧义。两窗口共享主进程 PID 与相同窗口标题；请用实例 ID 或工程路径区分。详见 [VERIFICATION.md](VERIFICATION.md) 第 9.4 节。
- **真实 WCH-Link/多板硬件调试尚未验证**：未连接多板/探针；真实多芯片/多板子同步调试、逐目标链路检查、探针归属与硬件级同步尚未验证。请按第 6 节逐目标核对；映射不代表探针/板子归属。
