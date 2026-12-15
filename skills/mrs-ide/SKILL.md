---
name: mrs-ide
description: "Control the open MounRiver Studio 3 (MRS) project through DSH's mrs_ide MCP tools. Use for WCH CH32/CH592/CH58x firmware inspection, editing, building, flashing, or debugging in MRS, including on-demand tool loading, asynchronous task polling, and minimizing MRS window disruption."
---

# MRS IDE 控制

通过 DSH 的 `mrs_ide` MCP 工具操作当前打开的 **MounRiver Studio 3 (MRS)** 工程。
桥接器只访问本机回环 MCP 接口，不会激活或聚焦 MRS 窗口。不要调用 MRS CLI、窗口自动化或任何把 MRS 切到前台的操作。
编译默认使用 MRS 自身的构建流程（`ide-build-project` / `ide-rebuild-project`）；为避免 MRS 默认的独立构建进度窗口跳到前台，MRS 设置应将 `mrsplugin.build.progressbarType` 设为 `Notification`（详见“编译”）。

## 先决条件与工具加载

- MRS 正在运行，并已打开要操作的工程。
- 工具是**按需加载**的：使用前先调用 `mcp__mrs_ide__load_tools`，参数是原始工具名数组，例如：

```json
{"tools": ["ide-get-root-type", "ide-get-projectToOperate", "ide-build-project", "ide-get-task-status"]}
```

- 加载后按 `mcp__mrs_ide__<原始工具名>` 调用。下面提到工具时使用原始名。
- `mrs-silent-build` 是桥接器提供的**可选**本地 make 备用工具，默认不用于编译；仅在用户明确要求绕过 MRS 构建或排查 makefile 构建问题时才考虑使用。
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
- **MRS 内部任务**（包括默认的 `ide-build-project` / `ide-rebuild-project`）：轮询间隔**不少于 10 秒**。
- 只有在用户明确要求使用 `mrs-silent-build` 时，其本地任务可按提交文本提示每 2-3 秒轮询。
- 返回 `waiting_user` 时立即停止轮询，告诉用户需要在 MRS 界面确认/保存；不要反复轮询，也不要改用其他工具绕过。
- 失败时报告真实错误。不要将失败或未确认的状态说成成功。
- 超时或连接断开时，不要自动重放可能有副作用的工具调用；先查询任务状态或询问用户。

## 修改代码

- 通过 `ide-edit` 修改 MRS 工程源码（`filePath`、`oldString`、`newString`），并轮询编辑任务。
- 修改前先读取文件确认上下文；精确匹配，最小改动。
- 如果 `ide-edit` 失败，按工具提示停止并报告，不要改用普通文件工具编辑绕过。
- `.cproject`、`.project`、工程属性等优先使用 MRS 专用工具，不直接手改。
- 编辑后确认文件内容，记录改了哪些文件。

## 编译（默认走原 MRS 构建）

- 默认增量编译：`ide-build-project`；需要清空重编时用 `ide-rebuild-project`。
- 两者都返回 taskId，必须按 MRS 任务规则轮询到 `success` 或 `failed`。检查日志中的错误、警告和 FLASH/RAM 统计；失败时停止后续下载/调试并报告。
- **避免编译窗口跳到前台（重要）**：
  - MRS 的构建进度默认使用独立窗口（`mrsplugin.build.progressbarType = "Progress Window"`，MRS 内部对应 `MRSModalProgressbar` / `createProgressWindow`）。
  - 将 MRS 用户设置 `mrsplugin.build.progressbarType` 改为 `"Notification"` 后，构建进度显示为 MRS 内的通知，不再创建独立进度窗口，也不会抢前台。MRS 界面路径：设置 → Build → ProgressBar Type → Notification；也可以修改 MRS 用户 `settings.json`。
  - 桥接器不会自动修改用户的 MRS 设置。如果用户反馈编译时窗口跳到前台，先提示用户把该设置改为 `Notification`；不要未经用户同意改用 `mrs-silent-build` 或切换构建方式。
  - 该设置只解决 MRS 独立进度窗口问题；`ide-build-all`、下载、调试等仍可能使用 MRS 界面/窗口，需按对应规则处理。
- 可选本地静默构建（仅在用户明确要求时使用 `mrs-silent-build`）：
  - 它读取工程现有的 `obj/makefile`，调用 MRS 自带 make 和编译器，在隐藏的本地进程中编译，不经过 MRS 构建界面；参数为可选 `projectPath`、`clean`。这不是默认编译方式，可能绕过 MRS 的构建编排；除非用户要求，否则不要使用。
  - 需要预先由 MRS 生成 `obj/makefile`，以及 MRS 的 make/工具链和 Git for Windows 的 `usr\bin`（cmp/tr/sort/mv）。缺失时它会报错，不会回退到 MRS。
- 只编译当前任务要求的工程；不要无故编译无关工程。

## 下载和调试（高风险，需明确授权）

- 只有用户明确要求时才烧录、擦除、读保护、启动或停止调试；这些操作会改变硬件/调试状态。
- 烧录/调试前先调用 `ide-check-link-status`；没有 WCH-Link 时报告并停止。必要时先用 `ide-check-mcu-type-match` 核对芯片型号。
- 启动调试前可调用 `ide-check-before-debug`；调试操作必须遵循 MRS 工具的前置条件。
- 下载/调试仍由 MRS 的下载流程/调试会话执行，会使用或显示 MRS 界面，不属于上面的静默构建路径；不能保证无窗口。
- 不要在用户未要求时调用 `ide-open-view`、`ide-open-project`、`ide-open-solution`、`ide-open-propertyPositon` 这类改变 MRS 界面/状态的工具；更不得激活窗口。
- 需要用户在 MRS 界面操作时，明确告诉用户操作内容并等待确认，不要模拟点击。

## 其他

- 与 MRS 内置 Agent 同时操作同一窗口/工程可能发生冲突；尽量避免并发修改、编译或调试同一工程。
- 不要长期保留大量已加载工具；只加载当前任务需要的 MRS 工具。
