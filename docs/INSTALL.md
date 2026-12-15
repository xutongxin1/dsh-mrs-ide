# 安装与配置

本文说明如何在 Windows 上把 `dsh-mrs-ide` 安装到 DeepSeek Harness（DSH），以及如何配置非默认路径。

## 1. 前置条件

- Windows 10/11。
- MounRiver Studio 3（MRS 3）已安装并已打开要操作的工程。多芯片/多板子时，建议每个目标工程单独开一个 MRS 窗口，以获得严格的工程 ↔ MRS 实例 ↔ SSE 一一对应。
- 建议的 MRS 设置：将 `mrsplugin.build.progressbarType` 设为 `Notification`（默认的 `Progress Window` 会在编译时创建独立进度窗口）。插件不会自动修改该设置。
- `mrs-silent-build` 兼容工具已弃用（DEPRECATED），不要使用；默认的 MRS 构建不需要为其准备 makefile、Git for Windows 或额外工具链。
- DeepSeek Harness 已安装，且当前版本支持 profile 插件。当前验证版本：**DSH 0.3.0-rc.2**。
  本包的 `package.json` 声明了：

  ```json
  "engines": { "dsh": "^0.3.0-rc.2" }
  ```

  如果你的 DSH 版本不在该范围内，安装会被拒绝或提示不兼容。升级 DSH，或自行验证后调整版本范围。
- MRS 自带 Python 及其 `requests` 库（默认可用）：

  ```powershell
  & "C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe" -c "import requests; print(requests.__version__)"
  ```

  如果 MRS 安装位置不同，先确认 Python 实际路径，并按第 4 节设置 `MRS_PYTHON`。
- 可选的烧录/调试条件：WCH-Link / WCH-LinkE 已连接，驱动已安装；多板调试时每块板子需要对应探针，并由用户确认每个 MRS 窗口/工程使用的探针。仅查看、编辑、编译工程不需要。

## 2. 获取仓库

```powershell
git clone https://github.com/xutongxin1/dsh-mrs-ide.git
```

安装插件会修改 DSH profile：新增一个 bundle、一个 MCP 服务（`mrs_ide`）和一个 skill（`mrs-ide`）。请在操作前确认用户希望安装。

## 3. 安装插件

### 方式 A：DSH Agent 使用 `plugin_manager`

让 DSH 中的 Agent 调用（`target` 必须是仓库的本地绝对路径）：

```text
plugin_manager(action="install_bundle", target="C:\\path\\to\\dsh-mrs-ide")
```

查看返回结果：

- `application: "applied"`：插件已生效。
- `restart-required` 或等待状态：按返回提示完成确认/重启。
- 版本或依赖错误：保留错误信息，不要手工改写 profile 的 `package.json` 或 `cordis.patch.yml` 绕过检查。

安装后，插件会自动：
- 新增 MCP 服务 `mrs_ide`（通过官方 `@deepseek-ai/dsh-mcp-client` 以 stdio 启动 `bridge/mrs_sse_bridge.py`）；
- 在 DSH skill registry 中注册 `mrs-ide` 技能。

### 方式 B：DSH CLI

如果本机已启用 `dsh` 命令：

```powershell
dsh plugin --profile desktop add C:\path\to\dsh-mrs-ide
```

Web profile 用 `--profile web`（或你实际使用的 profile 名称）。部分 DSH 版本也支持从 GitHub 规格直接安装：

```powershell
dsh plugin --profile desktop add github:xutongxin1/dsh-mrs-ide
```

不同 DSH 版本对该语法的支持可能不同；失败时请改用本地目录安装。安装完成后按 CLI 提示重启或重载。

### 方式 C：DSH Desktop 图形界面

1. 将仓库克隆到本机目录。
2. 打开 DSH 的 **Plugins** 页面，添加本地插件并选择仓库目录 `dsh-mrs-ide`。
3. 启用插件。
4. 如工具未立即出现，重启 DSH。

### 关于 skill

正常安装后，`index.js` 会自动读取 `skills/mrs-ide/SKILL.md` 并注册 `mrs-ide`，无需手工复制。

