# Instructions for AI agents

This repository is a **DeepSeek Harness (DSH) plugin and skill** for controlling one or more running **MounRiver Studio 3 (MRS)** instances through their local IDE tools. It supports **multi-MRS / multi-chip / multi-board** work by discovering MRS windows and their SSE endpoints, discovering `.wvproj` projects, and mapping **project ↔ MRS instance ↔ SSE endpoint** so each call can be routed with `mrsTarget`.

If a user points you at this repository, they want you to help install and/or use the plugin and the `mrs-ide` skill. Follow this file. Do not improvise GUI automation or MRS CLI usage.

中文说明见 [README.md](README.md)。多 MRS 映射原理与操作示例见 [docs/MULTI_MRS.md](docs/MULTI_MRS.md)。本文件是给 AI agent 的精简操作规范。

## 1. What this repository provides

- A DSH bundle package (`dsh-mrs-ide`) that:
  - registers MCP server `mrs_ide` by launching `bridge/mrs_sse_bridge.py` through the official `@deepseek-ai/dsh-mcp-client` over stdio;
  - registers the bundled `mrs-ide` skill with the DSH skill registry (`index.js`).
- The skill text: [`skills/mrs-ide/SKILL.md`](skills/mrs-ide/SKILL.md).
- A standard stdio MCP server (`bridge/mrs_sse_bridge.py`) that:
  - discovers running MRS windows/SSE endpoints and probes their active projects;
  - discovers `.wvproj` project files (active projects, MRS recent workspaces, MCP bind dirs, default projects folder, and optional `roots`);
  - returns a project ↔ MRS instance ↔ SSE mapping and routes tool calls to the selected instance with `mrsTarget`;
  - handles multiple in-flight requests concurrently across instances (per-instance calls are serialized);
  - retains a DEPRECATED bridge-local local-make tool (`mrs-silent-build`) only for backward compatibility.

The bridge exposes MRS's 87 IDE tools plus the bridge-local `mrs-discover` tool and the deprecated `mrs-silent-build` compatibility tool (89 total; MRS tool count can vary with MRS version). All MRS tools accept the optional `mrsTarget` argument, and DSH tools are named `mcp__mrs_ide__<rawName>` and loaded on demand. Do not load or use `mrs-silent-build`; it is marked DEPRECATED and retained only for backward compatibility. Compilation uses MRS's own build flow (`ide-build-project` / `ide-rebuild-project`). To avoid MRS's separate build-progress window taking the foreground, set MRS's `mrsplugin.build.progressbarType` to `"Notification"` (see 6.4).

## 2. Non-negotiable safety rules

1. **Never bring an MRS window to the foreground.** Do not use `SetForegroundWindow`, `AppActivate`, keyboard/mouse automation, UI scripting, screen clicking, or MRS CLI. All MRS operations must go through the `mcp__mrs_ide__*` tools. The bridge itself only talks to loopback HTTP. For compilation, use MRS's own build tools; do not use the deprecated local-make tool. If MRS's build progress window jumps to the foreground, check/ask the user to set `mrsplugin.build.progressbarType` to `"Notification"` (section 6.4).
2. **Never flash, erase, read-protect, or start/stop debugging without explicit user permission.** Check WCH-Link status first when those operations are requested. For multiple boards, each target needs its own permission scope and link/MCU check.
3. **Never guess the target MRS window/project.** With more than one MRS instance, always start with `mrs-discover` and pass the correct `mrsTarget` on every MRS call. Do not operate by "the currently active MRS window" when multiple instances exist; if the target is unclear, ambiguous, or mapping conflicts are reported, stop and ask the user.
4. **A project ↔ MRS instance ↔ SSE mapping does not prove WCH-Link/probe ↔ board assignment.** Before flashing/debugging multiple boards, ask the user to confirm each MRS window is configured with the intended probe/board, and check each target's link/chip separately. Never assume target A's link status applies to target B.
5. **Treat MRS `mrs-ide-tools` as an internal, unauthenticated local interface.** Do not expose it to other machines. Do not print or share ports more widely than necessary.
6. **Do not modify MRS installation files.** Do not use other file tools to bypass `ide-edit` for project files when the task is meant to be performed through MRS (the skill requires `ide-edit`).
7. **Do not silently install a DSH plugin or modify the DSH profile unless the user asked you to install/use this plugin.** Installing changes the profile and affects every session in it.
8. **Do not claim success from a submitted task.** Most MRS project tools are asynchronous; you must poll `ide-get-task-status` to a terminal state and report real results.
9. **Do not write to hardware or run destructive commands to "test" the setup.** Use read-only queries for verification unless the user explicitly authorizes edits/builds/debugging.
10. **Do not switch MRS projects, open projects/views, or change active projects in a solution unless the user asked for that state change.** `ide-get-projectToOperate` with `projectName` switches the active project in that window. Prefer one project per MRS window for multi-board work.

