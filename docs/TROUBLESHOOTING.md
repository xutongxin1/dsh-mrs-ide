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

正常应输出一个端口，例如 `MRS IDE MCP port: 53492 (tools=87)`（这是 MRS 自身工具数；桥接器还会额外暴露 `mrs-silent-build`）。MRS 扩展宿主还可能监听模型鉴权端口；不要只看“有人在监听”，要通过 `/health` 判断。

如果找到了端口但插件连不上：

- 若 MRS 以管理员权限运行，而非提权运行的 DSH 看不到相应进程/端口，尝试让两者运行在同一权限级别，或直接设置 `MRS_IDE_MCP_PORT`。
- 把 `MRS_IDE_MCP_PORT` 设为上一步找到的端口：在启动 DSH 的环境中设置该变量后完整重启 DSH，或编辑安装包中的 `cordis.patch.yml`（该端口由插件透传给桥接器）。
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

## 3. 多个 MRS 窗口

报错类似：

```text
multiple MRS IDE MCP endpoints are running ([...]); set MRS_IDE_MCP_PORT to choose the target window
```

1. 按第 2.2 节列出所有可用端口。
2. 通过 MRS 窗口/工程判断目标端口；不确定时询问用户。
3. 设置 `MRS_IDE_MCP_PORT`（启动 DSH 的环境变量，或安装包 `cordis.patch.yml` 中 `mrs-ide-bridge` 行的 `env`）。
4. 重载插件。

不要实现“自动取第一个/最新端口”的猜测逻辑；操作错窗口可能改错工程。

## 4. 异步任务问题

### 4.1 `waiting_user`

这表示 MRS 正在等待用户在 IDE 界面确认（例如保存/覆盖确认）。**立即停止轮询**，告诉用户需要在 MRS 中完成确认；不要在 MRS 可能处于模态状态时继续调用。

### 4.2 任务提交后一直没有终态

- MRS 内部任务保持 ≥10 秒间隔；只有显式使用可选 `mrs-silent-build` 时，其本地任务（提交文本写“本地静默构建任务”）才可 2-3 秒一次。
- 设置合理超时；先查询 `ide-get-task-status`；不要自动重复提交有副作用的调用。
- 若 MRS 被关闭/重载，旧 taskId 可能不再有效；确认任务是否实际完成，再决定是否重新执行。

### 4.3 把“提交成功”当成“完成”

MRS 工具返回 `任务已提交 (ID: ...)` 只表示已入队。必须轮询到 `success` / `failed` 才能报告完成。若状态文本中没有明确的 `任务状态:`，不要猜测成功。

## 5. 找不到 WCH-Link / 下载或调试失败

`ide-check-link-status` 返回 `未找到WCH-Link!` 时：

- 检查 WCH-Link/WCH-LinkE 是否插好、USB 线是否支持数据、驱动是否安装；
- 检查 WCH-Link 工作模式（RISC-V/ARM）与目标芯片是否一致；
- 这类问题不能用软件替代；不要尝试未经授权的烧录/调试。

## 6. MRS 窗口不能被切到前台

本插件和桥接器不会激活焦点、切换窗口或发送键鼠输入。编译默认使用 MRS 自身构建流程；如果编译时窗口弹到前台，最常见原因是 MRS 默认的独立构建进度窗口。请按第 8 节将 MRS 的 `mrsplugin.build.progressbarType` 改为 `Notification`。不要用静默 make 或窗口自动化来绕开；这些属于用户明确要求时才启用的备用方案。

## 7. 同时使用 MRS 内置 Agent

同一 MRS 工程/窗口如果同时被 MRS 内置 Agent 和 DSH 操作，可能发生编辑、编译、调试状态冲突。建议一次只让一个 Agent 操作同一工程；或至少在写操作前确认另一方空闲。

## 8. 编译时窗口跳到前台 / 可选静默构建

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
4. 若需要严格无窗口，可在用户明确同意后使用可选 `mrs-silent-build`（见 8.4）；不要未经同意切换构建方式。

### 8.3 下载/调试仍可能显示 MRS 界面

下载/烧录和调试没有做静默化，仍由 MRS 的下载流程/调试会话执行，可能显示或激活 MRS 窗口；`Notification` 设置只覆盖构建进度窗口。相关操作必须先获得用户授权并检查 WCH-Link。

### 8.4 可选 `mrs-silent-build` 的常见错误

- **报错 `obj/makefile not found`**：该备用工具不会凭空生成 makefile。请先用 MRS 正常构建一次生成/刷新 makefile；不要手工伪造或改写 makefile。
- **缺少 `cmp`/`tr`/`sort`/`mv` 或 "Git usr/bin not found"**：MRS makefile 需要 Git for Windows 的 `usr\bin`。安装 Git for Windows，或确保 `git.exe` 对应路径可被桥接器探测到。
- **找不到 MRS 或工具链**：桥接器优先从正在运行的 `MounRiver Studio 3.exe` 路径推导，其次回退 `C:\MounRiver\MounRiver_Studio3`；非默认路径可设置 `MRS_ROOT`（参考 [INSTALL.md](INSTALL.md) 第 4 节）后重载插件。工具链按 makefile 中的 `*-gcc` 前缀在 MRS `Toolchain` 目录定位。
- **警告 `.cproject is newer than obj/makefile`**：构建配置在生成 makefile 后变化；桥接器仍会用旧 makefile。请让 MRS 重新生成构建文件后再使用备用工具。
- **"A silent build is already running"**：备用工具一次只允许一个构建；等当前任务终态后再试。
- **日志被截断**：本地任务日志只保留最后约 12000 字符；更早的错误请查看构建输出或缩小范围重试。

## 9. 其它

- 插件更新后配置被覆盖：重新配置环境变量，或重新应用自定义的 `cordis.patch.yml` 修改。
- 若你只手工复制了 skill 而没有安装插件：skill 本身不提供 MRS 工具；需要安装插件或把 `bridge/mrs_sse_bridge.py` 接到其它 MCP 宿主。
