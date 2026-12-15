# dsh-mrs-ide

把当前打开的 **MounRiver Studio 3 (MRS)** 工程接入 **DeepSeek Harness (DSH)** 的插件与配套 skill。

> **For AI agents:** read [AGENTS.md](AGENTS.md) before installing or operating this plugin. It contains the exact installation, verification, safety, and tool-use workflow.
>
> A DSH plugin + skill that exposes the open MounRiver Studio 3 IDE tools through a local stdio MCP bridge, keeping MRS builds on MRS's own build flow while avoiding its foreground build-progress window.

## 它提供什么

- 一个 DSH 插件包：安装后自动注册 MCP 服务 `mrs_ide`，把当前打开的 MRS 工程的 IDE 工具暴露给 DSH。
- 一个随插件自动注册的 skill：`mrs-ide`，说明如何确认目标工程、按需加载工具、轮询异步任务、修改代码、编译以及安全地处理下载/调试。
- 一个可独立使用的 Python 桥接脚本：把 MRS 的 legacy HTTP+SSE MCP 服务转换为标准 MCP stdio 服务；另保留一个**已弃用（DEPRECATED）**的本地 make 兼容工具 `mrs-silent-build`（仅为向后兼容，不建议使用）。

```text
DSH
  └─ @deepseek-ai/dsh-mcp-client (transport: stdio)
       └─ bridge/mrs_sse_bridge.py
            └─ MRS mrs-ide-tools（本机回环 legacy HTTP+SSE）
```

DSH 内置的 MCP 客户端支持 `stdio` 和 `streamable-http`，而 MRS 3 当前的 `mrs-ide-tools` 使用 legacy SSE。
本仓库用一个本地 Python 进程完成 stdio ↔ SSE 转发，工具仍由 DSH 官方 MCP 客户端注册和调用。

## 特性

- **默认使用原 MRS 构建**：编译仍调用 MRS 自身的 `ide-build-project` / `ide-rebuild-project`，保留 MRS 构建流程、输出与构建产物。
- **避免构建进度窗抢前台**：MRS 默认的 `mrsplugin.build.progressbarType = "Progress Window"` 会在构建时创建独立的进度窗口。把该设置改为 `"Notification"` 后，构建进度以 MRS 内的通知显示，不再创建独立窗口。实测（2026-12-15，CH587W 工程，原 MRS 增量构建）在构建期间没有新窗口出现，前台窗口也没有切换。详见 [docs/VERIFICATION.md](docs/VERIFICATION.md)。
- **不抢 MRS 前台**：桥接器只访问 `127.0.0.1` 回环接口，不调用 MRS CLI、窗口激活、焦点切换或键鼠自动化。
- **自动发现 MRS 端口**：优先读取 `%USERPROFILE%\.config\opencode` 下的状态/绑定文件，并以 MRS 进程的监听端口和 `/health` 探测兜底；MRS 窗口重载换端口后下次调用会自动重连。
- **工具按需加载**：MRS 工具数量较多（实测 87 个，桥接器另保留已弃用的兼容工具 1 个 `mrs-silent-build`，共 88 个），插件设置 `toolLoading: on-demand`，避免一次把全部 schema 塞进上下文；不要加载或使用已弃用的 `mrs-silent-build`。
- **skill 随插件安装**：安装插件后 `mrs-ide` skill 会自动出现在 DSH 的 skill 目录中；仓库里同时保留 `skills/mrs-ide/SKILL.md`，便于手工复制或其它工具使用。
- **可移植路径**：插件启动时根据 DSH profile 目录自动定位随包桥接脚本；也支持用环境变量覆盖 Python、桥接脚本和 MRS 端口。

## 环境要求

- Windows（MRS 3 与桥接器当前只支持 Windows）。
- **MounRiver Studio 3** 正在运行，并已打开要操作的工程。当前验证环境为 MRS 3.0.0。
- **DeepSeek Harness** 支持插件/profile 的版本；当前验证版本为 **0.3.0-rc.2**。插件的 `engines.dsh` 设置为 `^0.3.0-rc.2`。
- Python 解释器：默认使用 MRS 自带 Python：
  `C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe`
  （该 Python 已包含 `requests`；若改用其它 Python，请安装 `bridge/requirements.txt` 中的依赖）。