## 3. Prerequisites

Check these before installing or operating. Ask the user for anything you cannot verify yourself.

- Windows host.
- MounRiver Studio 3 is installed and **running with the target project(s) open**. For multi-chip/multi-board work, the user should open each target project in its own MRS window so the mapping is strictly one-to-one.
- For builds: recommended MRS user setting `"mrsplugin.build.progressbarType": "Notification"` so MRS's build progress does not open a separate foreground window. Do not change this setting silently; tell the user what it does or ask them to change it.
- `mrs-silent-build` is deprecated and should not be used; no extra setup is needed for normal MRS builds beyond MRS itself and the `Notification` progress setting above.
- DSH is installed and supports profile plugins. This release is tested on **DSH 0.3.0-rc.2**; the manifest declares `engines.dsh: ^0.3.0-rc.2`. If the host refuses due to version, report the incompatibility instead of forcing installation.
- Python available for the bridge. Default is MRS's bundled Python:
  `C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe`
  It ships `requests`. To use another Python, set `MRS_PYTHON` and install `bridge/requirements.txt`.
- Optional for flashing/debugging only: one WCH-Link/WCH-LinkE per board, connected and drivers installed. The bridge does not select or validate probes.
- The user has authorized installation (if you are about to install the bundle).

Useful read-only checks in PowerShell:

```powershell
# MRS processes present? One main window per target project is recommended.
Get-Process -Name 'MounRiver Studio 3' -ErrorAction SilentlyContinue | Select-Object Id,MainWindowTitle

# Default MRS Python has requests?
& "C:\MounRiver\MounRiver_Studio3\resources\app\resources\win32\components\WCH\Others\Python\default\python.exe" -c "import requests; print(requests.__version__)"
```

Do not start MRS with UI automation just to check. When MRS is not running and opening a project is needed (for example the user asked you to open the project or start MRS), follow the skill section “启动 MRS 并打开工程（当MRS未启动时）”: clear `ELECTRON_RUN_AS_NODE` in the shell and launch `MounRiver Studio 3.exe "<path>\<name>.wvproj"`; otherwise ask the user to open the target project(s). Never use MRS CLI or keyboard/window automation.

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

Use read-only checks first. Do not edit, build, flash, or debug unless the user asked for it.

1. Ensure MRS is running and has the expected project(s) open. For multiple windows, confirm which MRS window holds which project.
2. Confirm the MCP server `mrs_ide` is available in DSH and connected. Its tools are on-demand. Load the discovery/read-only set:

   ```json
   {"tools": ["mrs-discover", "ide-get-root-type", "ide-get-projectToOperate", "ide-get-installed-toolchain", "ide-get-task-status"]}
   ```

3. Call `mcp__mrs_ide__mrs-discover` (optionally with `{"roots": ["C:\\GitProject"]}`). Expected JSON:
   - `instances`: one entry per live MRS window/SSE endpoint, with `instanceId` (`mrs-<port>`), `endpoint`, `activeProjectPath`, `activeWvproj`, and best-effort `windowTitle`;
   - `mappings`: project ↔ instance ↔ SSE entries (`projectName`, `projectDir`, `wvproj`, `instanceId`, `port`, `endpoint`, `source`);
   - `unmappedProjects`: `.wvproj` files found on disk but not open in an MRS window;
   - `warnings`: probe/scanning/mapping conflicts.
   - Verify `.wvproj` paths exist and that each target project is mapped to the expected SSE port/window. If a project is only in `unmappedProjects`, ask the user to open it in an MRS window; do not claim it is controllable.
