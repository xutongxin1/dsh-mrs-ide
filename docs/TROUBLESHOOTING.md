# 故障排查

先确认最基本的顺序：**MRS 已启动并打开工程 → 再启动/重载 DSH → 插件连接 MRS**。

## 1. 安装了插件，但看不到 `mrs_ide` 工具 / skill

可能原因与处理：

1. **DSH 尚未重载**：插件安装结果若为 `restart-required`，按提示重启；即使显示 `application: applied`，也可尝试在 Plugins 中禁用再启用，或重启 DSH。
2. **MRS 未运行或没有打开工程**：MRS 必须处于运行状态且当前窗口有工程/解决方案。先启动 MRS 并打开工程，再重载插件或重启 DSH。
3. **插件在 DSH 启动后才安装，且 MRS 当时未运行**：这种顺序下首次 `tools/list` 可能失败，后续不会自动重新发现。启动 MRS 后重载插件/重启 DSH。
4. **DSH 版本不满足 `engines.dsh`**：本包要求 `^0.3.0-rc.2`。查看 DSH 错误信息中的 `incompatible-version`；升级 DSH，或自行验证后调整版本范围。
5. **skill 未出现**：正常应由插件 `index.js` 自动注册。若宿主未加载 skill row，可按 [INSTALL.md](INSTALL.md) 的手工方式复制 `skills/mrs-ide/SKILL.md` 到 `%USERPROFILE%\.dsh\skills\mrs-ide\SKILL.md`，然后重载 DSH。若插件与手工 skill 同时存在，内容是相同的。

## 2. MCP 服务显示 disconnected / 连接失败

按顺序检查：

### 2.1 MRS 是否运行并可访问

```powershell
Get-Process -Name 'MounRiver Studio 3' -ErrorAction SilentlyContinue | Select-Object Id,MainWindowTitle
```

没有输出：请用户启动 MRS 并打开目标工程。

### 2.2 找到 MRS IDE MCP 端口并检查 `/health`

```powershell
$pids = Get-Process -Name 'MounRiver Studio 3' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id
$candidates = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
  Where-Object { $_.OwningProcess -in $pids -and $_.LocalAddress -eq '127.0.0.1' } |
  Select-Object -ExpandProperty LocalPort -Unique

foreach ($port in $candidates) {
  try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
    if ($health.transport -eq 'sse' -and ($health.tools -contains 'ide-get-root-type')) {
      "MRS IDE MCP port: $port (tools=$($health.tools.Count))"
    }
  } catch {}
}
```

正常应输出一个或多个端口，例如 `MRS IDE MCP port: 53492 (tools=87)`（这是 MRS 自身工具数；桥接器还会加入 `mrs-discover` 与已弃用的 `mrs-silent-build` 兼容工具）。**多个端口现在表示有多个 MRS 窗口，是正常情况**：v0.2.0 会自动发现并按 `mrsTarget` 路由，不需要为“多端点”报错而设置单端口。MRS 扩展宿主还可能监听模型鉴权端口；不要只看“有人在监听”，要通过 `/health` 判断。

如果找到了端口但插件连不上：

- 若 MRS 以管理员权限运行，而非提权运行的 DSH 看不到相应进程/端口，尝试让两者运行在同一权限级别，或直接设置端口覆盖（见下）。
- 自动发现异常时，可把 `MRS_IDE_MCP_PORTS` 设为上一步找到的**全部**目标端口（逗号分隔，如 `53492,52110`）：在启动 DSH 的环境中设置后完整重启 DSH，或编辑安装包中的 `cordis.patch.yml`（该变量由插件透传给桥接器）。只操作一个窗口时也可继续用旧的 `MRS_IDE_MCP_PORT`，但多实例时应使用 `MRS_IDE_MCP_PORTS` 或不设置任何端口变量。
- 重载插件后再试。

### 2.3 Python 路径或依赖

```powershell
Test-Path "C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe"
& "C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe" -c "import requests; print(requests.__version__)"
```

- 路径不存在：MRS 可能安装在其它位置。设置 `MRS_PYTHON` 为实际的 Python 路径（需要带 `requests`；否则安装 `bridge/requirements.txt`）。
- `ModuleNotFoundError: requests`：使用 MRS 自带 Python，或给所选 Python 执行 `pip install -r bridge/requirements.txt`。

