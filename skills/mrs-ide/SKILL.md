---
name: mrs-ide
description: "Control one or more MounRiver Studio 3 (MRS) instances through DSH's mrs_ide MCP tools. Discover running MRS windows, their SSE endpoints and .wvproj projects, map project ↔ MRS instance ↔ SSE, and route multi-chip/multi-board synchronous build, flash, and debug operations with mrsTarget. Covers on-demand tool loading, async task polling, and minimizing MRS window disruption."
---

# MRS IDE 控制（单实例 / 多实例）

通过 DSH 的 `mrs_ide` MCP 工具操作一个或多个正在运行的 **MounRiver Studio 3 (MRS)** 窗口。
桥接器只访问本机回环 MCP/SSE 接口，不会激活或聚焦 MRS 窗口。不要调用 MRS CLI、窗口自动化或任何把 MRS 切到前台的操作。
编译默认使用 MRS 自身的构建流程（`ide-build-project` / `ide-rebuild-project`）；为避免 MRS 默认的独立构建进度窗口跳到前台，MRS 设置应将 `mrsplugin.build.progressbarType` 设为 `Notification`（详见“编译”）。

## 先决条件与工具加载

- MRS 正在运行，并已打开要操作的工程。多芯片/多板子时，建议**每个目标工程单独一个 MRS 窗口**（这样工程 ↔ MRS 实例 ↔ SSE 才能严格一一对应）。
- 若 MRS 尚未运行且需要打开工程（如用户要求打开工程/启动 MRS），按下一节“启动 MRS 并打开工程”操作；这不是擅自改变 MRS 状态。
- 工具是**按需加载**的：使用前先调用 `mcp__mrs_ide__load_tools`，参数是原始工具名数组。多实例任务建议先加载：

```json
{"tools": ["mrs-discover", "ide-get-root-type", "ide-get-projectToOperate", "ide-get-task-status"]}
```

- `mrs-discover` 是桥接器内置的只读发现工具，无需 MRS 窗口已有活动工程也可调用（但 `tools/list` 需要至少一个可连接的 MRS 实例）。
- MRS 工具（包括 `mrs-discover` 之外的约 87 个 IDE 工具）的输入 schema 都额外支持可选参数 `mrsTarget`。加载后按 `mcp__mrs_ide__<原始工具名>` 调用；下面提到工具时使用原始名。
- `mrs-silent-build` 已标记为**弃用（DEPRECATED）**，仅为向后兼容保留；**不要使用**。本地 make / 直接 GCC 构建不再作为工作流的一部分，编译一律使用 `ide-build-project` / `ide-rebuild-project`；若目标仓库另有构建规则（如 `AGENTS.md`），以仓库规则为准。
- 如果桥接器报告找不到 MRS、连接失败或映射冲突，先停下来告诉用户检查 MRS 是否运行、窗口/工程是否正确；若 MRS 未启动且需要打开工程，可按下一节启动/打开；否则不要自行切换工程、打开窗口或改用窗口自动化。

## 启动 MRS 并打开工程（当MRS未启动时）

`.wvproj` 的 Windows 文件关联就是 `"C:\MounRiver\MounRiver_Studio3\MounRiver Studio 3.exe" "%1"`，直接以 `.wvproj` 为参数启动 MRS 即可打开工程（0 字节的 `.wvproj` 也能打开，MRS 会按 `.cproject`/`.project` 加载）。

1. **启动 MRS 并传入 `.wvproj`**（等价于双击该文件）：

