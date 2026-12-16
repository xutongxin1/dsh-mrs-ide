# Changelog

## 0.2.1 — 2026-12-16

Skill/plugin docs: how to launch MRS and open a `.wvproj` when MRS is not running.

- Skill (`skills/mrs-ide/SKILL.md`):
  - Added section **“启动 MRS 并打开工程（当MRS未启动时）”**: clear `ELECTRON_RUN_AS_NODE` in the DSH shell (otherwise MRS/Electron starts as Node and exits immediately), launch `MounRiver Studio 3.exe "<path>/<name>.wvproj"` (0-byte `.wvproj` still opens from `.cproject`/`.project`), reload `include:mrs-ide-bridge` if the MCP server was disconnected at DSH startup, then `mrs-discover`.
  - Clarified the condition is “when MRS is not running”; MRS already running + project not open uses `ide-open-project` when needed.
  - Deprecated-build wording now defers to repository rules (e.g. `AGENTS.md`) when present.
- `AGENTS.md`: allowed `.wvproj` launch when MRS is not running; kept the no-CLI/no-window-automation rule.
- Verification (2026-12-16): launched MRS from DSH pwsh with `Center/CH587W.wvproj` after clearing `ELECTRON_RUN_AS_NODE`; reloaded `include:mrs-ide-bridge`; `mrs-discover` returned `mrs-62287`; `ide-rebuild-project` completed with warnings `[]` for both A and B slot configurations.

## 0.2.0 — 2026-12-15

Multi-MRS / multi-chip / multi-board support with `.wvproj` discovery and automatic project ↔ MRS instance ↔ SSE mapping.

- Bridge (`bridge/mrs_sse_bridge.py`):
  - Discovers all live MRS `mrs-ide-tools` SSE endpoints (process listeners, `mrs-serve-state.json`, `mcp-bind/*.json`, `/health` validation) instead of failing when more than one endpoint exists.
  - Probes each MRS instance read-only via `ide-get-root-type` and `ide-get-projectToOperate` to determine its active project; maps MRS process/extension-host ancestry to window title/PID where possible.
  - Adds bridge-local `mrs-discover` tool: scans active project dirs, MRS recent workspaces (`.mrs-workspace`), MCP bind dirs, `%USERPROFILE%\mounriver-studio-projects` and optional `roots` (maxDepth 0–6) for `.wvproj`; returns `instances`, `mappings`, `unmappedProjects`, `searchRoots`, `warnings`.
  - Adds an optional `mrsTarget` argument to every MRS tool schema. Targets resolve by instanceId (`mrs-<port>`), port, SSE URL, project dir, `.wvproj` path, unique project name, or unique window title; explicit targets are stripped before forwarding to MRS. Without a target, single-instance behavior is unchanged; with multiple instances, the bridge infers from project/file path arguments or errors with a mapping list; it never guesses.
  - Records MRS task IDs per instance so `ide-get-task-status` auto-routes; concurrent MCP requests are processed in worker threads (up to 32) with per-instance operation locks so different MRS windows can be operated in parallel.
  - Adds `MRS_IDE_MCP_PORTS` explicit port-list override (and keeps `MRS_IDE_MCP_PORT` as a legacy single-instance restriction); `MRS_OPENCODE_CONFIG_DIR` optionally overrides the state/bind directory.
  - MRS tool count is now 89 exposed tools (87 MRS + `mrs-discover` + deprecated `mrs-silent-build`). `mrs-silent-build` remains deprecated and unchanged in purpose.
- Skill, `AGENTS.md`, README, `docs/MULTI_MRS.md` (new), and other docs updated for:
  - `.wvproj` discovery and project ↔ instance ↔ SSE mapping; one-project-per-window recommendation for strict 1:1;
  - explicit `mrsTarget` routing for multi-MRS/multi-board operations;
  - multi-board synchronous debugging workflow with per-target WCH-Link/MCU checks, parallel per-target calls, and no hardware-level sync guarantee;
  - solution windows, unopened `.wvproj` projects, conflicts, port changes, and legacy env vars.
- Verification:
  - Real environment (single MRS window, CH587W): `mrs-discover` mapped CH587W ↔ `mrs-52053` ↔ `http://127.0.0.1:52053/sse` with `CH587W.wvproj`; explicit `mrsTarget` routing by instanceId/project dir and single-instance default calls worked; task ID recording/polling worked.
  - Mock multi-instance integration: two local fake MRS SSE servers + temporary `.wvproj` projects; verified 2-instance discovery/mapping, target forms, ambiguity/unknown/unopened errors, `projectPath`/`filePath` inference, task routing, and concurrent calls (two 0.6s calls overlapped in ~0.6s).
  - Mock solution-window test: single fake MRS instance with two `.wvproj` projects under a solution root; verified both projects map to the same instance/SSE endpoint and target routing by the non-active project name/`.wvproj`.
  - At v0.2.0 release time, real multi-window MRS and multi-board WCH-Link hardware were not tested (only one MRS window and no WCH-Link then); multi-board hardware remains untested, while real dual-window mapping was verified post-release below.
