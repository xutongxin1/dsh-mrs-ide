# Instructions for AI agents

This repository is a **DeepSeek Harness (DSH) plugin and skill** for controlling the currently open **MounRiver Studio 3 (MRS)** project through its local IDE tools.

If a user points you at this repository, they want you to help install and/or use the plugin and the `mrs-ide` skill. Follow this file. Do not improvise GUI automation or MRS CLI usage.

中文说明见 [README.md](README.md)。本文件是给 AI agent 的精简操作规范。

## 1. What this repository provides

- A DSH bundle package (`dsh-mrs-ide`) that:
  - registers MCP server `mrs_ide` by launching `bridge/mrs_sse_bridge.py` through the official `@deepseek-ai/dsh-mcp-client` over stdio;
  - registers the bundled `mrs-ide` skill with the DSH skill registry (`index.js`).
- The skill text: [`skills/mrs-ide/SKILL.md`](skills/mrs-ide/SKILL.md).
- A standard stdio MCP server (`bridge/mrs_sse_bridge.py`) that bridges to MRS's local legacy HTTP+SSE `mrs-ide-tools` endpoint and adds a bridge-local silent build tool.

The bridge exposes MRS's 87 IDE tools plus the bridge-local `mrs-silent-build` tool (88 total) as native DSH tools named `mcp__mrs_ide__<rawName>`, loaded on demand. When a project has `obj/makefile`, the bridge routes `ide-build-project` / `ide-rebuild-project` to the same silent local make build instead of invoking the MRS build UI.

## 2. Non-negotiable safety rules

1. **Never bring the MRS window to the foreground.** Do not use `SetForegroundWindow`, `AppActivate`, keyboard/mouse automation, UI scripting, screen clicking, or MRS CLI. All MRS operations must go through the `mcp__mrs_ide__*` tools. The bridge itself only talks to loopback HTTP. Use the silent build path for compilation. If `obj/makefile` is absent, a first MRS build may be needed; ask the user before triggering anything that can raise the MRS window.
2. **Never flash, erase, read-protect, or start/stop debugging without explicit user permission.** Check WCH-Link status first when those operations are requested.
3. **Do not change the user's active MRS project accidentally.** Always call `ide-get-root-type` and `ide-get-projectToOperate` before project operations. If there are multiple projects or MRS windows and the target is unclear, ask the user.
4. **Treat MRS `mrs-ide-tools` as an internal, unauthenticated local interface.** Do not expose it to other machines. Do not print or share its port more widely than necessary.
5. **Do not modify MRS installation files.** Do not use other file tools to bypass `ide-edit` for project files when the task is meant to be performed through MRS (the skill requires `ide-edit`).
6. **Do not silently install a DSH plugin or modify the DSH profile unless the user asked you to install/use this plugin.** Installing changes the profile and affects every session in it.
7. **Do not claim success from a submitted task.** Most MRS project tools are asynchronous; you must poll `ide-get-task-status` to a terminal state and report real results.
8. **Do not write to hardware or run destructive commands to "test" the setup.** Use read-only queries for verification unless the user explicitly authorizes edits/builds.

## 3. Prerequisites

Check these before installing or operating. Ask the user for anything you cannot verify yourself.

- Windows host.
- MounRiver Studio 3 is installed and **running with the target project open**.
- For silent builds: the project must already have a generated `obj/makefile` (from at least one prior MRS build). The bridge also needs MRS's bundled make/toolchain and Git for Windows `usr\bin` (for `cmp`/`tr`/`sort`/`mv` used by MRS makefiles); it auto-detects these and reports missing pieces in the build log.
- DSH is installed and supports profile plugins. This release is tested on **DSH 0.3.0-rc.2**; the manifest declares `engines.dsh: ^0.3.0-rc.2`. If the host refuses due to version, report the incompatibility instead of forcing installation.
- Python available for the bridge. Default is MRS's bundled Python:
  `C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe`
  It ships `requests`. To use another Python, set `MRS_PYTHON` and install `bridge/requirements.txt`.