- 烧录/调试功能额外需要 WCH-Link/WCH-LinkE 和对应驱动；仅查看、编辑、编译工程不需要。
- 已弃用的 `mrs-silent-build` 兼容工具（不建议使用）额外需要：工程已有 `obj/makefile`、MRS 自带 make/工具链、Git for Windows 的 `usr\bin`；默认的 MRS 构建不需要这些额外准备。

### 推荐的 MRS 设置：避免构建进度窗

MRS 默认使用独立进度窗口显示构建进度（`mrsplugin.build.progressbarType` 默认 `Progress Window`，内部会创建 `MRSModalProgressbar` / `createProgressWindow` 窗口）。请将其改为通知模式：

- MRS 界面：**Settings → Build → ProgressBar Type → Notification**；
- 或直接编辑 MRS 用户 `settings.json`：

```json
"mrsplugin.build.progressbarType": "Notification"
```

本插件不会自动修改用户的 MRS 设置，请在安装后由用户确认或手动设置。

## 安装

> 安装插件会修改当前 DSH profile（安装一个 bundle 并注册一个 MCP 服务和一个 skill）。请在用户确认后再操作。

先获取仓库：

```powershell
git clone https://github.com/xutongxin1/dsh-mrs-ide.git
```

然后任选一种安装方式：

### 方式 A：DSH Agent 使用插件管理器安装

在 DSH 中让 Agent 调用 `plugin_manager` 的 `install_bundle`，把 `target` 设为仓库的**本地绝对路径**，例如：

```text
plugin_manager(action="install_bundle", target="C:\\Users\\<you>\\dsh-mrs-ide")
```

安装结果应返回 `application: "applied"`。如果返回 `restart-required` 或工具没有出现，按提示重启 DSH。

### 方式 B：DSH CLI 安装（如果已启用 `dsh` 命令）

```powershell
dsh plugin --profile desktop add C:\Users\<you>\dsh-mrs-ide
# Web profile 用 --profile web
```

如果当前 DSH 版本支持从 GitHub 规格直接安装，也可以尝试：

```powershell
dsh plugin --profile desktop add github:xutongxin1/dsh-mrs-ide
```

不同 DSH 版本对 GitHub 安装格式支持不同；失败时请改用本地目录安装。

### 方式 C：DSH Desktop 图形界面

1. 先克隆仓库到本地目录。
2. 打开 DSH 的 **Plugins** 页面，选择添加本地插件。
3. 选择仓库目录 `dsh-mrs-ide` 并启用。
4. 必要时重启 DSH。

### 安装后检查

- 启动或确认 MRS 正在运行并已经打开工程（建议先打开 MRS，再启动/重载 DSH）。
- 确认 MRS 设置 `mrsplugin.build.progressbarType` 为 `Notification`（见上文）。
- 在 DSH 中应能看到 MCP 服务 `mrs_ide`；其工具在按需加载列表中以 `mcp__mrs_ide__<原始工具名>` 的形式提供。
- 技能目录中应出现 `mrs-ide`。如果技能没有出现，可以把 `skills/mrs-ide/SKILL.md` 复制到 `%USERPROFILE%\.dsh\skills\mrs-ide\SKILL.md`，然后重载 DSH。
- 使用前先加载所需工具，例如：

```json
{"tools": ["ide-get-root-type", "ide-get-projectToOperate", "ide-build-project", "ide-get-task-status"]}
```

调用方式为 `mcp__mrs_ide__ide-get-root-type` 等。

## 使用

安装成功后，直接对 Agent 说：

> 用 MRS 看一下当前工程的结构和芯片型号，只读，不要改代码。

> 给当前 MRS 工程加一个测试注释，然后编译并报告结果。

> 编译当前 MRS 工程并检查警告。