```powershell
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
$exe = 'C:\MounRiver\MounRiver_Studio3\MounRiver Studio 3.exe'
$proj = 'C:\path\to\Project\Project.wvproj'   # 改成目标工程的 .wvproj
Start-Process -FilePath $exe -ArgumentList ('"' + $proj + '"') -WorkingDirectory 'C:\MounRiver\MounRiver_Studio3'
```

   - **关键**：DSH 的 pwsh 环境带有 `ELECTRON_RUN_AS_NODE=1`（DSH 自身使用）。不先清除它，MRS/Electron 会被当作 Node 运行并立即退出（`exit code 0`，没有窗口）。用 `Start-Process -Environment` 或本会话先 `Remove-Item Env:ELECTRON_RUN_AS_NODE`。
   - 不传参数也可以启动 MRS，再在界面里打开；等待窗口标题出现 `<工程名> - MounRiver Studio`。
   - 启动 MRS 会创建窗口/可能切到前台，仅在 MRS 未启动且需要打开工程时使用；不要用窗口自动化、MRS CLI 或聚焦/键盘模拟。
2. **让桥接器连上**：MRS 启动后其 `mrs-ide-tools` MCP 服务才出现。若 `mrs_ide` 仍为 `disconnected`（DSH 启动时 MRS 尚未运行，插件首次发现失败），用 `plugin_manager` 将 `include:mrs-ide-bridge` 先 `enabled:false` 再 `enabled:true`（或重载插件/重启 DSH），然后调用 `mrs-discover`。
3. **确认工程**：`mrs-discover roots:[...]` 应返回 `instances[]` 与 `mappings[]`（`activeProjectPath`/`activeWvproj`）；单实例可直接用返回的 `instanceId` 作 `mrsTarget`。
4. **MRS 已运行但工程未打开**：先 `mrs-discover` 看 `unmappedProjects[]`；需要打开时用 `ide-open-project`（提供 `projectPath`/`.wvproj`）打开，再重新 `mrs-discover`。
5. **2026-12-16 实测**：清除 `ELECTRON_RUN_AS_NODE` 后以 `.wvproj` 启动，窗口标题为 `<工程名> - MounRiver Studio`；重载 `include:mrs-ide-bridge` 后 `mrs-discover` 返回运行实例（如 `mrs-62287`）；`ide-rebuild-project` 成功（日志给出 FLASH/RAM，warnings `[]`）。

## 多 MRS 发现与映射（多实例任务第一步）

在开始任何多 MRS、多芯片或多板子任务前，**先调用 `mrs-discover`**；推荐直接传用户工程可能所在的父目录（绝对路径）以发现未打开的 `.wvproj`：

```json
{"roots": ["C:\\GitProject", "C:\\Users\\<user>\\mounriver-studio-projects"], "maxDepth": 3}
```

`roots` 可省略；默认会扫描：各活动工程目录、MRS 最近工作区（`workspaceStorage` / `.mrs-workspace`）、MCP 绑定目录、`%USERPROFILE%\mounriver-studio-projects`。`maxDepth` 默认 3，范围 0–6。不要扫描整个磁盘；按需传入具体项目父目录。

返回的是 JSON 文本，重点字段：

- `instances[]`：每个正在运行的 MRS 实例，例如
  - `instanceId`: `mrs-<SSE端口>`（如 `mrs-52053`）
  - `port`、`endpoint`: `http://127.0.0.1:<port>/sse`
  - `pid`、`windowPid`、`windowTitle`: 进程/窗口信息（窗口标题为尽力识别）
  - `rootKind`、`projectNames`: 根类型（单工程/解决方案/源码目录）与工程名
  - `activeProjectPath`、`activeWvproj`: 该窗口当前活动工程及对应 `.wvproj`
  - `mappedProjects`、`workspaceFiles`、`bindDir`、`error`
- `mappings[]`：**工程 ↔ MRS 实例 ↔ SSE 一一对应关系**（多板任务的路由依据）。每条包含 `projectName`、`projectDir`、`wvproj`、`instanceId`、`port`、`endpoint`、`windowTitle`、`source`（如 `active-project`）和 `target`。多实例时优先使用 `instanceId` 或 `projectDir`/`wvproj` 作为 `mrsTarget`。
- `unmappedProjects[]`：扫描到但**未在任何 MRS 窗口打开**的 `.wvproj` 工程（含 `projectName`、`projectDir`、`wvproj`）。
- `warnings[]`、`searchRoots[]`、`maxDepth`、`generatedAt`：扫描范围与异常提示。