- Optional for flashing/debugging only: WCH-Link/WCH-LinkE connected and its driver installed.
- The user has authorized installation (if you are about to install the bundle).

Useful read-only checks in PowerShell:

```powershell
# MRS process present?
Get-Process -Name 'MounRiver Studio 3' -ErrorAction SilentlyContinue | Select-Object Id,MainWindowTitle

# Default MRS Python has requests?
& "C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe" -c "import requests; print(requests.__version__)"
```

Do not start MRS with UI automation just to check. Ask the user to open the target project if it is not open.

## 4. Installing the plugin

### If you have the `plugin_manager` tool (DSH agent)

1. Ensure the repository is available at a local absolute path (e.g. clone `https://github.com/xutongxin1/dsh-mrs-ide.git` into a folder that is not inside the MRS project).
2. Confirm with the user that installing a plugin into their DSH profile is wanted.
3. Call:

```text
plugin_manager(action="install_bundle", target="<absolute path to the dsh-mrs-ide checkout>")
```

4. Read the result:
   - `application: "applied"`: the bundle is live. The plugin's MCP server and skill should be available (MRS must be running/open for the MCP server to connect).
   - `restart-required` or a pending state: report it and ask the user to follow the prompt/restart.
   - Failure or version rejection: report the exact result; do not hand-edit `cordis.patch.yml` or the profile's package files to bypass it.
