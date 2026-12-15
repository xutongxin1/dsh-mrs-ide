# Changelog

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