规则：

1. **先发现，后操作**：多实例时每次 MRS 工具调用都要带 `mrsTarget`。推荐用 `instanceId`（如 `mrs-52053`）或 `projectDir`/`.wvproj` 路径；也接受端口、SSE URL、唯一工程名。不要凭猜测选择窗口。**复制工程可能同名**（如 `CH592F1`/`CH592F2` 两个工程的 `.project` 都叫 `CH592F`），多个 MRS 窗口也可能共享同一主进程与相同窗口标题；此时必须用 `instanceId`、端口或工程目录/`.wvproj` 完整路径区分，不要用工程名或窗口标题。
2. 桥接器会从 `projectPath`/`filePath` 等路径参数以及已记录的任务 ID 推断目标；但**不要依赖推断**：多实例任务请显式传 `mrsTarget`，尤其是编译、下载、调试及其控制工具（这些工具通常没有路径参数）。
3. 对应用户目标时，把用户说的芯片/板子/工程名与 `mappings` 对应起来。若 `mappings` 中找不到目标，检查 `unmappedProjects`：在磁盘上找到但未打开的工程无法直接操作；用户明确要求打开时可用 `ide-open-project` 或按“启动 MRS 并打开工程”启动 `.wvproj`，否则告知用户“请在 MRS 中新建/打开该工程的窗口”，然后重新 `mrs-discover`。
4. 若 `warnings` 出现多实例争用同一工程、映射歧义，或 `mrsTarget` 匹配多个实例，**停止并询问用户**，不要随机选一个。
5. 增删 MRS 窗口、切换活动工程、MRS 重启或发现端口变化后，重新调用 `mrs-discover`；目标解析失败时也可重新发现。
6. **一对一限制**：映射以每个 MRS 窗口的**当前活动工程**为准。单工程窗口天然 1:1；解决方案窗口可能把多个工程映射到同一实例（`rootKind=solution`，非严格 1:1），且部分 MRS 工具作用于该窗口的活动工程。多芯片/多板子调试建议一工程一窗口；不要在未确认活动工程时对解决方案窗口批量操作。
7. 映射只解决“工程/窗口/SSE 端点”的对应，**不代表 WCH-Link/探针与板子的物理对应关系**。烧录/调试前仍需按目标分别检查链路和芯片型号。
8. `mrsTarget` 只是选择 MRS 实例的参数，不会被转发给 MRS；调用 `mrs-discover` 时不传 `mrsTarget`。

## 工程确认

- 单实例：照旧可用 `ide-get-root-type` → `ide-get-projectToOperate` 确认当前工程；也可先 `mrs-discover` 核对。
- 多实例：先 `mrs-discover` 取得映射，再对每个目标（带 `mrsTarget`）用 `ide-get-root-type` / `ide-get-projectToOperate` 核对根类型、活动工程路径。
  - **单工程**：直接使用该工程。
  - **解决方案**：需要切换活动工程时才用 `ide-get-projectToOperate` 的 `projectName`，并确认路径；这会改变该 MRS 窗口的活动工程，非用户要求不要调用。
  - **仅源码目录（无工程）**：工程级工具不可用，告知用户。
- 不要把 DSH 工作区路径当成 MRS 工程路径。
- 用户让只读查询时，不要顺便编译、改代码或动硬件。

## 多芯片 / 多板子同步调试

**高风险：烧录、擦除、读保护、启动/停止调试必须获得用户明确授权；每个目标都要单独确认。**