4. For a target, call `mcp__mrs_ide__ide-get-root-type` and `ide-get-projectToOperate` with `{"mrsTarget": "<instanceId or project path>"}` and verify the root type and project path. For a single MRS instance, omitting `mrsTarget` still works. If multiple instances are open, an untargeted call without path arguments must return an "Multiple MRS instances" error rather than silently choosing one.
5. `mcp__mrs_ide__ide-get-installed-toolchain` is a safe read-only check of MRS toolchains.
6. For build verification (only if the user authorizes a build), load `ide-build-project` and `ide-get-task-status`; pass `mrsTarget` when multiple instances exist; check the user's MRS setting `mrsplugin.build.progressbarType` is `Notification` first if they want to avoid a foreground build-progress window.
7. Confirm the `mrs-ide` skill is available and includes the multi-MRS discovery/mapping workflow and `.wvproj` discovery. If not, tell the user and use the manual skill-copy fallback from section 4.
8. For async project queries, follow section 6.3. Do not call a project tool and assume the returned task ID means completion.

If the MCP server is disconnected: check that at least one MRS instance is running with a project open; then reload the plugin or restart DSH. Do not use MRS CLI or GUI automation as a workaround.

## 6. Operating MRS

### 6.1 Loading tools and choosing targets

- Load the `mrs-ide` skill (`skill` tool) before doing MRS work if it is available.
- MRS tools are exposed as `mcp__mrs_ide__<rawName>`, but are **on-demand**: first call `mcp__mrs_ide__load_tools` with the raw names you need.
- Do not load the whole catalog (87 MRS tools + `mrs-discover` + deprecated `mrs-silent-build`, 89 total) "just in case"; load the minimum for the current task, and never load `mrs-silent-build`.
- For multi-MRS work, load `mrs-discover` first, then only the tools needed for that target/task.
- Every task starts with project discovery:
  - Single instance: `ide-get-root-type` → `ide-get-projectToOperate` (and/or `mrs-discover`).
  - Multiple instances: `mrs-discover` → pick target(s) from `mappings` → verify with targeted `ide-get-root-type`/`ide-get-projectToOperate` if needed.
- Use the project paths returned by MRS; do not assume the current DSH workspace is the MRS project.
- Do not call MRS GUI/CLI. Do not switch MRS projects or open views unless the user asked for that exact state change.

### 6.2 Multi-MRS discovery, `.wvproj` mapping, and `mrsTarget`

**Discovery (`mrs-discover`)**:

- Input: optional `roots` (array of absolute directories scanned for `.wvproj`, in addition to known roots) and `maxDepth` (0–6, default 3). Do not pass drive roots or huge trees; pass project parent directories.
- Default scan roots: active project dirs, MRS recent workspaces (`%APPDATA%\MounRiver Studio 3\User\workspaceStorage` → `.mrs-workspace`), MCP bind dirs for live instances, `%USERPROFILE%\mounriver-studio-projects`, plus provided `roots`. Scanning skips common heavy dirs (`.git`, `node_modules`, `obj`, `build`, etc.) and caps at 500 `.wvproj` files.
- The bridge enumerates live `mrs-ide-tools` SSE endpoints from MRS process listeners, `~/.config/opencode/mrs-serve-state.json`, and `mcp-bind/*.json`, validates `/health`, then queries each instance with `ide-get-root-type` and `ide-get-projectToOperate` (read-only; does not switch projects). It derives the active project path, finds matching `.wvproj`/`.project` names, and associates known workspaces/bind dirs to build `mappings`.
- Output (JSON text): `instances`, `mappings`, `unmappedProjects`, `searchRoots`, `warnings`, `maxDepth`, `generatedAt`. See [docs/MULTI_MRS.md](docs/MULTI_MRS.md) for a full example.
- Mapping semantics:
  - Each MRS window's **active project** is authoritative for its mapping (`source: "active-project"`).
  - Single-project windows yield 1:1 project ↔ instance ↔ SSE.
  - Solution windows may map several projects to the same instance (`rootKind: "solution"`); this is not strict 1:1. Some MRS tools act on the window's active project; for multi-board work, prefer one project per MRS window.
  - `.wvproj` files found on disk but not open appear only in `unmappedProjects`; they cannot be operated until the user opens them in an MRS window.
  - Conflicts/ambiguities are listed in `warnings`; stop and ask the user rather than picking one.

