# 使用说明

本文说明安装完成后如何通过 DSH 操作一个或多个打开的 MRS 工程。多 MRS 映射与多板同步调试细节见 [MULTI_MRS.md](MULTI_MRS.md)；完整的行为约束见 [skills/mrs-ide/SKILL.md](../skills/mrs-ide/SKILL.md)。

## 1. 连接模型

安装并启用插件后：

- DSH 中出现 MCP 服务 `mrs_ide`，它包装了当前运行的**一个或多个** MRS 3 窗口的 `mrs-ide-tools`；另提供桥接器内置的发现工具 `mrs-discover`，以及一个已弃用（DEPRECATED）的本地 make 兼容工具 `mrs-silent-build`（仅为向后兼容，不要使用）。
- 原始工具名如 `ide-get-root-type` 在 DSH 中变成 `mcp__mrs_ide__ide-get-root-type`。
- 因为工具数量较多（实测 MRS 87 个 + `mrs-discover` + 桥接器保留的已弃用兼容工具 1 个，共 89 个），插件使用按需加载（`toolLoading: on-demand`）。调用任何工具前，先通过 `mcp__mrs_ide__load_tools` 加载本次需要的工具，不要加载 `mrs-silent-build`：

  ```json
  {"tools": ["mrs-discover", "ide-get-root-type", "ide-get-projectToOperate", "ide-build-project", "ide-get-task-status"]}
  ```

- 每个 MRS 工具都支持可选参数 `mrsTarget`，用于选择 MRS 实例；单实例时可省略，多实例时请对每次调用显式传入（推荐 `instanceId`，如 `mrs-52053`，或工程目录/`.wvproj` 路径）。
- 插件随包注册 `mrs-ide` skill，Agent 应在处理 MRS 任务前加载它。

桥接器不会把 MRS 窗口切到前台，也不会调用 MRS CLI。所有 MRS 操作都通过本机回环 MCP 接口完成；编译默认使用 **MRS 自身构建流程**。为避免 MRS 默认的独立构建进度窗口跳到前台，请把 MRS 的 `mrsplugin.build.progressbarType` 设为 `Notification`（见 5.2 和 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)）。

## 2. 工程确认（每个任务开始前）

**多实例任务（重要）**：先用 `mrs-discover` 获取工程 ↔ MRS 实例 ↔ SSE 映射，再对每个目标带 `mrsTarget` 操作；具体输出与规则见 [MULTI_MRS.md](MULTI_MRS.md)。单实例任务可按下面的旧流程，也可先 `mrs-discover` 核对。

1. 调用 `ide-get-root-type`（多实例时带 `mrsTarget`）：
   - 单工程：直接得到当前工程。
   - 解决方案：按用户目标选择工程；必要时用 `ide-get-projectToOperate({ "projectName": "..." })` 聚焦到指定工程。
   - 仅源码目录（无工程）：工程级工具不可用，告知用户。
2. 调用 `ide-get-projectToOperate`（多实例时带 `mrsTarget`）获取工程目录。
3. 只操作这个工程。DSH 工作目录与 MRS 工程目录通常不同，不能混用。
4. 多实例时不要依赖“当前活动窗口”；用 `mrs-discover` 的 `mappings` 确认目标实例。若目标工程只在 `unmappedProjects` 中，请用户在 MRS 中打开它并新建独立窗口，再重新发现。

如果用户想操作的工程不是 MRS 当前打开的工程，请让用户在 MRS 中打开该工程，而不是自行切换工程（`ide-open-project` 等会改变 IDE 状态，且可能影响用户正在做的工作）。

## 3. 异步任务：最重要的一点

MRS 中许多工程操作是异步的。典型返回：

```text
任务已提交 (ID: task_ide-get-project-chipType_1797256237199_5ae08206)。请使用 get-task-status 查询进度：查询间隔不少于 10 秒；若返回 waiting_user，请立即停止轮询并告知用户在 IDE 中完成确认。
```

必须按以下方式处理：

1. 从返回文本中取出 `ID:` 后面的 taskId。taskId 通常不在结构化字段里。
2. 调用 `ide-get-task-status` 轮询。MRS 内部任务（包括默认的 `ide-build-project` / `ide-rebuild-project`）间隔**不少于 10 秒**。多实例时桥接器会按 taskId 自动路由到提交实例；无法确定或任务来自旧会话时，加上对应 `mrsTarget`。

   ```json
   {"taskId": "task_ide-get-project-chipType_1797256237199_5ae08206"}
   ```