1. **建立目标表**：用 `mrs-discover` 的 `mappings` 为每个芯片/板子选定一个目标（推荐 `instanceId` 或 `projectDir`）。确认每个目标有独立 MRS 窗口；如果两个目标映射到同一个 `instanceId`，不要假设可以独立调试，先询问用户/调整为每工程一窗口。
2. **核对硬件归属（逐目标）**：用户需确认每个 MRS 窗口/工程配置的是对应板子的 WCH-Link/探针。然后带 `mrsTarget` 逐个调用只读检查：`ide-check-link-status`、必要时 `ide-check-mcu-type-match`、`ide-check-before-debug`。任一目标没有链路、型号不匹配或映射有疑点时，停止该目标并报告，不要继续。
3. **逐目标启动调试**：仅对已授权目标调用 `ide-start-debug-project`（带各自 `mrsTarget`），并轮询返回的 taskId 到成功/失败状态。不要用一个目标的成功推断另一个目标成功。
4. **同步操作（暂停、继续、单步、断点、读变量/寄存器/内存/调用栈）**：
   - 对每个目标使用同一调试工具，并在参数中带各自的 `mrsTarget`（如 `ide-debug-pause`、`ide-debug-continue`、`ide-debug-set-breakpoint`、`ide-debug-read-variable` 等）。
   - 不同 `mrsTarget` 的调用可以并行发出；桥接器会并发处理不同实例，并按实例串行化同一实例的调用。对同一实例，不要并行发出相互依赖的调试命令。
   - 如需“同步”暂停/单步/继续，向所有目标发出操作后，收集并核对每个目标的返回/状态，确认全部完成再进入下一步。桥接器不提供硬件级同步屏障或周期精确的同时触发保证；“同步”是工具调用层面的协调。
   - 任务型调试操作同样用 `ide-get-task-status` 轮询；桥接器会按 taskId 记住所属实例并自动路由，无法确定时显式传 `mrsTarget`。
5. **结束**：结束时逐目标调用 `ide-stop-debug-project`（带对应 `mrsTarget`），确认调试会话已停止，不要留下未停止的调试会话。
6. **安全**：不要将 A 目标的 `mrsTarget` 与 B 目标的命令混用；任何下载/擦除/重启前再次核对映射、工程、芯片和链路。MRS 界面可能因下载/调试显示或激活窗口；不要用窗口自动化干预。

示例调用（DSH 原生形式）：

```json
// 发现
{"name": "mrs-discover", "arguments": {"roots": ["C:\\GitProject"]}}
// 对 mrs-52053 启动编译
{"name": "ide-build-project", "arguments": {"mrsTarget": "mrs-52053"}}
// 对两个目标分别暂停
{"name": "ide-debug-pause", "arguments": {"mrsTarget": "mrs-52053"}}
{"name": "ide-debug-pause", "arguments": {"mrsTarget": "mrs-52110"}}
```

## 异步任务（关键规则）

- 许多工具只返回一段提交文本，例如：
  `任务已提交 (ID: task_ide-get-project-chipType_...)。请使用 get-task-status 查询进度...`
- 提交成功 ≠ 完成。必须用 `ide-get-task-status` 轮询同一 taskId，直到状态为 `success` 或 `failed`。
- 多实例时，桥接器会从提交响应中记录 taskId → 实例的映射，轮询时可以只传 `taskId`；如任务来自其他会话、映射缺失或报歧义，再传对应 `mrsTarget`（或用 `mrs-discover` 核对后重试）。
- **MRS 内部任务**（包括默认的 `ide-build-project` / `ide-rebuild-project`）：轮询间隔**不少于 10 秒**。
- `mrs-silent-build` 已弃用，不应调用；如果旧会话/脚本误调用它，按返回的弃用警告提醒用户并改用 MRS 构建。
- 返回 `waiting_user` 时立即停止轮询，告诉用户需要在 MRS 界面确认/保存；不要反复轮询，也不要改用其他工具绕过。
- 失败时报告真实错误。不要将失败或未确认的状态说成成功。
- 超时或连接断开时，不要自动重放可能有副作用的工具调用；先查询任务状态或询问用户。

## 修改代码