**Target routing (`mrsTarget`)**:

- Every MRS tool schema includes an optional `mrsTarget` string property. It is consumed by the bridge and is **not** forwarded to MRS.
- Accepted `mrsTarget` values (from `mrs-discover`): `instanceId` (recommended, e.g. `mrs-52053`), SSE port, endpoint URL, project directory, `.wvproj` path, unique project name, or unique window title. A file path inside a project is also matched by longest project-dir prefix.
- Real multi-window MRS can share one main process and one window title, and copied projects can share the same `.project` name (observed: two `CH592F` copies in `CH592F1`/`CH592F2`, both titled `CH592F - MounRiver Studio`). In such cases match by `instanceId`, `mrs-*` port, `projectDir`, or `.wvproj` path; project name/window title matching correctly reports ambiguity instead of guessing.
- With multiple live instances:
  - **Pass `mrsTarget` explicitly on every MRS call**, especially build, download, debug, and debug-control tools that have no path arguments.
  - The bridge can infer a target from `projectPath`/`filePath`-like arguments (longest matching project dir) and from recorded task IDs, but do not rely on inference for multi-board operations.
  - If a call has no `mrsTarget` and no inferable path/task, the bridge returns an error listing instances and the available mappings. Do not bypass it by guessing a port.
- With a single live instance: `mrsTarget` is optional; omitting it continues to work as before.
- If a target is ambiguous, unknown, or points to a project in `unmappedProjects`, the bridge returns a helpful error; re-run `mrs-discover` and ask the user if still unclear. Re-run discovery after opening/closing/reloading MRS windows or changing active projects.
- `MRS_IDE_MCP_PORT`/`MRS_IDE_MCP_PORTS` (section 7) can restrict the set of instances the bridge considers; auto-discovery should remain the default for multi-MRS.

**Concurrency**:

- The bridge handles incoming MCP requests concurrently; calls to different MRS instances can run in parallel (useful for multi-board pause/step/state reads). Calls to the same instance are serialized by a per-instance lock.
- Task IDs returned by MRS are remembered per instance so `ide-get-task-status` can route without `mrsTarget` in normal flows; if mapping is missing/ambiguous, pass `mrsTarget`.
- Do not fire conflicting writes/commands at the same project/instance concurrently even though the bridge serializes them; order state-dependent operations.

### 6.3 Asynchronous tasks (critical)

Many project tools immediately return text like:

```text
任务已提交 (ID: task_ide-get-project-chipType_...)。请使用 get-task-status 查询进度：查询间隔不少于 10 秒；...
```

Rules:

- Extract the identifier from the text (it is not a structured field; the bridge also records it).
- Poll `mcp__mrs_ide__ide-get-task-status` with `{"taskId": "<id>"}` at intervals of **at least 10 seconds** for MRS tasks (including the default `ide-build-project` / `ide-rebuild-project`).
- In multi-instance work, the bridge auto-routes the task ID to the issuing instance. If you pass `mrsTarget` on the original call, you may also pass it when polling; if the task mapping is unknown or ambiguous, pass the instance's `mrsTarget`.
- Do not use `mrs-silent-build`; if a legacy caller uses it, the tool returns a deprecation warning and local task text. Prefer MRS's build tools instead.
- Continue until the status is `success` or `failed` (or a comparable terminal state).
- If the status contains `waiting_user`, stop polling immediately and tell the user to confirm/save in the MRS UI. Do not loop permanently or bypass it.
- Submission is not completion. Never report success before polling a terminal state.
- On timeout or connection loss, do not automatically replay a side-effecting tool call. Check task status or ask the user.
- Poll serially; do not fire parallel writes on the same project. Different targets may progress independently.

### 6.4 Editing and building

