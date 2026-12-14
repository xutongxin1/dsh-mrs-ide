# Changelog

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