- 通过 `ide-edit` 修改 MRS 工程源码（`filePath`、`oldString`、`newString`），并轮询编辑任务。多实例时传 `mrsTarget`（或确保 `filePath` 能唯一映射到目标实例）。
- 修改前先读取文件确认上下文；精确匹配，最小改动。
- 如果 `ide-edit` 失败，按工具提示停止并报告，不要改用普通文件工具编辑绕过。
- `.cproject`、`.project`、工程属性等优先使用 MRS 专用工具，不直接手改。
- 编辑后确认文件内容，记录改了哪些文件。

## 编译（默认走原 MRS 构建）

- 默认增量编译：`ide-build-project`；需要清空重编时用 `ide-rebuild-project`。多实例时都带 `mrsTarget`。
- 两者都返回 taskId，必须按 MRS 任务规则轮询到 `success` 或 `failed`。检查日志中的错误、警告和 FLASH/RAM 统计；失败时停止后续下载/调试并报告。
- **避免编译窗口跳到前台（重要）**：
  - MRS 的构建进度默认使用独立窗口（`mrsplugin.build.progressbarType = "Progress Window"`，MRS 内部对应 `MRSModalProgressbar` / `createProgressWindow`）。
  - 将 MRS 用户设置 `mrsplugin.build.progressbarType` 改为 `"Notification"` 后，构建进度显示为 MRS 内的通知，不再创建独立进度窗口，也不会抢前台。MRS 界面路径：设置 → Build → ProgressBar Type → Notification；也可以修改 MRS 用户 `settings.json`。
  - 桥接器不会自动修改用户的 MRS 设置。如果用户反馈编译时窗口跳到前台，先提示用户把该设置改为 `Notification`；不要改用已弃用的 `mrs-silent-build` 或切换构建方式。
  - 该设置只解决 MRS 独立进度窗口问题；`ide-build-all`、下载、调试等仍可能使用 MRS 界面/窗口，需按对应规则处理。
- **已弃用工具**：`mrs-silent-build` 只为兼容旧调用保留，工具描述和调用结果都会带 DEPRECATED 警告；不要加载或使用它。若用户要求彻底移除，请由维护者处理。
- 只编译当前任务要求的工程；不要无故编译无关工程；多实例时不要用一个 `mrsTarget` 的调用去编译另一个窗口。

## 下载和调试（高风险，需明确授权）

- 只有用户明确要求时才烧录、擦除、读保护、启动或停止调试；这些操作会改变硬件/调试状态。多板任务要明确覆盖哪些目标。
- 对每个目标分别调用 `ide-check-link-status`；没有 WCH-Link 时报告并停止该目标。必要时先用 `ide-check-mcu-type-match` 核对芯片型号。
- 启动调试前可调用 `ide-check-before-debug`；调试操作必须遵循 MRS 工具的前置条件。
- 下载/调试仍由 MRS 的下载流程/调试会话执行，会使用或显示 MRS 界面，不能保证无窗口。
- 不要在用户未要求时调用 `ide-open-view`、`ide-open-project`、`ide-open-solution`、`ide-open-propertyPositon` 这类改变 MRS 界面/状态的工具；更不得激活窗口。
- 需要用户在 MRS 界面操作时，明确告诉用户操作内容并等待确认，不要模拟点击。
- 多实例时不要假设“A 窗口的 WCH-Link 检查”适用于 B 窗口；每个 `mrsTarget` 独立检查。

## 其他

- 与 MRS 内置 Agent 同时操作同一窗口/工程可能发生冲突；尽量避免并发修改、编译或调试同一工程（桥接器会串行化同一实例调用，但不会阻止不同客户端交叉操作）。
- 多实例时不同目标的调用可以并行；同一目标的操作应保持顺序，尤其是编译/编辑/调试状态相关操作。
- 端口/实例 ID 在 MRS 重启或窗口重载后可能变化；以最新 `mrs-discover` 结果为准。
- 不要长期保留大量已加载工具；只加载当前任务需要的 MRS 工具。