- View/read first; make the minimum change.
- Use `mcp__mrs_ide__ide-edit` with `filePath`, `oldString`, and `newString`; poll its task. Confirm the file content afterward. For multi-MRS work, pass `mrsTarget` (or ensure `filePath` maps uniquely).
- If `ide-edit` fails, report the failure; do not edit MRS project files through a filesystem tool to "work around" it (unless the user explicitly asks for a non-MRS edit).
- Build with MRS's own flow by default: load `ide-build-project` / `ide-rebuild-project` and `ide-get-task-status`; call the build tool with the target and poll to completion. Use `ide-rebuild-project` for a clean rebuild; `ide-build-all` for all projects only if the user asked for that.
- **Avoid the build progress window taking the foreground**: MRS's default `mrsplugin.build.progressbarType` is `"Progress Window"`, which creates a separate build-progress dialog (`MRSModalProgressbar` / `createProgressWindow`). Set it to `"Notification"` (MRS Settings → Build → ProgressBar Type → Notification, or the user's MRS `settings.json`) to use in-window notifications instead. Verified in a controlled build of the active CH587W project: original MRS build succeeded and no new window or foreground change was observed. The bridge does not modify this setting automatically.
- `mrs-silent-build` is **DEPRECATED** and retained only for backward compatibility; do not load or use it. Its tool description, submission text, and task logs carry a deprecation warning. If a legacy caller invokes it, warn the user and prefer `ide-build-project` / `ide-rebuild-project`; do not rely on its artifacts.
- If the build fails, stop before any download/debug step and report the actual errors/warnings.
- The skill contains the full workflow.

### 6.5 Download, debugging, and multi-board synchronous debugging (high risk)

- Only when the user explicitly asks to flash/erase/debug, and only for the targets covered by that permission.
- First establish the mapping with `mrs-discover`. For each target separately:
  - `ide-check-link-status` with that target's `mrsTarget`; stop that target and report if no link is found.
  - `ide-check-mcu-type-match` / `ide-check-before-debug` as appropriate, still per target.
  - Ask the user to confirm each MRS window/project uses the intended WCH-Link/board for multi-board setups. The plugin cannot verify physical probe-to-board assignment.
- Start debug per target with `ide-start-debug-project` + `mrsTarget`; poll each returned task to a terminal success/failure state before proceeding.
- For synchronized debug operations (pause, continue, step, breakpoints, read variables/registers/memory/callstack):
  - Send the same debug tool to each target with its own `mrsTarget` (`ide-debug-pause`, `ide-debug-continue`, `ide-debug-set-breakpoint`, `ide-debug-read-variable`, etc.).
  - Different-target calls may be issued in parallel; the bridge processes them concurrently. Same-instance calls are serialized; do not issue state-dependent calls to the same instance in parallel.
  - Collect and verify every target's result before declaring a synchronized step complete. The bridge provides tool-call coordination, not a hardware-level sync barrier or cycle-accurate simultaneous trigger.
  - Poll task-based debug operations with `ide-get-task-status`; pass `mrsTarget` if routing is unclear.
- At the end, call `ide-stop-debug-project` per target and verify each session stopped. Do not leave boards in an unintended debug state.
- Never mix one target's `mrsTarget` with another target's project/command. Re-check mapping before any destructive or hardware-changing action.
- Downloading/flashing and debugging are not made silent: they run through MRS's download/debug flows and may display or raise MRS UI. They are not covered by the build-progress notification setting; tell the user this limitation.
- No auto-clicking the MRS UI; if MRS asks for confirmation in a modal, tell the user.
- Solution windows: some MRS tools act on the window's active project. Confirm the active project per target before debug/flash; for multi-board work, use one project per MRS window.

### 6.6 Multiple MRS windows