Agent 会使用 `mrs-ide` skill 的流程：先确认根类型与当前工程，再按需加载 MRS 工具、调用并轮询异步任务。编译默认走 MRS 自身的构建流程，不会自动改用本地 make。

关键规则（完整版见 [skills/mrs-ide/SKILL.md](skills/mrs-ide/SKILL.md)）：

- 工程任务开始前先调用 `ide-get-root-type`，再用 `ide-get-projectToOperate` 确认当前工程路径。
- 多数工程类工具只返回一段包含 `taskId` 的文本；必须用 `ide-get-task-status` 轮询到 `success` / `failed`，MRS 任务间隔不少于 10 秒（提交文本会说明）。
- 返回 `waiting_user` 时立即停止轮询，告诉用户在 MRS 界面完成确认。
- 修改工程源码使用 `ide-edit`；编译使用 `ide-build-project`（增量）或 `ide-rebuild-project`（清空重编）。
- 若编译时 MRS 窗口跳到前台，确认 MRS 设置 `mrsplugin.build.progressbarType` 为 `Notification`；不要改用已弃用的 `mrs-silent-build` 或切换构建方式。
- **不要把 MRS 窗口切到前台，不要使用 MRS CLI、窗口自动化或键鼠脚本。**
- 烧录、擦除、读保护、启动/停止调试必须获得用户明确授权，并先检查 WCH-Link；下载/调试仍走 MRS 的下载/调试流程，可能显示 MRS 界面，不属于静默路径。
- `mrs-silent-build` 已标记为**弃用（DEPRECATED）**，仅为向后兼容保留，不应加载或使用；如果旧会话/脚本误调用它，工具描述和返回结果都会给出弃用警告。编译一律使用 `ide-build-project` / `ide-rebuild-project`。

更多说明：

- [docs/INSTALL.md](docs/INSTALL.md)：详细安装、路径覆盖、手工安装 skill、卸载。
- [docs/USAGE.md](docs/USAGE.md)：常用工具与工作流。
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)：连接不到 MRS、多窗口、Python 路径、任务状态、构建窗口与已弃用工具问题。
- [docs/PROTOCOL.md](docs/PROTOCOL.md)：MRS 内部 MCP 端点、构建窗口机制与桥接实现说明。
- [docs/VERIFICATION.md](docs/VERIFICATION.md)：已验证范围与未验证事项。

## 配置

插件在挂载时解析以下环境变量（在启动 DSH 的环境中设置，或直接修改安装后包内的 `cordis.patch.yml`）：