3. 读取返回中的 `任务状态:`：
   - `success`：操作完成，读取日志/结果并向用户报告。
   - `failed`（或类似失败状态）：报告真实错误，停止后续依赖步骤。
   - `waiting_user`：立即停止轮询，告诉用户需在 MRS 界面完成确认（例如保存/覆盖确认），等待用户反馈。
   - 其它中间状态：继续按至少 10 秒间隔轮询，设置合理超时。
4. 提交成功不等于完成。**未轮询到终态前不要向用户宣称操作完成。**
5. 对可能有副作用的操作（编辑、编译、下载、调试等），超时或连接中断时不要自动重发；先查任务状态或询问用户。
6. `mrs-silent-build` 已弃用，不要调用；如果旧会话误调用，按返回的 DEPRECATED 警告提醒用户并改用 MRS 构建。

## 4. 常用工具

下表为常见工具；实际 schema、描述和完整工具列表以 DSH 加载后的 `mcp__mrs_ide__load_tools` 及工具定义为准（MRS 87 个工具 + `mrs-discover` + 已弃用的 `mrs-silent-build` 兼容工具）。描述中含“耗时操作，返回 taskId，需轮询状态”的均为异步工具。所有 MRS 工具均额外接受可选 `mrsTarget`。

| 原始工具名 | 用途 | 备注 |
|---|---|---|
| `mrs-discover` | 发现 MRS 实例/SSE、活动工程与 `.wvproj`，返回工程 ↔ 实例 ↔ SSE 映射 | 桥接器内置；可选 `roots`、`maxDepth`；只读 |
| `ide-get-root-type` | 获取资源管理树根类型（单工程/解决方案/仅源码目录） | 同步返回 |
| `ide-get-projectToOperate` | 获取当前工程/指定工程路径 | 同步返回；可带 `projectName` |
| `ide-get-active-document` | 获取当前活动编辑器文档路径 | 同步返回 |
| `ide-get-projectStructure` | 工程逻辑结构（目录与文件） | 异步；用于确定用户代码/库文件 |
| `ide-get-project-basic-property` | 工程基本信息（名称、类型、链接目录等） | 异步 |
| `ide-get-project-chipType` | 工程芯片型号 | 异步 |
| `ide-get-project-build-property` | 编译属性（优化、宏、包含路径、链接脚本等） | 异步 |
| `ide-get-project-download-property` | 下载配置 | 异步 |
| `ide-get-project-startup-file` | 启动汇编文件 | 异步 |
| `ide-get-project-linker-scripts` | 链接脚本路径 | 异步 |
| `ide-parse-project-memory` | 分析 ELF 的 text/data/bss 等内存占用 | 异步 |
| `ide-get-installed-toolchain` | 本地已安装的 WCH 工具链 | 同步返回 |
| `ide-get-template-structure` | 本地 SDK 模板结构（创建工程时用） | 异步；返回体较大 |
| `ide-edit` | 在 MRS 中按字符串替换编辑文件 | 异步；优先用于 MRS 工程代码修改 |
| `ide-build-project` | 当前活动工程增量编译（MRS 原构建流程） | 异步；默认编译方式 |
| `ide-rebuild-project` | 重新编译工程（MRS 原构建流程） | 异步；清空重编 |
| `ide-build-all` | 编译解决方案全部工程 | 异步；仅在用户要求编译全部时使用 |
| `mrs-silent-build` | **已弃用（DEPRECATED）** 的本地 make 兼容工具 | 不要加载或使用；仅为旧调用保留；工具描述与返回结果均带弃用警告 |
| `ide-download-project` | 下载/烧录工程固件 | 异步；高风险，需明确授权和 WCH-Link；未静默化 |
| `ide-check-link-status` | 查询 WCH-Link 连接状态 | 同步；返回失败信息时按失败处理 |
| `ide-check-mcu-type-match` | 检查 WCH-Link 连接的芯片与工程是否匹配 | 烧录/调试前使用 |
| `ide-start-debug-project` / `ide-stop-debug-project` | 启动/停止硬件仿真调试 | 异步；高风险，需明确授权；未静默化 |
| `ide-debug-*` | 单步、暂停、继续、读寄存器/变量/内存/调用栈、断点等 | 需处于调试状态，且遵守工具前置条件 |
| `ide-get-task-status` | 查询异步任务状态 | MRS 任务不少于 10 秒；已弃用的 `mrs-silent-build` 不应被调用 |

