# 验证记录

验证日期：2026-12-14  
环境：Windows；MounRiver Studio 3（3.0.0）；DeepSeek Harness `0.3.0-rc.2`；CH592F 测试工程。

## 已验证

### 1. MRS 内部 MCP 端点

- `GET /health` 返回 `protocol: mcp`、`transport: sse` 及工具名列表。
- `POST /mcp` 返回 404，确认不是 Streamable HTTP。
- 通过 `GET /sse` + `POST /message?sessionId=...` 完成 `initialize`、`tools/list`。
- 初始化结果：`protocolVersion: 2024-11-05`，`serverInfo: mrs-ide-tools / 1.0.0`，capabilities 为 tools。
- 测试时工具数为 **87**。
- 三个独立 SSE 会话并发执行 `initialize` / `tools/list` / `ide-get-root-type` 均成功。

### 2. 插件加载与工具调用

通过 `plugin_manager` 以本地目录安装 bundle（`application: applied`）；bridge 进程由 DSH 的官方 MCP 客户端经 stdio 启动；MCP 服务 `mrs_ide` 连接成功。

> 说明：下面的工具行为、改码与编译验证使用的是与发布包共用同一 bridge 的本地原型插件；发布包本身的 `engines.dsh`、路径自动解析与 skill 自动注册在第 4 节用临时 release-test 副本单独验证。

通过 DSH 原生 MCP 工具（`mcp__mrs_ide__*`）验证：

| 项目 | 结果 |
|---|---|
| `mcp__mrs_ide__load_tools` | 按需加载工具成功 |
| `ide-get-root-type` | 单工程 CH592F |
| `ide-get-projectToOperate` | 返回 `C:\Users\xtx\mounriver-studio-projects\CH592F` |
| `ide-get-project-chipType` | 异步任务成功，CH592F |
| `ide-get-projectStructure` | 异步任务成功，返回工程逻辑树 |
| `ide-get-project-basic-property` | 异步任务成功 |
| `ide-get-project-build-property` | 异步任务成功 |
| `ide-get-template-structure` | 异步任务成功，返回本地 SDK 模板结构 |
| `ide-get-installed-toolchain` | GCC8 / GCC12 / GCC15（RISC-V）、ARM |
| `ide-check-link-status` | 返回“未找到 WCH-Link!”（测试时未接调试器） |

异步任务机制：从返回文本中提取 taskId；以 ≥10 秒间隔调用 `ide-get-task-status`；轮询到 `success` 后读取日志与结果。测试中未遇到 `waiting_user`（规则已在实现与文档中处理）。

### 3. 修改文件与编译

在测试工程 `CH592F` 上：

1. 通过 `ide-edit` 在 `User/Main.c` 的 `#include "CH59x_common.h"` 前插入测试注释：
   - 任务状态：`success`。
   - 文件从 2771 字节变为 2821 字节。
   - 原有 GB18030 编码与 CRLF 换行保持不变。
2. 通过 `ide-build-project` 增量编译：
   - 任务状态：`success`，警告列表为空。
   - `FLASH: 2820 B / 448 KB (0.61%)`；`RAM: 2728 B / 26 KB (10.25%)`。
3. 通过 `ide-edit` 移除测试注释：
   - 任务状态：`success`。
   - `Main.c` 的 SHA-256 恢复为原始值 `37e658ff89643b58bfcf8e9aa6954ab777fffad41277e878c7a70a96b8387252`。
4. 再次 `ide-build-project`：成功；`Main.o`、ELF、HEX 的生成时间晚于恢复后的 `Main.c`，确认修改已重新编译。

整个过程中，MRS 操作均通过 `mcp__mrs_ide__*` 完成；没有使用 MRS CLI、窗口激活、焦点切换或键鼠自动化。

### 4. 可移植配置与 skill 自动注册

使用一份临时 release-test 副本（与发布包结构相同；仅修改 package name、serverName、skill name 以避免与现有本地插件冲突）验证：

- `engines.dsh: ^0.3.0-rc.2` 通过 DSH 版本检查并成功激活；
- `cordis.patch.yml` 中的 `!!js` 表达式在 DSH Host 中求值成功，能够从 profile 的 `node_modules` 路径定位随包 bridge 脚本；进程实际以 profile 路径启动；
- `index.js` 能从 `skills/.../SKILL.md` 解析 frontmatter 并通过 `ctx.skills.register` 注册 skill，新 skill 出现在 DSH skill 目录；
- 对应 MCP 服务连接成功并暴露工具。

验证后已卸载临时 bundle 并清理测试文件。生产版 `SKILL.md` 的 frontmatter 也已用相同解析逻辑单独验证，能正确解析 `name` 与 `description`。

## 未验证 / 已知边界

- **未做硬件烧录和调试**：测试时 `ide-check-link-status` 报告未找到 WCH-Link；没有执行下载、擦除、读保护、启动调试等操作。相关流程只写入 skill/文档，未做真实硬件验收。
- **未做完整 DSH 退出重启回归**：安装通过 HMR 即时生效；插件持久化应由 DSH profile 管理，但未在此记录中做重启后的完整验证。
- **未验证多 MRS 窗口场景**：`MRS_IDE_MCP_PORT` 的选择逻辑已实现，但测试环境只有一个 MRS 窗口。
- **未验证非默认 MRS 安装路径**：默认 MRS Python 路径已测试；可通过 `MRS_PYTHON` 覆盖，但未对其它路径做实测。
- **未验证 Web profile 或自定义 DSH_HOME**：仅在 Desktop profile 上安装验证。
- **未验证所有 87 个工具**：覆盖了常用只读查询、工程结构/属性、编辑、编译；新建工程、下载、调试、驱动/外部工具、属性写入等未逐一验证。
- **未验证 MRS 版本兼容范围**：只在 MRS 3.0.0 上测试。MRS 内部协议未公开，升级后可能变化。
- **未验证 GitHub 直接安装和 DSH CLI 安装命令**：本次只验证了通过 DSH `plugin_manager` 安装本地目录；CLI/UI/GitHub 规格的安装方式取决于用户 DSH 版本。
- **未验证多客户端同时写入**：并发测试只覆盖独立只读请求；同一工程的并行写操作应避免。

## 安全边界

- MRS 的 `mrs-ide-tools` 在测试环境中无鉴权且 CORS 为 `*`，只应在本机回环使用。
- 任何烧录、擦除、读保护、调试操作都必须先得到用户明确授权，并检查 WCH-Link。
- Agent 不应把 MRS 切到前台；本插件和桥接器未实现任何窗口激活/键鼠自动化。