5. Verify (section 5). If tools or the skill do not appear, the plugin may need a reload or DSH restart; see [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

### If you do not have `plugin_manager`

You cannot install the bundle yourself unless the user provides a shell with the DSH CLI. Tell the user:

- clone this repository, then either:
  - use DSH's Plugins page to add the local directory as a plugin; or
  - if the `dsh` CLI is available, run `dsh plugin --profile desktop add <path-to-repo>` (use `--profile web` for the Web profile); or
  - for a DSH build that supports GitHub install specs: `dsh plugin --profile desktop add github:xutongxin1/dsh-mrs-ide`.
- Restart/reload DSH if needed after installation.

The plugin automatically registers the `mrs-ide` skill. Manual fallback for hosts where the skill does not appear: copy `skills/mrs-ide/SKILL.md` to `%USERPROFILE%\.dsh\skills\mrs-ide\SKILL.md` and reload DSH.

## 5. Verification after installation

Use read-only checks first. Do not edit or build unless the user asked for it.

1. Ensure MRS is running and has the expected project open.
2. Confirm the MCP server `mrs_ide` is available in DSH and connected. Its tools are on-demand:
   - Load the small set you need with `mcp__mrs_ide__load_tools`:

     ```json
     {"tools": ["ide-get-root-type", "ide-get-projectToOperate", "ide-get-installed-toolchain", "ide-get-task-status"]}
     ```

   - Call `mcp__mrs_ide__ide-get-root-type` and `mcp__mrs_ide__ide-get-projectToOperate`.
   - Expected: a root type such as "单工程 <name>" and the active project path. If the root type is a solution or source-only folder, follow the skill/ask the user.
   - `mcp__mrs_ide__ide-get-installed-toolchain` is a safe read-only check of MRS toolchains.
   - For silent build verification (only if the user authorizes a build), load `mrs-silent-build` and `ide-get-task-status`.
3. Confirm the `mrs-ide` skill is available. If it is not, tell the user and use the manual skill-copy fallback from section 4.
4. For async project queries, follow section 6.2. Do not call a project tool and assume the returned task ID means completion.

If the MCP server is disconnected: check that MRS is running with a project open; then reload the plugin or restart DSH. Do not use MRS CLI or GUI automation as a workaround.

## 6. Operating MRS

### 6.1 Loading tools and choosing the project

- Load the `mrs-ide` skill (`skill` tool) before doing MRS work if it is available.
- MRS tools are exposed as `mcp__mrs_ide__<rawName>`, but are **on-demand**: first call `mcp__mrs_ide__load_tools` with the raw names you need.
- Do not load the whole catalog (87 MRS tools + `mrs-silent-build`) "just in case"; load the minimum for the current task.
- Every project task starts with `ide-get-root-type`, then `ide-get-projectToOperate`.
- Use the project path returned by `ide-get-projectToOperate`; do not assume the current DSH workspace is the MRS project.
- Do not call MRS GUI/CLI. Do not switch MRS projects or open views unless the user asked for that exact state change.

### 6.2 Asynchronous tasks (critical)

Many project tools immediately return text like:

```text
任务已提交 (ID: task_ide-get-project-chipType_...)。请使用 get-task-status 查询进度：查询间隔不少于 10 秒；...
```

Rules:

- Extract the identifier from the text (it is not a structured field).
- Poll `mcp__mrs_ide__ide-get-task-status` with `{"taskId": "<id>"}`.
  - Use **2-3 seconds** for local silent build tasks (`mrs-silent-build`, or silent-routed `ide-build-project` / `ide-rebuild-project`; their submission text says "本地静默构建任务").
  - Use **at least 10 seconds** for MRS-internal tasks (their submission text still says "查询间隔不少于 10 秒").
- Continue until the status is `success` or `failed` (or a comparable terminal state).
- If the status contains `waiting_user`, stop polling immediately and tell the user to confirm/save in the MRS UI. Do not loop permanently or bypass it.
- Submission is not completion. Never report success before polling a terminal state.
- On timeout or connection loss, do not automatically replay a side-effecting tool call. Check task status or ask the user.
- Poll serially; do not fire parallel writes on the same project.

### 6.3 Editing and building

- View/read first; make the minimum change.
- Use `mcp__mrs_ide__ide-edit` with `filePath`, `oldString`, and `newString`; poll its task. Confirm the file content afterward.
- If `ide-edit` fails, report the failure; do not edit MRS project files through a filesystem tool to "work around" it (unless the user explicitly asks for a non-MRS edit).
- Prefer silent background builds. Load `mrs-silent-build` and `ide-get-task-status`; call `mrs-silent-build` with optional `projectPath` and `clean` (`false` incremental, `true` clean rebuild), then poll to completion. It reads the project's `obj/makefile` and runs MRS's make/toolchain in a hidden local process; it does not invoke MRS UI or raise the MRS window.
- Legacy compatibility: `ide-build-project` / `ide-rebuild-project` are transparently routed to the same silent make build when `obj/makefile` exists. `ide-build-all` is not routed and still uses MRS UI.
- If `obj/makefile` is missing: `mrs-silent-build` fails clearly; legacy build tools fall back to an MRS UI build that may raise the MRS window. If the user wants no window, have them build once in MRS (or obtain explicit consent for a foreground MRS build) before using the legacy tools.
- If `.cproject` is newer than `obj/makefile`: the bridge warns and still uses the existing makefile. After changes to `.cproject` or build properties, have MRS regenerate the makefile.
- If the build fails, stop before any download/debug step and report the actual errors/warnings.
- The skill contains the full workflow.

### 6.4 Download and debug (high risk)

- Only when the user explicitly asks to flash/erase/debug.
- Check WCH-Link with `ide-check-link-status` first; stop and report if no link is found.
- Use `ide-check-mcu-type-match` / `ide-check-before-debug` as appropriate.
- Never leave the user's hardware in an unintended state; follow the user's limits.
- No auto-clicking the MRS UI; if MRS asks for confirmation in a modal, tell the user.

### 6.5 Multiple MRS windows

If the user has multiple MRS windows and auto-discovery reports multiple endpoints, set `MRS_IDE_MCP_PORT` to the target window's MRS IDE MCP port (found in the bridge error message, or via MRS process listener inspection) in the environment used by DSH, then reload the plugin. Do not guess a window silently; ask the user if uncertain.

## 7. Configuration

See [README.md](README.md) and [docs/INSTALL.md](docs/INSTALL.md) for detail. Environment variables used by the plugin:

- `MRS_PYTHON`: path to a Python interpreter with `requests` (defaults to MRS's bundled Python).
- `MRS_IDE_MCP_PORT`: force the target MRS IDE MCP port.
- `MRS_BRIDGE`: override the bridge script path if the automatic profile scan cannot find it.
- `MRS_ROOT`: optional override for a non-standard MRS installation path used by silent builds; normally auto-detected from the running MRS process.

These are evaluated at DSH Host startup/mount. If you edit the installed package's `cordis.patch.yml`, explain to the user that plugin updates may overwrite it. Prefer setting environment variables before launching DSH for machine-specific paths.

## 8. Troubleshooting

Read [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) before proposing fixes. Common cases:

- **Tools missing / server disconnected** → MRS not running, no project open, MRS started after DSH; start MRS and reload plugin/restart DSH.
- **No MRS endpoint found** → MRS not fully started or process name differs; the bridge reports candidate ports. Ask the user to check MRS.
- **Multiple endpoints** → set `MRS_IDE_MCP_PORT`.
- **Python / requests error** → verify default MRS Python path or set `MRS_PYTHON`.
- **Skill missing** → reload plugin/restart DSH; as a fallback copy `skills/mrs-ide/SKILL.md` into the user's `~/.dsh/skills/mrs-ide/` directory.
- **Silent build says `obj/makefile` not found** → the project has not been built in MRS yet, or the build config needs regeneration. A first MRS build is required; tell the user, or ask permission for an MRS UI build. Do not delete/rewrite makefiles manually.
- **Silent build fails with missing `cmp`/`tr`/`sort`/`mv` or "Git usr/bin not found"** → Git for Windows is not installed/detected; install Git for Windows or ensure its `usr\bin` is available. The bridge adds it automatically when it can find it.
- **Silent build cannot locate MRS/toolchain** → verify MRS installation, or set `MRS_ROOT`; do not start MRS via automation.
- **Silent build warns `.cproject is newer than obj/makefile`** → build configuration changed after the makefile was generated; have the user rebuild/regenerate via MRS before relying on the output.
- **"A silent build is already running"** → wait for the current task to finish; do not start parallel builds on the same project.
- **`ide-build-project` opened the MRS window** → likely `obj/makefile` was missing (or active-project resolution failed) and it fell back to MRS, or `ide-build-all` was called. Use `mrs-silent-build` (and ensure the makefile exists) when silence is required.
- **`waiting_user`** → stop polling and relay the MRS UI confirmation request to the user.
- **No WCH-Link** → hardware connection/driver issue; don't attempt flashing/debugging.

Do not try to solve MRS connection problems by starting a foreground MRS instance or using GUI automation.

## 9. When the user only wants the skill, or uses another host

- The skill is just instructions; it cannot provide MRS tools without the plugin/another MCP bridge. Explain that distinction.
- For another MCP-capable host, `bridge/mrs_sse_bridge.py` is a standard MCP stdio server; configure it there, then adapt the tool names and task-polling rules from `skills/mrs-ide/SKILL.md`.
- If you are not running inside DSH and cannot install plugins, do not claim the capability is installed. Give the user installation instructions and verification steps.

## 10. Repository map

- `cordis.patch.yml` — MCP client + skill rows.
- `index.js` — registers the bundled `mrs-ide` skill.
- `bridge/mrs_sse_bridge.py` — MCP stdio ↔ MRS legacy SSE bridge, plus local silent make builds.
- `skills/mrs-ide/SKILL.md` — the skill (also installed automatically).
- `docs/` — installation, usage, protocol, troubleshooting, verification.
- `package.json` — DSH bundle manifest and compatibility (`engines.dsh`).

## 11. Reporting

When you finish, report:

- whether the plugin and skill are installed/active (and how you verified);
- the MRS root project and path you operated on;
- exactly what tool calls you ran and their resulting task states;
- whether builds were silent; if a legacy build fell back to MRS UI, say so explicitly;
- any files changed and build results (if the user authorized edits/builds);
- what remains untested or blocked (e.g. no WCH-Link, waiting for user confirmation).

Mention that MRS was not brought to the foreground. If it was moved or focused by anything, say so honestly.