说明：

- 仅查询时不要顺手编译、改代码或动硬件。
- 多实例时对每次 MRS 调用传 `mrsTarget`；不要用无目标的调用跨窗口操作。
- 写操作前先读取文件确认上下文；修改后确认磁盘内容。
- `.cproject`、`.project` 等工程文件优先使用 MRS 专用工具，不要直接手改。
- 编译默认走 MRS 自身构建；桥接器不会在用户不知情时把 `ide-build-project` / `ide-rebuild-project` 换成静默 make。
- 为避免 MRS 默认的独立构建进度窗口（`Progress Window`）跳到前台，请设置 `mrsplugin.build.progressbarType = "Notification"`。
- `mrs-silent-build` 已弃用，仅为向后兼容保留；不要加载或调用它。如果旧会话仍调用，应告知用户该工具已弃用并改用 MRS 构建。
- `ide-open-view`、`ide-open-project`、`ide-open-solution`、`ide-open-propertyPositon` 等会改变 MRS 界面/状态；除用户明确要求外不要调用，更不得借助窗口自动化。
- 配套 skill 要求 `ide-edit` 失败时不要改用普通文件编辑工具绕过（除非用户明确要绕过 MRS 编辑）。

## 5. 典型工作流

### 5.1 只读检查

示例请求：“看看当前 MRS 工程是什么芯片、主要文件结构，别改东西。”

1. 加载工具：`mrs-discover`、`ide-get-root-type`、`ide-get-projectToOperate`、`ide-get-project-chipType`、`ide-get-projectStructure`、`ide-get-task-status`。
2. 先 `mrs-discover`（多实例/多板时必需；单实例也可用），再按目标带 `mrsTarget` 调用 `ide-get-root-type`、`ide-get-projectToOperate` 确认工程。
3. 对 `ide-get-project-chipType`、`ide-get-projectStructure` 等异步工具，轮询对应 taskId。
4. 汇总结果，不执行写操作。

### 5.2 修改代码并编译

示例请求：“把当前工程 `User/Main.c` 里的 xxx 改成 yyy，编译并报告结果。”

1. 确认工程路径（多实例时先 `mrs-discover`，后续调用带 `mrsTarget`）。
2. 先读取目标文件，确认 `oldString` 唯一且精确匹配。
3. 加载 `ide-edit`，调用：

   ```json
   {
     "filePath": "C:/path/to/project/User/Main.c",
     "oldString": "旧的精确文本",
     "newString": "新的精确文本"
   }
   ```

   轮询编辑任务至终态；检查返回日志和文件内容。MRS 会保留源文件编码与换行风格（实测 `ide-edit` 保留了 GB18030 + CRLF）。
4. 确认 MRS 的 `mrsplugin.build.progressbarType` 为 `Notification`（设置路径：Settings → Build → ProgressBar Type → Notification；或编辑 MRS 用户 `settings.json`）。如果用户还没设置且不希望窗口跳到前台，先提示其设置。
5. 加载 `ide-build-project` 与 `ide-get-task-status`，调用增量编译（多实例时带 `mrsTarget`）；需要清空重编则加载 `ide-rebuild-project`。轮询到终态后检查日志中的错误、警告和 `FLASH` / `RAM` 统计。

   ```json
   {}
   ```

6. 构建失败则停止后续下载/调试，报告错误；不要自动重试可能产生副作用的任务。

> 关于“原 MRS 构建 + Notification”的实测：在 CH587W 工程上，原 MRS 增量构建耗时约 2.27 秒，期间监控未发现新窗口出现，前台窗口保持不变。详见 [VERIFICATION.md](VERIFICATION.md)。

### 5.3 下载与调试（需明确授权）

示例请求：“把当前工程烧录到板子上并启动调试。”