| 环境变量 | 作用 | 默认 |
|---|---|---|
| `MRS_PYTHON` | MRS 自带 Python 的完整路径 | MRS 3 默认安装路径下的 Python |
| `MRS_BRIDGE` | `mrs_sse_bridge.py` 的完整路径 | 自动在 `%USERPROFILE%\.dsh\profiles\*\node_modules\dsh-mrs-ide\bridge\` 下查找 |
| `MRS_IDE_MCP_PORT` | 强制指定 MRS IDE MCP 端口（多窗口时使用） | 自动发现（状态文件 + 进程监听端口 + `/health` 验证） |
| `MRS_ROOT` | 非默认安装路径的 MRS 根目录（仅已弃用的 `mrs-silent-build` 兼容工具使用） | 从正在运行的 MRS 进程路径自动探测，回退到 `C:\MounRiver\MounRiver_Studio3` |

> 环境变量需要让 **DSH Host 进程**看得到；只在已运行会话的 shell 中临时设置不一定生效。最可靠的方式是以用户环境变量形式设置后完整重启 DSH，或在安装包的 `cordis.patch.yml` 中修改默认值。

多窗口：桥接器发现多个 MRS IDE MCP 端口时会报错并列出候选端口；通过 `MRS_IDE_MCP_PORT` 指定目标窗口端口。

其它环境变量：`MRS_IDE_MCP_PORT` 与 `MRS_ROOT` 会被插件的 `cordis.patch.yml` 透传给桥接进程。`PYTHONUTF8` / `PYTHONIOENCODING` 已由插件设置。

## 安全与限制

- 桥接器只连接 `127.0.0.1` 上属于 MRS 进程的端口；不监听网络端口，但 MRS 自身的 `mrs-ide-tools` 当前没有鉴权且带 CORS `*`，请勿将其暴露到局域网或公网。
- MRS 的 `mrs-ide-tools` 属于未公开内部接口，可能随 MRS 升级改变；本仓库不隶属于 WCH / MounRiver / DeepSeek，也不保证 MRS 版本兼容性。
- 防止 MRS 构建进度窗抢前台依赖 MRS 的用户设置 `mrsplugin.build.progressbarType = "Notification"`；桥接器不会自动修改该设置。MRS 升级后该设置名可能变化，需重新确认。
- 下载、烧录、调试未被静默化，仍由 MRS 的界面/调试会话执行，可能显示或激活 MRS 窗口；这些操作必须先获得用户明确授权并检查 WCH-Link。
- `mrs-silent-build` 已弃用，仅为兼容旧调用保留；它使用工程现有的 `obj/makefile`，可能绕过 MRS 的构建编排，若 `.cproject` 比 makefile 新会警告 makefile 可能过期。不要在新任务中使用。
- 烧录、擦除、读保护、调试等会改变硬件状态的操作必须由用户明确要求；不要自动化执行。
- 不要同时让 DSH 与 MRS 内置 Agent 操作同一工程/调试会话；可能发生状态竞争。
- 当前版本已用 CH592F 工程验证只读查询、`ide-edit`、MRS 构建；在 CH587W 工程验证了“原 MRS 构建 + Notification 设置”不抢前台。已弃用的 `mrs-silent-build` 曾在 v0.1.1/v0.1.2 中验证，现已不推荐使用。下载/调试需要 WCH-Link，未在本次验证中执行。
- 本插件不会自动重启 MRS、切换 MRS 当前工程或把 MRS 窗口带到前台。

## 目录

```text
dsh-mrs-ide/
├── AGENTS.md                  # 给 AI agent 的安装/使用/安全说明
├── README.md
├── LICENSE
├── CHANGELOG.md
├── package.json               # DSH bundle manifest
├── cordis.patch.yml           # MCP client row + skill row
├── index.js                   # 注册随包 mrs-ide skill
├── bridge/
│   ├── mrs_sse_bridge.py      # stdio ↔ MRS legacy SSE 桥接器（含已弃用的兼容工具）
│   └── requirements.txt
├── skills/mrs-ide/SKILL.md    # 操作规范（插件会自动注册）
├── locale/{en,zh}.json
├── icon.svg
└── docs/
    ├── INSTALL.md
    ├── USAGE.md
    ├── PROTOCOL.md
    ├── TROUBLESHOOTING.md
    └── VERIFICATION.md
```

## 其它 MCP 宿主

`bridge/mrs_sse_bridge.py` 是标准 MCP stdio 服务（另带已弃用的兼容工具 `mrs-silent-build`），也可以直接被其它支持启动 stdio MCP 服务的宿主使用：

```powershell
& "C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe" `
  -u "C:\path\to\dsh-mrs-ide\bridge\mrs_sse_bridge.py"
```

它实现了 `initialize`、`ping`、`tools/list`、`tools/call`，把 MRS 工具调用转发给当前工程，并保留已弃用的本地 make 兼容工具 `mrs-silent-build`。对于非 DSH 宿主，需要自行把 `mrs-ide` skill 中的 `mcp__mrs_ide__*` 名称和任务轮询规则适配到该宿主的工具命名。

## 版本与验证

- 插件版本：`0.1.3`
- 已验证 DSH：`0.3.0-rc.2`
- 已验证 MRS：3.0.0（CH592F、CH587W 工程）
- 验证日期：2026-12-15
- 详细记录见 [docs/VERIFICATION.md](docs/VERIFICATION.md)。

## License

MIT。见 [LICENSE](LICENSE)。