- The bridge now supports multiple MRS windows in one DSH MCP server. Do **not** set `MRS_IDE_MCP_PORT` to work around "multiple endpoints" errors; that old limitation is removed. If `MRS_IDE_MCP_PORT` is set (legacy configuration), discovery is intentionally restricted to that one port; remove it for multi-MRS use.
- Mapping is built from: live MRS SSE endpoints (process listeners/state/bind files + `/health`), each window's active project (`ide-get-root-type` + `ide-get-projectToOperate`), `.mrs-workspace`/workspaceStorage data, and `.wvproj` scanning.
- For strict 1:1 project ↔ instance ↔ SSE mapping, ask the user to open each target project in its own MRS window. A solution window maps multiple projects to one SSE endpoint.
- Window titles/PIDs are best-effort process metadata; mapping and routing rely on the live SSE endpoint and active-project query, not the window title.
- Multiple MRS windows may be hosted by a single MRS main process (same `windowPid`, same `MainWindowTitle`) with separate extension hosts/SSE ports. Do not rely on `windowPid`/`windowTitle` to distinguish windows; use `instanceId`/port/active project path. Duplicate `.project` names across copied projects are possible; use the project directory or `.wvproj` path.
- If the mapping is wrong, ambiguous, or a project is unopened, do not guess. Ask the user to adjust MRS windows, then call `mrs-discover` again. See [docs/MULTI_MRS.md](docs/MULTI_MRS.md) and [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).
- Optional fallback for nonstandard setups: set `MRS_IDE_MCP_PORTS` to a comma-separated list of MRS IDE MCP SSE ports to restrict discovery to those ports.

## 7. Configuration

See [README.md](README.md), [docs/MULTI_MRS.md](docs/MULTI_MRS.md), and [docs/INSTALL.md](docs/INSTALL.md) for detail. Environment variables used by the plugin:

- `MRS_PYTHON`: path to a Python interpreter with `requests` (defaults to MRS's bundled Python).
- `MRS_IDE_MCP_PORTS`: optional comma-separated list of MRS IDE MCP SSE ports; restricts multi-instance discovery to exactly those ports. Useful as an explicit override/testing fallback. If set, it takes precedence over `MRS_IDE_MCP_PORT`.
- `MRS_IDE_MCP_PORT`: legacy single-port override; restricts discovery/operation to one MRS instance. Leave unset for auto discovery and multi-MRS use.
- `MRS_OPENCODE_CONFIG_DIR`: optional override for the state/mcp-bind directory (defaults to `%USERPROFILE%\.config\opencode`); mainly for nonstandard setups/testing.
- `MRS_BRIDGE`: override the bridge script path if the automatic profile scan cannot find it.
- `MRS_ROOT`: optional override for a non-standard MRS installation path, retained for the deprecated `mrs-silent-build` compatibility tool; normally auto-detected from the running MRS process.

These are evaluated at DSH Host startup/mount. If you edit the installed package's `cordis.patch.yml`, explain to the user that plugin updates may overwrite it. Prefer setting environment variables before launching DSH for machine-specific paths.

## 8. Troubleshooting

Read [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) before proposing fixes. Common cases:

- **Tools missing / server disconnected** → no MRS instance running with a project open when DSH connected; start MRS and reload plugin/restart DSH. `mrs-discover` needs at least one live MRS instance for the MCP tool catalog to load.
- **`mrs-discover` shows zero instances** → MRS not fully started, MRS process name differs, or SSE port not discoverable. Ask the user to check MRS; optionally set `MRS_IDE_MCP_PORTS` to the known port(s), then reload. Do not use GUI automation.
- **No mapping for a project / mapping missing** → the project may not be open in an MRS window (`unmappedProjects`), the active-project probe failed, or scan roots missed it. Open it in MRS; pass its parent directory in `roots`; re-run `mrs-discover` and check `warnings`.
- **`mrsTarget` unknown/ambiguous** → use the latest `instanceId`, project directory, or `.wvproj` path from `mrs-discover`; avoid duplicate project names. Re-run discovery after opening/closing/reloading windows.
- **Target project "not open"** → the bridge found the `.wvproj` on disk but no MRS window has it active. If MRS is not running, follow the skill section “启动 MRS 并打开工程（当MRS未启动时）” to launch it with the `.wvproj`; if MRS is already running, ask the user to open it or use `ide-open-project` when the user explicitly asked; do not call `ide-open-project` unless explicitly asked.
- **Multiple MRS windows** → no longer an error by default. Call `mrs-discover`, route each call with `mrsTarget`. If you still see "multiple endpoints" errors, the running bridge may be old; reload/reinstall v0.2.0+. If legacy `MRS_IDE_MCP_PORT` is set, remove it for multi-MRS.
- **Solution window maps several projects to one instance** → expected; active project determines most operations. For multi-board work, use one project per window, or confirm/switch the active project explicitly.
- **Window title/PID missing or stale** → best-effort metadata only; use `instanceId`/port/project path from `mappings`; rediscover after MRS reload.
- **Concurrent debug calls** → different targets can run in parallel; same target is serialized. Do not rely on hardware-level synchronization; verify each target's response. Poll MRS tasks ≥10s apart.
- **Python / requests error** → verify default MRS Python path or set `MRS_PYTHON`.
- **Skill missing** → reload plugin/restart DSH; as a fallback copy `skills/mrs-ide/SKILL.md` into the user's `~/.dsh/skills/mrs-ide/` directory.
- **MRS build window jumps to the foreground** → check the user's MRS setting `mrsplugin.build.progressbarType`; if it is unset or `"Progress Window"`, ask the user to set it to `"Notification"`. Do not switch to the deprecated `mrs-silent-build`.
- **MRS build succeeded but output panel appeared** → normal MRS behavior; focus should stay where it was when using Notification. Do not try to hide/minimize the MRS window via automation.
- **`mrs-silent-build` appears in the tool catalog or is called** → it is DEPRECATED; do not load or use it. If a legacy caller invoked it, report the deprecation warning and use `ide-build-project` / `ide-rebuild-project` instead. Its legacy makefile/Git/MRS prerequisite errors are not worth fixing for new work.
- **Flashing/debugging showed or raised MRS UI** → expected: those flows are not silenced by this plugin; require explicit authorization and per-target WCH-Link checks.
- **`waiting_user`** → stop polling and relay the MRS UI confirmation request to the user.
- **No WCH-Link / wrong chip** → hardware connection/driver/board-mapping issue; per-target checks; don't attempt flashing/debugging.

Do not try to solve MRS connection problems by starting a foreground MRS instance or using GUI automation.

## 9. When the user only wants the skill, or uses another host

- The skill is just instructions; it cannot provide MRS tools without the plugin/another MCP bridge. Explain that distinction.
- For another MCP-capable host, `bridge/mrs_sse_bridge.py` is a standard MCP stdio server; configure it there, then adapt the tool names (`mrs-discover`, `mrsTarget`) and task-polling rules from `skills/mrs-ide/SKILL.md`.
- If you are not running inside DSH and cannot install plugins, do not claim the capability is installed. Give the user installation instructions and verification steps.

## 10. Repository map

- `cordis.patch.yml` — MCP client + skill rows; passes `MRS_IDE_MCP_PORTS`, `MRS_IDE_MCP_PORT`, `MRS_OPENCODE_CONFIG_DIR`, `MRS_ROOT`.
- `index.js` — registers the bundled `mrs-ide` skill.
- `bridge/mrs_sse_bridge.py` — multi-MRS discovery/routing MCP stdio ↔ legacy SSE bridge, `.wvproj` mapping, plus deprecated local-make compatibility tool.
- `skills/mrs-ide/SKILL.md` — the skill (also installed automatically).
- `docs/` — installation, usage, protocol, troubleshooting, verification, and multi-MRS mapping.
- `package.json` — DSH bundle manifest and compatibility (`engines.dsh`).

## 11. Reporting

When you finish, report:

- whether the plugin and skill are installed/active (and how you verified);
- the MRS instances involved (`instanceId`/SSE port/window title), the project ↔ instance ↔ SSE mapping (including `.wvproj` paths), and any unmapped/ambiguous projects;
- exactly which tool calls you ran, with which `mrsTarget`, and their resulting task states;
- whether builds used MRS's own build flow; if the deprecated `mrs-silent-build` was invoked, say so explicitly. If a build-progress window appeared or stole focus, report that and the observed MRS `mrsplugin.build.progressbarType` setting;
- for multi-board/debug work: per-target link/MCU checks, user authorization scope, debug sessions started/stopped, and whether any hardware-level synchronization was actually verified;
- any files changed and build results (if the user authorized edits/builds);
- what remains untested or blocked (e.g. no WCH-Link, only one MRS window available, waiting for user confirmation).

Mention that MRS windows were not brought to the foreground. If any was moved or focused by anything, say so honestly.