### 2.4 桥接脚本路径

默认情况下插件会扫描 `%USERPROFILE%\.dsh\profiles\*\node_modules\dsh-mrs-ide\bridge\mrs_sse_bridge.py` 以及 `DSH_HOME` 下的 profiles。若 DSH 使用了非默认的 `DSH_HOME`/Profile 目录结构，自动定位可能失败：

- 设置 `MRS_BRIDGE` 为 `mrs_sse_bridge.py` 的完整路径后重启 DSH；
- 或编辑安装后包内的 `cordis.patch.yml`，把 `args` 中 `!!js` 表达式替换为固定路径。

### 2.5 MRS 内部服务变化

MRS 的 `mrs-ide-tools` 是未公开接口。如果 MRS 升级后端口发现或工具 schema 变化：

- 先确认 `/health` 是否还存在、是否仍返回 `transport: "sse"`；
- 查看 MRS 升级是否改变了工具名/参数；
- 如果协议变化，本桥接器需要同步更新；不要用 GUI 自动化/CLI 绕过本插件的安全约束。

## 3. 多 MRS 窗口与映射问题

### 3.1 仍看到 “multiple MRS IDE MCP endpoints are running”

这是 v0.1.x 的旧错误。v0.2.0+ 桥接器默认支持多实例，不再因多个端点而报错。如果仍看到：

1. 确认实际加载的是 v0.2.0+ 桥接器（重新安装/更新插件、重载 DSH；检查安装包 `bridge/mrs_sse_bridge.py` 的 `SERVER_VERSION`）。
2. 检查是否设置了旧的 `MRS_IDE_MCP_PORT`：它会有意把发现限制到单端口；多实例使用前请移除。
3. 若确实需要固定端口集合，设置 `MRS_IDE_MCP_PORTS=portA,portB` 后重载；不要用“只留一个窗口”作为长期方案。

### 3.2 `mrs-discover` 找不到实例 / 映射为空

1. 按第 2.2 节确认 `/health` 可访问；`mrs-discover` 依赖 `/health` 校验与 MRS 进程端口枚举。
2. 确认 MRS 窗口确实打开了工程（源码目录无工程时，`activeProjectPath` 可能为空，无法建立 `.wvproj` 映射）。
3. 查看 `mrs-discover` 返回的 `warnings` 与 `instances[].error`（例如活动工程探测超时/失败）。
4. 尝试设置 `MRS_IDE_MCP_PORTS` 为已知端口列表后重载，排除自动发现枚举问题。
5. 若 MRS 以管理员身份运行而 DSH 不是，尝试统一权限；非提权进程可能看不到监听端口。

### 3.3 某个 `.wvproj` 工程没有进入 `mappings`

- 看它是否在 `unmappedProjects`：在磁盘上找到但**未在任何 MRS 窗口打开**的工程不会出现在 `mappings`。请用户在 MRS 中为它打开独立窗口，然后重新 `mrs-discover`。
- 如果它既不在 `mappings` 也不在 `unmappedProjects`：把它的父目录加入 `mrs-discover` 的 `roots`（如 `{"roots": ["C:\\GitProject"]}`），再试；默认只扫描活动项目、MRS 最近工作区、`mcp-bind` 目录和 `%USERPROFILE%\mounriver-studio-projects`。
- 如果工程已在 MRS 打开但映射缺失：查看 `instances[].error`（`ide-get-root-type` / `ide-get-projectToOperate` 可能失败）；可先对实例本身调用 `ide-get-root-type` 验证；必要时用实例 `mrsTarget` 直接操作，并向维护者报告探测失败。

### 3.4 `mrsTarget` 报 unknown / ambiguous / not open

- **Unknown**：使用最新 `mrs-discover` 的 `instanceId`、端口、工程目录或 `.wvproj` 路径；MRS 重启/窗口重载后端口和 `instanceId` 可能变化。
- **Ambiguous**：多个实例/工程匹配同一选择器（例如复制工程导致 `.project` 同名，如两个 `CH592F`；或窗口标题相同；或解决方案里多工程）。改用 `instanceId`、SSE 端口或更精确的 `projectDir`/`.wvproj` 完整路径；确认目标不明确时询问用户。用重名工程名（如 `CH592F`）作为 `mrsTarget` 时桥接器会列出歧义实例及映射，不会随机选一个。
- **Not open**：找到 `.wvproj` 但不在任何 MRS 窗口；请用户打开相应工程窗口后重新发现。不要调用 `ide-open-project` 擅自改变 MRS 状态。
- 多实例且不带 `mrsTarget` 的调用会报 “Multiple MRS instances are running”；这是有意的保护。请显式传 `mrsTarget`，不要试图绕过。