如果因宿主版本/安装方式导致 skill 没有出现，可手工安装：

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.dsh\skills\mrs-ide" | Out-Null
Copy-Item "C:\path\to\dsh-mrs-ide\skills\mrs-ide\SKILL.md" "$env:USERPROFILE\.dsh\skills\mrs-ide\SKILL.md"
```

然后重载 DSH。插件自动注册与手工副本内容相同；同时存在时按 DSH 的去重规则处理，也可以删除手工副本。

## 4. 路径与端口配置

插件在挂载时解析以下环境变量。它们需要被 **DSH Host 进程**看到：建议以用户/系统环境变量形式设置后完整重启 DSH；只在某个已运行会话的 shell 中临时设置可能不会传递给 Host。

| 变量 | 用途 | 默认行为 |
|---|---|---|
| `MRS_PYTHON` | 带 `requests` 的 Python 解释器完整路径 | `C:/MounRiver/MounRiver_Studio3/resources/app/resources/win32/components/WCH/Others/Python/default/python.exe` |
| `MRS_BRIDGE` | `mrs_sse_bridge.py` 的完整路径 | 自动扫描 `%USERPROFILE%\.dsh\profiles\*\node_modules\dsh-mrs-ide\bridge\mrs_sse_bridge.py`，也检查 `DSH_HOME` 下的 profiles |
| `MRS_IDE_MCP_PORTS` | 可选的逗号分隔 MRS IDE MCP SSE 端口列表，限制只发现/使用这些端口（如 `52053,52110`） | 自动发现（状态/绑定文件 + MRS 进程监听端口 + `/health` 校验） |
| `MRS_IDE_MCP_PORT` | 旧的单实例端口限制；只发现/使用一个 MRS 窗口 | 自动发现；多 MRS 场景请勿设置 |
| `MRS_OPENCODE_CONFIG_DIR` | 可选，覆盖 `%USERPROFILE%\.config\opencode`（状态与 `mcp-bind` 目录） | 默认用户目录下的 `.config\opencode` |
| `MRS_ROOT` | 非默认安装路径的 MRS 根目录（仅已弃用的 `mrs-silent-build` 兼容工具使用） | 从正在运行的 MRS 进程路径自动探测，回退 `C:\MounRiver\MounRiver_Studio3` |

也可以直接编辑安装后包中的 `cordis.patch.yml`，把默认路径/端口写死。注意：从 GitHub 或插件市场重新安装/更新插件时，该文件可能被覆盖；长期配置建议使用环境变量。

关于环境变量的一个实测注意点：在本次测试的 DSH Desktop 0.3.0-rc.2 中，DSH Host 的 `!!js` 求值上下文可访问 `USERPROFILE`，但不一定包含 `DSH_PROFILE_DIR` 等 DSH 变量。因此插件的桥接脚本定位使用 `USERPROFILE`/`DSH_HOME` 扫描 profiles 目录，而不是依赖 `DSH_PROFILE_DIR`。

多窗口 MRS（v0.2.0+）：**不需要**再设置 `MRS_IDE_MCP_PORT` 或重载插件。打开多个 MRS 窗口后，在 DSH 中调用 `mrs-discover` 获取 `instances`/`mappings`，然后对每次 MRS 工具调用传 `mrsTarget`（推荐 `instanceId`，如 `mrs-52053`）。若之前为单窗口设置过 `MRS_IDE_MCP_PORT`，多实例使用前请移除，否则桥接器会只发现该端口对应的一个实例。

`mrs-discover` 默认扫描活动工程目录、MRS 最近工作区、`mcp-bind` 目录、`%USERPROFILE%\mounriver-studio-projects`；其它目录可在调用时通过 `roots` 传入。详细流程和 `mrsTarget` 规则见 [MULTI_MRS.md](MULTI_MRS.md)。

## 5. 安装后检查

1. 确认 MRS 已经运行并打开了目标工程（建议先打开 MRS，再启动/重载 DSH）。多窗口时确认哪个窗口打开了哪个工程。
2. 在 DSH 中确认 MCP 服务 `mrs_ide` 已连接。它的工具是按需加载的；先调用 `mcp__mrs_ide__load_tools`，例如：

   ```json
   {"tools": ["mrs-discover", "ide-get-root-type", "ide-get-projectToOperate", "ide-get-installed-toolchain"]}
   ```

   然后调用 `mcp__mrs_ide__mrs-discover`（可带 `roots`），确认 `instances`、`mappings`（工程 ↔ MRS 实例 ↔ SSE）、`unmappedProjects` 和 `warnings`。再对目标带 `mrsTarget` 调用 `ide-get-root-type` / `ide-get-projectToOperate` 核对工程路径；单实例也可不带 `mrsTarget`。
3. 确认 skill 目录中有 `mrs-ide`。
4. 只读验证通过后，再进行任何用户要求的编辑/编译/下载操作。
5. 编译前确认 MRS 设置 `mrsplugin.build.progressbarType` 为 `Notification`；若用户授权测试编译，加载 `ide-build-project` 与 `ide-get-task-status`，应走 MRS 原构建流程。若编译时窗口跳到前台，参考 [TROUBLESHOOTING.md](TROUBLESHOOTING.md) 第 8 节。

多实例只读验证要点：两个以上 MRS 窗口时，`mrs-discover` 应为每个窗口给出一条 `instances` 记录；单工程窗口应在 `mappings` 中呈现工程 ↔ 实例 ↔ SSE 对应关系；不带 `mrsTarget` 且无路径参数的调用应返回“Multiple MRS instances”错误，而不是随机选一个窗口。详见 [MULTI_MRS.md](MULTI_MRS.md)。

## 6. 卸载

- 通过 DSH Plugins 页面停用/移除插件；或对 DSH Agent 使用 `plugin_manager` 的 `remove_bundle`，`target` 为 `dsh-mrs-ide`。
- 如果手工复制过 skill，可删除 `%USERPROFILE%\.dsh\skills\mrs-ide`。
- 从 profile 中移除链接后，如果系统里有遗留的 Python 桥接进程，关闭 DSH 或重启 DSH 后即可清理。
- 卸载不会修改 MRS 工程或 MRS 安装目录。

## 7. 更新

- 通过 DSH 插件管理界面更新，或重新执行安装命令（本地目录安装时先 `git pull`）。
- 更新后若 MCP 服务没有重连，重载插件或重启 DSH。