1. 仅在用户明确要求时进行，并确认授权覆盖哪些目标（多板时逐个目标）。
2. 多实例时先 `mrs-discover` 建立映射，后续调用都带各自 `mrsTarget`。
3. 对每个目标分别用 `ide-check-link-status` 确认 WCH-Link；失败则报告并停止该目标。多板时请用户确认每个 MRS 窗口的探针/板子对应关系。
4. 需要时调用 `ide-check-mcu-type-match`、`ide-check-before-debug`（仍按目标分别做）。
5. 使用 `ide-download-project` / `ide-start-debug-project` 等并轮询任务状态。
6. 下载/调试未被静默化：它们仍走 MRS 的下载/调试流程，可能显示或激活 MRS 窗口；`Notification` 设置只覆盖构建进度窗口，不能保证下载/调试无窗口。
7. 遇到 `waiting_user` 或 IDE 弹窗时，告诉用户在 MRS 界面确认；不要自动点击或切前台。
8. 不要在未获授权时调用擦除、读保护、断电清空（`ide-code-flash-by-*`、`ide-check-enable-read-protect` 等）。

### 5.4 多 MRS / 多芯片 / 多板子同步调试

完整流程见 [MULTI_MRS.md](MULTI_MRS.md)；要点：

1. 每个目标工程建议单独一个 MRS 窗口；多窗口打开后调用 `mrs-discover`（可传 `roots` 扫描 `.wvproj`）。
2. 从 `mappings` 为每个芯片/板子选定 `mrsTarget`（推荐 `instanceId` 或工程目录/`.wvproj`）。若两个目标映射到同一个实例，先询问用户或调整为每工程一窗口。
3. 逐目标调用 `ide-check-link-status`、必要时 `ide-check-mcu-type-match`、`ide-check-before-debug`；由用户确认探针/板子归属。
4. 逐目标调用 `ide-start-debug-project` 并轮询任务到终态。
5. 同步操作：对每个目标用同一调试工具 + 各自 `mrsTarget`（如 `ide-debug-pause`、`ide-debug-continue`、`ide-debug-step-over`、`ide-debug-read-variable` 等）。不同目标的调用可并行发出；桥接器并发处理并按实例串行化。每次操作后核对所有目标的返回/状态。
6. 结束时逐目标 `ide-stop-debug-project`，确认调试会话已停止。
7. 桥接器不提供硬件级同步屏障/周期精确触发；“同步”是工具调用层的协调。映射不代表 WCH-Link/板子归属。

### 5.5 多个 MRS 窗口（v0.2.0+）

v0.2.0 起，桥接器自动发现所有 MRS IDE MCP 端点，不再因多个端点而报错。使用 `mrs-discover` 获取映射，并在每次 MRS 工具调用中传 `mrsTarget`。不要再用 `MRS_IDE_MCP_PORT` 来绕过“multiple endpoints”错误；如果旧配置里设置了该变量，多实例使用前请移除。只有自动发现异常或需要固定端口集合时，才设置 `MRS_IDE_MCP_PORTS=portA,portB`。

## 6. 错误与边界

- **工具调用返回 `isError` 或失败文本**：如实报告；不要将其描述为成功。
- **多实例映射/`mrsTarget` 问题**：目标未知、歧义、匹配多个实例、工程未打开或映射冲突时，重新 `mrs-discover` 并询问用户；不要猜测端口或切换窗口。详见 [MULTI_MRS.md](MULTI_MRS.md) 与 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。
- **`ide-edit` 失败**：停止并按返回原因报告；不要用文件工具绕过（除非用户明确要求）。
- **编译时 MRS 窗口跳到前台**：先检查 `mrsplugin.build.progressbarType` 是否为 `Notification`；详见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md) 第 8 节。不要改用已弃用的 `mrs-silent-build`。
- **看到/误调用 `mrs-silent-build`**：该工具已弃用，仅为向后兼容保留；不要使用，改用 `ide-build-project` / `ide-rebuild-project`。
- **`waiting_user`**：停止轮询，等待用户在 MRS 界面操作。
- **找不到 WCH-Link**：属于硬件/驱动/连接问题；不要尝试软件替代方案进行烧录或调试。
- **任务状态不明确/超时**：先查状态或询问用户，不重复提交有副作用的操作。
- **MRS 升级后工具变化**：桥接器按 MCP 动态发现工具；如果工具名/参数变化，以实际加载出的 schema 为准，并向用户报告不兼容。