### 3.5 解决方案窗口/活动工程不一致

一个窗口打开解决方案时，`mappings` 可能把多个工程映射到同一个实例；MRS 的许多工具实际操作该窗口的**活动工程**。多芯片/多板子调试建议每个工程一个 MRS 窗口；否则操作前先确认/切换该窗口的活动工程（`ide-get-projectToOperate` 带 `projectName` 会切换活动工程，需用户知情/授权），并逐目标核对工程路径。

### 3.6 窗口标题/PID 不对或缺失

`windowTitle`/`windowPid`/`pid` 只是根据 MRS 进程树尽力推断，可能缺失或与实际窗口不完全一致。实测多个 MRS 窗口可共享同一个主进程（相同 `windowPid`、相同 `MainWindowTitle`），各自扩展宿主/SSE 端口独立。路由和映射以 `instanceId`/SSE 端口/活动工程路径为准；不要用窗口标题/`windowPid` 作为多窗口的唯一区分依据。需要精确定位时使用 `instanceId` 或工程路径。

### 3.7 端口变化 / 重启 MRS 后

每次窗口重载/MRS 重启后，MCP 端口和 `instanceId` 可能变化。重新 `mrs-discover`，使用新结果；旧 `mrsTarget` 会报错并列出当前实例。任务映射也可能失效：先查任务状态或重新提交（仅对无副作用的查询自动重试；有副作用的操作先询问用户）。

## 4. 异步任务问题

### 4.1 `waiting_user`

这表示 MRS 正在等待用户在 IDE 界面确认（例如保存/覆盖确认）。**立即停止轮询**，告诉用户需要在 MRS 中完成确认；不要在 MRS 可能处于模态状态时继续调用。

### 4.2 任务提交后一直没有终态

- MRS 内部任务保持 ≥10 秒间隔。`mrs-silent-build` 已弃用，不应调用；如果旧会话误调用它，其本地任务会带 DEPRECATED 警告，请改用 MRS 构建。
- 设置合理超时；先查询 `ide-get-task-status`；不要自动重复提交有副作用的调用。
- 若 MRS 被关闭/重载，旧 taskId 可能不再有效；确认任务是否实际完成，再决定是否重新执行。

### 4.3 把“提交成功”当成“完成”

MRS 工具返回 `任务已提交 (ID: ...)` 只表示已入队。必须轮询到 `success` / `failed` 才能报告完成。若状态文本中没有明确的 `任务状态:`，不要猜测成功。

## 5. 找不到 WCH-Link / 下载或调试失败

`ide-check-link-status` 返回 `未找到WCH-Link!` 时：

- 检查 WCH-Link/WCH-LinkE 是否插好、USB 线是否支持数据、驱动是否安装；
- 检查 WCH-Link 工作模式（RISC-V/ARM）与目标芯片是否一致；
- 这类问题不能用软件替代；不要尝试未经授权的烧录/调试。

多板/多实例时还要额外检查：

- **逐目标检查**：对每个 `mrsTarget` 单独调用 `ide-check-link-status` / `ide-check-mcu-type-match`；A 目标有链路不代表 B 目标有链路。
- **探针归属**：工程 ↔ MRS 实例 ↔ SSE 的映射不能证明该窗口连的是哪块板子/哪个 WCH-Link。请用户确认每个 MRS 窗口/工程配置的探针与板子；USB 多探针时可临时只接目标板子的探针来排除串扰。
- **活动工程**：解决方案窗口的工具可能作用于活动工程；确认该窗口当前活动工程是目标工程（必要时请用户切换或在明确授权下使用 `ide-get-projectToOperate` 的 `projectName`）。
- **并发操作**：不同 `mrsTarget` 可以并行，但同一目标的调试命令保持顺序；如果某目标状态异常，先单独核对该目标的链路、调试会话与映射，不要用其他目标的结果推断。
- **窗口可能被显示/激活**：下载/调试本身可能让 MRS 界面出现/抢前台，这不是构建进度窗口问题，也不应通过窗口自动化干预；告知用户并等待其在 MRS 界面操作。

