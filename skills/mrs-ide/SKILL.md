---
name: mrs-ide
description: "Control the open MounRiver Studio 3 (MRS) project through DSH's mrs_ide MCP tools. Use for WCH CH32/CH592/CH58x firmware inspection, editing, silent background builds, flashing, or debugging in MRS, including on-demand tool loading, asynchronous task polling, and keeping MRS in the background."
---

# MRS IDE 控制

通过 DSH 的 `mrs_ide` MCP 工具操作当前打开的 **MounRiver Studio 3 (MRS)** 工程。
桥接器只访问本机回环 MCP 接口，不会激活或聚焦 MRS 窗口。不要调用 MRS CLI、窗口自动化或任何把 MRS 切到前台的操作。
编译默认使用本地 `obj/makefile` 在隐藏进程中静默完成，不经过 MRS 构建界面。

## 先决条件与工具加载

- MRS 正在运行，并已打开要操作的工程。
- 工具是**按需加载**的：使用前先调用 `mcp__mrs_ide__load_tools`，参数是原始工具名数组，例如：

```json
{"tools": ["ide-get-root-type", "ide-get-projectToOperate", "mrs-silent-build", "ide-get-task-status"]}
```

- 加载后按 `mcp__mrs_ide__<原始工具名>` 调用。下面提到工具时使用原始名。
- `mrs-silent-build` 是桥接器新增的本地静默构建工具；其余 `ide-*` 来自 MRS。
- 如果桥接器报告找不到 MRS、端口不唯一或连接失败，先停下来告诉用户检查 MRS 是否运行、端口是否变化；不要自行切换工程或改用窗口自动化。

## 工程确认（每个工程任务开始前）

1. 调用 `ide-get-root-type`。
   - **单工程**：直接使用该工程。
   - **解决方案**：根据用户需求选择工程，再用 `ide-get-projectToOperate`（可带 `projectName`）确认具体路径和活动工程。
   - **仅源码目录（无工程）**：工程级工具不可用，告知用户。
2. 调用 `ide-get-projectToOperate` 获取工程路径。不要把 DSH 工作区路径当成 MRS 工程路径。
3. 只操作当前目标工程。若用户未明确工程且有多个候选，先问用户。
4. 用户让只读查询时，不要顺便编译、改代码或动硬件。

## 异步任务（关键规则）

- 许多工具只返回一段提交文本，例如：
  `任务已提交 (ID: task_ide-get-project-chipType_...)。请使用 get-task-status 查询进度...`
- 提交成功 ≠ 完成。必须用 `ide-get-task-status` 轮询同一 taskId，直到状态为 `success` 或 `failed`。
- 轮询间隔按任务类型区分：
  - **本地静默构建任务**（`mrs-silent-build`，或提交文本明确写着“本地静默构建任务”的 `ide-build-project` / `ide-rebuild-project`）：每 2-3 秒轮询一次即可。
  - **MRS 内部任务**（其他 MRS 工具，或提交文本仍是 MRS 默认的“间隔不少于 10 秒”提示）：间隔**不少于 10 秒**。
- 返回 `waiting_user` 时立即停止轮询，告诉用户需要在 MRS 界面确认/保存；不要反复轮询，也不要改用其他工具绕过。
- 失败时报告真实错误。不要将失败或未确认的状态说成成功。
- 超时或连接断开时，不要自动重放可能有副作用的工具调用；先查询任务状态或询问用户。

## 修改代码

- 通过 `ide-edit` 修改 MRS 工程源码（`filePath`、`oldString`、`newString`），并轮询编辑任务。
- 修改前先读取文件确认上下文；精确匹配，最小改动。
- 如果 `ide-edit` 失败，按工具提示停止并报告，不要改用普通文件工具编辑绕过。
- `.cproject`、`.project`、工程属性等优先使用 MRS 专用工具，不直接手改。
- 编辑后确认文件内容，记录改了哪些文件。

## 编译（默认后台静默）

- 默认使用桥接器提供的 `mrs-silent-build` 工具；先加载它和 `ide-get-task-status`。
  - 参数：`projectPath`（可选，缺省为当前活动工程）、`clean`（默认 `false`；`true` 表示先 `make clean` 再完整编译）。
  - 它读取工程现有的 `obj/makefile`，调用 MRS 自带的 make 和编译器，在**隐藏的本地进程**中编译；不调用 MRS 构建命令，不弹出或激活 MRS 窗口。
- 兼容：当工程存在 `obj/makefile` 时，桥接器会把 `ide-build-project` / `ide-rebuild-project` 自动转成同样的后台静默构建。旧流程无需改工具名。
- `ide-build-all` 不做静默映射；用户要求“编译全部工程”时，先说明它仍走 MRS 构建界面，确认后再调用。
- 提交后按返回的 taskId 轮询 `ide-get-task-status` 到终态。检查日志中的错误、警告和 FLASH/RAM 统计；失败时停止后续下载/调试并报告。
- 前置条件与边界：
  - `obj/makefile` 必须存在（该工程此前在 MRS 中成功构建过至少一次）。缺失时 `mrs-silent-build` 返回明确错误；`ide-build-project` / `ide-rebuild-project` 会退回 MRS 构建，可能显示 MRS 窗口。
  - 首次构建、删除过 `obj`、或修改过 `.cproject`/工程构建属性后，需要由 MRS 重新生成 makefile。桥接器发现 `.cproject` 比 `obj/makefile` 新时会给出警告；此时现有 makefile 仍会被使用，但应提醒用户配置可能已变化。
  - 静默构建需要 MRS 自带的 make/工具链以及 Git for Windows 的 `usr\bin`（生成 makefile 使用 cmp/tr/sort/mv）。桥接器会自动探测，日志会说明缺失项。
  - 不要用 MRS CLI、窗口自动化或打开/聚焦 MRS 窗口来绕过上述限制。若确实需要走 MRS 界面构建（例如首次生成 makefile），先告诉用户可能出现的窗口，并在用户许可后操作；也可以请用户在 MRS 中手动构建一次。
- 只编译当前任务要求的工程；不要无故编译无关工程。

## 下载和调试（高风险，需明确授权）

- 只有用户明确要求时才烧录、擦除、读保护、启动或停止调试；这些操作会改变硬件/调试状态。
- 烧录/调试前先调用 `ide-check-link-status`；没有 WCH-Link 时报告并停止。必要时先用 `ide-check-mcu-type-match` 核对芯片型号。
- 启动调试前可调用 `ide-check-before-debug`；调试操作必须遵循 MRS 工具的前置条件。
- 不要在用户未要求时调用 `ide-open-view`、`ide-open-project`、`ide-open-solution`、`ide-open-propertyPositon` 这类改变 MRS 界面/状态的工具；更不得激活窗口。
- 需要用户在 MRS 界面操作时，明确告诉用户操作内容并等待确认，不要模拟点击。

## 其他

- 与 MRS 内置 Agent 同时操作同一窗口/工程可能发生冲突；尽量避免并发修改、编译或调试同一工程。
- 不要长期保留大量已加载工具；只加载当前任务需要的 MRS 工具。