- Post-release real dual-window verification (2026-12-15): opened `CH592F1` and `CH592F2` under `C:\Users\xtx\mounriver-studio-projects` in two MRS windows; SSE endpoints `56749`/`56790` mapped to `mrs-56749`/`mrs-56790`; targeted reads returned the correct project paths in parallel; `.wvproj` target routing worked; duplicate project name `CH592F` was correctly rejected as ambiguous. Both windows shared one MRS main process/window title; use `instanceId` or project path for such copied projects. Real multi-board WCH-Link debugging remains untested.
- Unchanged: original MRS build is the default; `mrsplugin.build.progressbarType = Notification` guidance; `mrs-silent-build` remains deprecated.

## 0.1.3 — 2026-12-15

- Deprecated the bridge-local `mrs-silent-build` tool:
  - Its MCP tool description now starts with `DEPRECATED — do not use for normal compilation`.
  - Invoking it returns a deprecation warning in the submission text and task logs, and logs a warning on the bridge stderr.
  - The tool is retained temporarily for backward compatibility; the default and recommended compilation path is MRS's own `ide-build-project` / `ide-rebuild-project`.
- Bridge instructions, skill, `AGENTS.md`, README and docs updated to mark `mrs-silent-build` as deprecated instead of an optional fallback.
- No change to the original-MRS build flow or the `mrsplugin.build.progressbarType = Notification` guidance.

## 0.1.2 — 2026-12-15

Restored the original MRS build flow as the default and identified the source of foreground build windows.

- Bridge:
  - Removed the automatic silent-make routing for `ide-build-project` / `ide-rebuild-project`; these now always forward to MRS's own build flow. `mrs-silent-build` remains as an explicit optional fallback only.
  - Updated MCP instructions and tool description to make the original MRS build path and the optional fallback clear.
- MRS build window investigation:
  - MRS's default `mrsplugin.build.progressbarType = "Progress Window"` maps to the `MRSModalProgressbar` view and calls `createProgressWindow()` to create a separate build-progress window.
  - Setting `"mrsplugin.build.progressbarType": "Notification"` avoids that window. A controlled original-MRS incremental build of the active CH587W project succeeded (2.274s, `make -j16 all`); 100ms window/foreground monitoring recorded no new windows and no foreground change during the build.
  - Documented the setting, the mechanism, and the fact that `ide-build-all`, download, and debug are not silenced by it.
- Skill, `AGENTS.md`, README, and docs updated to recommend original MRS builds + Notification progress; local-make fallback is now opt-in only.
- Verification updated; see `docs/VERIFICATION.md`.

## 0.1.1 — 2026-12-15

Background silent builds without bringing the MRS window forward.

- Bridge (`bridge/mrs_sse_bridge.py`):
  - Added a bridge-local `mrs-silent-build` MCP tool that builds an MRS project via its generated `obj/makefile` with MRS's bundled make/toolchain in a hidden local process (`CREATE_NO_WINDOW`), with an async task ID polled through `ide-get-task-status`.
  - Transparently routes `ide-build-project` / `ide-rebuild-project` to the same silent make build when `obj/makefile` exists; legacy sessions keep their tool names and task-polling workflow.
  - Resolves MRS root (`MRS_ROOT` / running process path / default), compiler toolchain from the makefile, and Git for Windows `usr\bin` for `cmp`/`tr`/`sort`/`mv`; falls back to MRS only when the makefile is missing. `ide-build-all` remains on MRS UI.
  - Warns when `.cproject` is newer than `obj/makefile`; reports clear errors for missing makefiles, missing tools, and concurrent builds.
- Skill, `AGENTS.md`, README and docs updated: silent builds are the default; local silent-build polling is 2-3 seconds, other MRS tasks remain at least 10 seconds; first-build/makefile requirements and fallback behavior documented.
- Verified with the updated bridge over stdio on the CH592F test project: clean silent rebuild, legacy `ide-build-project` silent routing, missing-makefile error, remote async task forwarding, and no modification to the active CH587W project; see `docs/VERIFICATION.md`.

## 0.1.0 — 2026-12-14

Initial public release.

- DSH plugin bundle `dsh-mrs-ide`:
  - MCP server `mrs_ide` via the official `@deepseek-ai/dsh-mcp-client` over stdio.
  - Automatic discovery of the running MounRiver Studio 3 IDE MCP endpoint.
  - Portable path resolution for the bundled bridge and MRS Python.
  - On-demand MCP tool loading.
  - Automatic registration of the bundled `mrs-ide` skill.
- Python stdio ↔ MRS legacy HTTP+SSE bridge (`bridge/mrs_sse_bridge.py`).
- `mrs-ide` skill and documentation (Chinese README, English AI-agent instructions, protocol, troubleshooting).
- Verified against DSH 0.3.0-rc.2 and MounRiver Studio 3.0.0 on Windows; see `docs/VERIFICATION.md`.