## 6. MRS 窗口不能被切到前台

本插件和桥接器不会激活焦点、切换窗口或发送键鼠输入。编译默认使用 MRS 自身构建流程；如果编译时窗口弹到前台，最常见原因是 MRS 默认的独立构建进度窗口。请按第 8 节将 MRS 的 `mrsplugin.build.progressbarType` 改为 `Notification`。不要用已弃用的 `mrs-silent-build` 或窗口自动化来绕开。

## 7. 同时使用 MRS 内置 Agent

同一 MRS 工程/窗口如果同时被 MRS 内置 Agent 和 DSH 操作，可能发生编辑、编译、调试状态冲突。建议一次只让一个 Agent 操作同一工程；或至少在写操作前确认另一方空闲。

## 8. 编译时窗口跳到前台 / 已弃用工具

### 8.1 编译时 MRS 窗口或进度窗口跳到前台（先改这个设置）

最常见的原因是 MRS 默认的独立构建进度窗口：

- `mrsplugin.build.progressbarType` 未设置时默认是 `"Progress Window"`；MRS 构建会通过 `MRSModalProgressbar` / `createProgressWindow` 创建独立进度窗口。
- 把它改为 `"Notification"`：
  - MRS 界面：**Settings → Build → ProgressBar Type → Notification**；
  - 或编辑 MRS 用户 `settings.json`（`%APPDATA%\MounRiver Studio 3\User\settings.json`）：

    ```json
    "mrsplugin.build.progressbarType": "Notification"
    ```

- 实测（2026-12-15，CH587W 工程）：设置 `Notification` 后，原 MRS 增量构建成功（2.274s，`make -j16 all`），构建期间 100ms 窗口监控未发现新窗口出现，前台窗口也保持不变。MRS 的 Build Output 面板仍可能在 MRS 内部更新，但本次没有抢前台。
- MRS 升级后设置名/内部实现可能变化，需重新确认。
- 不要用 `SetForegroundWindow`、窗口自动化或擅自改用静默 make 来“解决”；先确认该设置。

### 8.2 改成 Notification 后仍然有窗口弹出

1. 确认没有调用 `ide-build-all`（它仍走 MRS 构建界面）。
2. 检查是否有 MRS 内置 Agent、其它 AI 会话、用户手动操作或外部脚本在同时编译/操作 MRS。
3. 记录弹出窗口的标题、所属进程和出现时机；不同窗口来源不同（MRS 主窗口、进度窗口、控制台窗口等），不要直接猜测。
4. 不要改用已弃用的 `mrs-silent-build` 或窗口自动化来绕过；先确认窗口来源并修复对应设置/操作。

### 8.3 下载/调试仍可能显示 MRS 界面

下载/烧录和调试没有做静默化，仍由 MRS 的下载流程/调试会话执行，可能显示或激活 MRS 窗口；`Notification` 设置只覆盖构建进度窗口。相关操作必须先获得用户授权并检查 WCH-Link。

### 8.4 已弃用的 `mrs-silent-build`

- `mrs-silent-build` 已在 v0.1.3 中标记为 **DEPRECATED**，仅为向后兼容旧调用保留；**不要在新任务中加载或使用它**。
- 工具描述以 `DEPRECATED —` 开头；调用时提交文本、任务日志和桥接器日志都会给出弃用警告。
- 编译应使用 MRS 自身的 `ide-build-project` / `ide-rebuild-project`。如旧的静默 make 调用报错（makefile/Git 工具/工具链等），不建议继续修复该备用路径；如用户明确要求彻底移除该工具，请由维护者处理。

## 9. 其它

- 插件更新后配置被覆盖：重新配置环境变量，或重新应用自定义的 `cordis.patch.yml` 修改。
- 若你只手工复制了 skill 而没有安装插件：skill 本身不提供 MRS 工具；需要安装插件或把 `bridge/mrs_sse_bridge.py` 接到其它 MCP 宿主。
