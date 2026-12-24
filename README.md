# WeComMcpServer（企业微信本地数据 MCP 服务）

本地常驻的企业微信数据缓存与 MCP 查询服务。由你在网页控制台手动填入数据库 Key 与企微数据目录后，本服务负责把数据同步到本地 SQLite 缓存库（首次全量、之后增量更新），并向 AI Agent 提供只读缓存库的 MCP 查询接口。

> 本仓库不包含密钥提取功能。Key 获取工具见独立项目 `WeComKeyExtractor`。

---

## 下载可执行文件

在仓库右侧 **Releases** 页面可下载各平台构建好的文件：

| 文件 | 适用平台 |
|---|---|
| `WeComMcpServer-windows-x64.exe` | Windows 10/11 64 位 |
| `WeComMcpServer-macos-arm64.dmg` | Mac（M1/M2/M3/M4 等 Apple Silicon 芯片） |
| `WeComMcpServer-macos-x64.dmg` | Mac（Intel 芯片） |

也可以本地自行打包：安装 Python 3.10+ 后执行 `python build_all.py`。

---

## 使用步骤

### 1. 启动本地服务
- **Windows**：双击 `WeComMcpServer.exe`，会打开一个黑色命令行窗口（保持开着即为服务运行中），并自动打开浏览器控制台 `http://127.0.0.1:8765`。
- **macOS**：打开下载的 `.dmg`，把里面的 `WeComMcpServer` 拷到任意文件夹，双击（或在终端运行 `./WeComMcpServer`）。
  - 如果提示“无法验证开发者”，在终端执行一次：`xattr -cr ./WeComMcpServer` 后重新运行。

### 2. 在网页控制台添加数据集
1. 在输入框填写：
   - **名称**：自定义备注（如「电脑企微」）
   - **数据库密钥 Key**：32 位十六进制字符串（16 字节）
   - **数据目录**：点击「选择目录…」选择包含 `Messages1/Info.db` 的文件夹，支持：
     - Windows 电脑版：`C:\Users\<用户名>\Documents\WXWork\<ID>\Data`
     - macOS 电脑版：`.../Documents/Profiles/<哈希目录>`
     - Android 导出的私有目录包：`.../app_data/Profiles/<目录>`
2. 点击 **「添加并立即同步」**：服务会先验证 Key 是否能解开该目录（不匹配会报错提示），然后执行**首次全量同步**写入本地磁盘缓存库。
3. **之后自动增量同步**：后台默认每 60 秒按消息唯一游标自动追加新消息（可在页面修改间隔），也可点「立即增量同步」手动触发。

### 3. 复制 MCP JSON 配置到 AI Agent
网页最下方提供一键复制，也可手动复制：

**HTTP 模式（推荐，服务开着就能连）**
```json
{
  "mcpServers": {
    "wecom-local-data": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

**stdio 模式（Agent 直接拉起服务程序）**
在本地 `wecom_data/config.json` 写入 `[{"name":"我的企微","key_hex":"你的Key","data_dir":"目录路径"}]`，然后在 Agent 里配置：
```json
{
  "mcpServers": {
    "wecom-local-data": {
      "command": "/绝对路径/WeComMcpServer",
      "args": ["--stdio"]
    }
  }
}
```

## MCP 工具列表（全部只读本地缓存库）

- `list_datasets`：列出已同步好的数据集
- `list_sessions`：按名称搜索会话（群聊/私聊）
- `read_session`：分页读取某会话聊天记录（支持日期/发送人筛选）
- `search_messages`：FTS5 全文索引搜索关键词
- `session_context_for_ai`：拉取对话上下文供 AI 总结、写周报、提待办
- `session_stats`：统计会话发言排行

## 架构特点
- **磁盘 SQLite 缓存 + FTS5 全文索引**：不在内存里堆数据，低内存占用。
- **源文件只读**：绝不修改企微原始数据库。
- **缓存位置**：默认在程序同目录 `wecom_data/` 下，可用 `--data-store` 或 `--port` 自定义。
