# ChatLens

**ChatLens 是基于 [Moect](https://github.com/mofan6/Moect)（GPL-3.0）二次开发的 Windows 本地微信群聊复读分析、趣味总结与离线归档工具。**

在完整保留 Moect 本地只读接入电脑微信 4.x 与离线归档能力的基础上，ChatLens 专注于单个群聊在指定时间范围内的“复读文化”统计分析：多维度自动识别重复内容、区分同模板改字梗图与同一事件后续更新、生成可钻取原始证据的分析报告与“火星群友榜”趣味打趣，并支持导出脱敏长图海报（PNG）与离线归档（HTML / JSON）。

**[产品定义](docs/chatlens/00-product-design.md)** · **[进度路线图](docs/chatlens/09-roadmap.md)** · **[ChatLens 更新记录](CHANGELOG-CHATLENS.md)** · **[Moect 基础使用指南](docs/usage.md)** · **[参与贡献](.github/CONTRIBUTING.md)** · **[问题反馈](https://github.com/yuanbaoerer/ChatLens/issues)**

[![系统](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-8771cf?labelColor=282333&style=flat-square)](docs/usage.md)
[![许可证](https://img.shields.io/badge/license-GPL--3.0-8771cf?labelColor=282333&style=flat-square)](LICENSE)
[![上游基线](https://img.shields.io/badge/upstream-Moect%202.1.1-8771cf?labelColor=282333&style=flat-square)](https://github.com/mofan6/Moect/tree/v2.1.1)

---

## 核心功能

| 模块 | 主要能力 |
| --- | --- |
| **多维度确定性复读检测（离线可用）** | 自动识别精准与近似图片、GIF / 表情包、重复文本、链接 / 转发文章，以及 `chatrecord` 合并转发记录整包判重；单独区分同模板改字梗图、同一事件后续更新与待人工复核聚类，并将转发重复准确归属到群内发送者。 |
| **火星群友榜与 4 风格有据打趣** | 汇总群内高频复读排行与代表证据，支持 **温和调侃**、**火星救援播报**、**群聊颁奖词**、**鲁迅文风** 四种打趣风格；严格基于真实统计与 `u_<12hex>` 化名核验数字事实，杜绝捏造引用，并在本地缓存支持免重跑切换风格。 |
| **可选 AI 与语义引擎配置** | 在“设置 → AI 模型与语义引擎”中可独立配置 **LLM 生成模型**（支持 `opencode-go`、`opencode-zen`、`openai-compatible`）与 **Jev 语义判定引擎**；自动规范化 Endpoint 短路径、为 `opencode-*` 自动生成并携带 `x-opencode-session` 请求头，支持推荐模型清单、实时 `/models` 拉取与保存前连接探测。 |
| **脱敏导出、PNG 海报与保留控制** | 支持离线渲染 `1080px` 宽 **PNG 总结海报长图**（跟随桌面浅/深色模式、8 种强调色、选中打趣卡片与至多 3 条已选脱敏摘录），以及脱敏 **HTML / JSON** 导出（默认将内部化名脱敏为 `member_#N`）；支持分析历史保留策略设置与手工清理。 |
| **保留 Moect 2.1.1 基础能力** | 延续微信 4.x 只读会话连接、朋友圈（支持按月查看图片状态）、收藏表情与微信收藏的本地浏览及 8 种格式导出（新增 SQLite）；同步上游 HTML/JSON/JSONL 增量更新与附件补导、多层合并转发修复、导出 HTML 宽屏自适应侧栏、会话隐藏列表、插件与内置个人/双人年报、语音转文字、本地只读 MCP 接入及启动加载页等能力（见 [2.1.1 更新说明](docs/release-2.1.1.md)）。 |

> 无模型或离线环境下，确定性检测器、统计图表、证据钻取与脱敏 HTML / JSON / PNG 基础导出仍可独立完整使用。

---

## 隐私与安全边界

- **本地只读、不改写数据**：微信数据库、缓存媒体与导入快照均只读访问，绝不修改或删除任何微信消息，也不包含任何用于收集聊天记录的远端服务器。
- **云端调用默认关闭且可预览**：仅在用户主动启用 AI 阶段并在分析预览页确认目标主机（`endpoint_host`）、联网状态、预计请求数与 token 估算后，才会向外发送经过本地脱敏与 prompt 转义的受限内容。
- **凭据本机隔离**：Windows 环境下 API Key 使用当前用户 DPAPI（`CryptProtectData`）加密存储于私有工作区；非 Windows 宿主下仅存于当前进程内存，或通过环境变量读取，绝不明文写入磁盘。
- **Fork 发行身份隔离**：安装包标识为独立 `Moect ChatLens`（独立 `AppId`、互斥锁与默认安装目录），且已清空 `ui/online-config.json` 以禁用上游在线更新通道，不会覆盖或误升上游 Moect 安装版（注：因保留上游 `core/paths.py`，运行时应用数据目录仍共用 `%LOCALAPPDATA%\Moect`）。

---

## 环境要求与源码运行

当前面向 **Windows 10（1809+）/ Windows 11 x64**（需 Microsoft Edge WebView2 Runtime）与 **Windows 微信 4.x**（版本更新可能影响接入适配；亦可使用已授权离线 JSONL/SQLite 导出进行分析）。

```powershell
# 1. 创建并激活 Python 3.11 虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. 安装前端依赖并构建（输出至 ui-qce/）
npm ci --prefix frontend
npm run build --prefix frontend

# 3. 启动桌面端（WebView2 宿主；app.py 为保留的旧 Qt 宿主）
python edge_app.py
```

### 测试与打包

```powershell
# 运行 ChatLens 分析核心单元测试
python -m unittest discover -s tests/analytics -p "test_*.py"

# 构建可执行目录；安装 Inno Setup 6.5+ 后可生成 Fork 独立安装包
python scripts/build.py
.\scripts\installer\build.ps1 -OutputDirectory .\release
```

WSL2 + Windows 混合开发与测试分工说明见 [混合开发环境指南](docs/chatlens/dev-environment.md) 与 [隐私与安全设计](docs/chatlens/10-privacy-security.md)。

---

## 目录与文档索引

- `analytics/`：ChatLens 跨平台分析核心、检测器、聚类、模型 Provider 适配、配置存储、桌面桥接与海报渲染
- `frontend/`、`ui-qce/`：桌面端 React + TypeScript 源码及预编译界面资源
- `wx4/`、`core/`、`ui/`：上游 Moect 微信读取、媒体解码与归档模块（尽量保持上游边界以方便持续同步）
- `scripts/`：构建、打包（含 `scripts/windows.spec`）与 Windows 验收脚本
- `docs/chatlens/`：ChatLens 设计契约、路线图、上游同步策略（[11-upstream-strategy.md](docs/chatlens/11-upstream-strategy.md)）与 Windows 验收文档
- `docs/usage.md`、`docs/build.md`、`docs/mcp.md`、`docs/plugins.md`：上游 Moect 基础操作、构建、MCP 接入与插件说明

---

## 上游致谢与许可证

本项目依据 **[GNU GPL v3.0](LICENSE)** 开源发布，是基于 **[mofan6/Moect](https://github.com/mofan6/Moect)**（当前已同步至 `2.1.1`，`b5c6e15`）的独立二次开发分支（Fork）。

ChatLens 是独立个人维护的衍生项目，与上游 Moect、微信、腾讯及相关开源项目均不存在官方隶属或授权关系。上游与第三方组件的原始著作权及许可证声明完整保留于：

- [原始著作权声明（Moect-NOTICES.txt）](THIRD_PARTY_LICENSES/Moect-NOTICES.txt)
- [第三方许可证目录（THIRD_PARTY_LICENSES）](THIRD_PARTY_LICENSES)
- [上游 Moect 历史更新记录（CHANGELOG.md）](CHANGELOG.md) · [ChatLens 二开更新记录（CHANGELOG-CHATLENS.md）](CHANGELOG-CHATLENS.md)
