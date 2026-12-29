# ChatLens 更新记录

本文件专门记录 **ChatLens（Fork 自 [mofan6/Moect](https://github.com/mofan6/Moect)）** 的二开功能演进、配置修复与上游同步节点，以便与根目录保留的上游 [CHANGELOG.md](CHANGELOG.md) 清晰隔离。

---

## 2026-12-29

### 同步上游 Moect `v2.1.1`（`sync/upstream-2.1.1`）
- **合并基线**：在快进纳入 PR #50 / `fix/sync-progress-docs` 后的 `main`（`c771e59`）基础上，于 `sync/upstream-2.1.1` 分支以 `--no-ff` 合并上游标签 `v2.1.1`（`b5c6e15`；未合并 `upstream/main`）。
- **同步的上游主要变更（`v1.4.1`–`v2.1.1`）**：
  - 插件页（在线安装、本地导入、更新、卸载）与默认关闭的内置个人/双人年报；
  - 语音转文字导出、朋友圈按月查看高清/缩略/缺失图片状态、会话隐藏列表与启动加载页/公告动画修复；
  - SQLite 导出格式、HTML/JSON/JSONL 增量更新与附件补导、多层合并转发及同名附件漏导修复、导出 HTML 宽屏自适应侧栏；
  - 本地只读 MCP 服务与 `MoectMCP.exe` / `scripts/windows.spec` 打包配置。
- **保留的 Fork 隔离与界面集成**：
  - `core/service.py` 保留上游插件与配置关闭逻辑，仅维持 `_chatlens` 瘦桥接（`chatlens_*` 路由、锁与关闭清理，保持纯 CRLF）；
  - `ui/online-config.json` 保持清空（禁用上游在线更新通道）；
  - `scripts/installer/Moect.iss` 保留 `Moect ChatLens`、`AppId`/`SetupMutex`（`4F2C9B7E-6A1D-4C3E-9B52-7D8E1A0F6C24`）、`yuanbaoerer/ChatLens` URL、`%LOCALAPPDATA%\Programs\Moect-ChatLens` 与 `Moect-ChatLens-<version>-Setup-x64.exe`（同时保留上游 `AppVersion "2.1.1"`、`CloseApplicationsFilter=Moect.exe,MoectMCP.exe` 及 `_rust.pyd` `[InstallDelete]`）；
  - `scripts/build.py` 保留 `FileDescription`/`ProductName='Moect ChatLens'` 并调用 `scripts/windows.spec`；`scripts/publish_release.py` 整合 `_git_token()` 与 `--plugins`，默认发布仓库保持 `yuanbaoerer/ChatLens` 与 `Moect-ChatLens-*` 资产名，并新增拒绝 `mofan6/Moect`、`mofan6/moect-plugins` 及非本 Fork `--plugins` 的 fail-closed 护栏；`scripts/windows_acceptance.py` 6 项 `release_identity()` 校验全部通过；
  - `frontend/src/App.tsx`、`SettingsPage.tsx`、`PublisherApp.tsx` 保留 `AnalyticsPage`、`ProviderSettings`/`RetentionSettings`、`useFocusTrap`、`useVisibleInterval` 与 Vitest/Testing Library 依赖（`package.json`/`package-lock.json` 版本同步至 `2.1.1`），并重建 `ui-qce/`（`assets/index-10GMEwEH.js`、`assets/index-CQqybPsP.css`），移除旧父分支产物。
- **Linux/WSL 验证与未覆盖项披露**（`.venv-wsl` Python 3.11.15）：
  - **Analytics**：并发运行（与 83 子进程探测同时执行）`.venv-wsl/bin/python -m unittest discover -s tests/analytics` 为 `Ran 433 tests in 365.588s`（`FAILED (failures=1, skipped=1)`，`test_gui_bridge.AnalyticsBridgeTests.test_provider_budgets_enforced_per_run_across_bridge_runs` 在高负载下于 `wait_for_run` 超时）；单独重跑 `.venv-wsl/bin/python -m unittest tests.analytics.test_gui_bridge` 为 `Ran 20 tests in 87.248s` — `OK (skipped=1)`（跨两次运行共 432 通过、1 Windows 专属跳过 `test_desktop_service_routes_chatlens_actions`）。
  - **Moect 基线**：`.venv-wsl/bin/python -m unittest tests/test_windows_version.py tests/test_publisher_startup.py` — `Ran 8 tests in 0.006s`、`OK`。
  - **其余 83 个上游 `tests/test_*.py` 探测**（未安装额外包）：**8 通过**（`test_annual_stats`、`test_archive_photos`、`test_forward_structure`、`test_json_records`、`test_plugin_submissions`、`test_publisher_official`、`test_publisher_upstream`、`test_startup_cards`）、**1 预期 Fork 标识失败**（`test_publisher_github.py`: `'yuanbaoerer/ChatLens' != 'mofan6/Moect'`，上游测试保持未改）、**56 Windows 专属错误**（缺少 `ctypes.windll`/`WinDLL`）、**18 缺失可选依赖错误**（`playwright` 9、`pysilk` 4、`mcp` 3、`pyzipper` 2）。
  - **前端**：`npx tsc --noEmit` 通过；高负载并发运行 `npm test` 为 `Test Files 2 failed | 6 passed (8)`、`Tests 2 failed | 38 passed (40)`（`Duration 97.44s`，两项 5000ms 超时：`AnalyticsPage.test.tsx` 与 `SearchableSelect.test.tsx`）；单独重跑 `npx vitest run src/AnalyticsPage.test.tsx src/SearchableSelect.test.tsx` 为 `Test Files 2 passed (2)`、`Tests 17 passed (17)`（`Duration 27.78s`），8 个文件共 40 项测试全部通过；`npm run build` 通过（`28.87s`，输出 `ui-qce/assets/index-10GMEwEH.js`、`ui-qce/assets/index-CQqybPsP.css`、`ui-qce/annual/report.{js,css}`）。
  - **未运行项**：WSL/Linux 环境未执行 Windows 专属打包（PyInstaller/Inno Setup）、WebView2 交互、`MoectMCP.exe`、`ctypes.windll`/DPAPI、真实微信 4.x 及可选 `mcp`/`playwright`/`pysilk`/`pyzipper` 测试。

---

## 2026-12-12

### 平坦图片防误判与部分 AI 覆盖率标记（`fix/flat-media-and-ai-coverage` / PR #50，`7972d08`、`572ba1f`）
- **平坦图片亮度差校验**：`MediaDuplicateAnalyzer` 升级至 `v3`，新增 `_FrameFingerprint.flat_luma` 记录接近纯色/低对比度缩略图的平均亮度；当比对双方帧均为平坦画面且亮度差超过 `_MAX_FLAT_LUMA_DELTA`（`24`）时拒绝判定为近重复，并在 `flat_luma` 诊断项中计数。
- **部分 AI 分块降级标记**：`ReportComposer` 为 `summary` 与 `topics` 的 `partial_diagnostics` 补充 `partial_chunk_failures:` 前缀匹配，确保分块调用部分失败降级时在报告中显式标记为部分覆盖而非完整结果。
- **回归**：补充平坦图片拒绝与部分 AI 覆盖率回归测试；WSL Python 3.11 下通过 433 个 Analytics 测试（1 个 Windows 专属跳过）及 8 个 Moect WSL 基线测试；前端通过 8 个文件共 40 个 Vitest 测试，`tsc --noEmit` 与 Vite 构建通过。

### 媒体感知哈希与签名提取性能优化（`perf/media-phash-optimization` / PR #49，`c90df5e`、`1b73074`）
- **纯 Python + Pillow 性能路径优化**：使用对称折叠二维 DCT 与 `struct.unpack` 替代嵌套生成器计算 `_phash`（与原输出保持 0 比特差异）；`_to_gray32` 采用 `reducing_gap=3.0` 并按像素规模自适应调整缩放与灰度转换顺序；使用 256 项查找表及预乘 `RGBa`/`La` 32×32 `ImageChops` 加速透明底白底合成。
- **格式解码与动图采样剪枝**：预计算支持格式集合，JPEG 使用 `draft('L', (128, 128))`，非 TIFF 图像的 EXIF 旋转延后至 32×32 缩略图阶段执行，TIFF 先加载再读取方向；移除动图帧 `.copy()`，GIF 仅加载被采样帧并在满足条件时跳过非采样的全画布 `disposal=2` 帧。
- **回归**：补充 JPEG/TIFF EXIF 方向、`RGBA`/`LA`/`P` 白底合成及 GIF `disposal=2` 跳帧采样回归测试。

---

## 2026-12-11

### 阶段 C AI 弹性、可选语义向量检索与 CI 完整性门禁（`feat/stage-c-ai-embedding-resilience`）
- **AI 分块进度与部分失败降级**：`SummaryComposer` / `TopicComposer` 与 `ai_stages.py` 接入单调逐 chunk 进度回调；多 chunk 场景下单个 chunk 遭遇瞬态 `GenerationError` 时保留成功 chunk 结果并在 `coverage`/`diagnostics` 显式记录失败块数（全块失败、预算耗尽、配置错误与取消仍显式抛出）。
- **可选语义向量检索（Embedding）与 Provider 兼容增强**：新增 opt-in `OpenAICompatibleEmbeddingProvider`（支持 `openai-compatible` / `ollama-local`、外发前脱敏、批处理与 L2 归一化）；`AnalysisService.submit()` 新增 `override_analyzers` 供 `WorkflowService` 按需替换 `text.embedding.retrieval`（默认仍保持零联网本地哈希检索）；`ProviderSettingsStore` 与设置页补齐 `json_mode` 开关、预算上限、受限校验 `extra_headers` 及可选 Embedding 配置与连通探针。
- **Windows 验收门禁**：`scripts/windows_acceptance.py` 新增 `--require-complete` 并在 `.github/workflows/windows-acceptance.yml` 启用，禁止 CI 静默跳过必检项。
- **回归**：Analytics 增至 429 个测试（1 个 Windows 专属跳过）、Moect WSL 基线 8 个测试全绿；前端 Vitest 增至 40 个测试，`tsc --noEmit` 与 Vite 构建通过。

### 阶段 B 只读本地媒体解析、报告/导出体验与大群性能优化（`feat/stage-b-media-ux-perf`）
- **直连只读媒体解析**：`SqliteArchiveAdapter` 新增跨平台只读 `approved_root` 与本地已解码图片索引（零写入、不引入 Win32 解密模块），打通 `media.duplicates` 精确与近重复图片检测；加密 `.dat` 诚实标记为 `unsupported`，缺失标记为 `missing`。
- **大群性能与缓存上限**：报告媒体路径查找由 $O(M \times C)$ 降为单遍 $O(M)$ 索引；命中报告缓存不再重复扫描群列表；`AnalyticsBridge` 预览期释放锁避免阻塞轮询；`stage_cache` 新增 `total_bytes` 统计、64 MiB LRU 字节上限与 `chatlens_cache_stats` / `chatlens_cache_clear`；新增 `chatlens_media_preview` 服务端只读缩略图端点与非阻塞 PNG 体积估算 / 按需海报预览缓存。
- **报告可视化与导出设置增强**：报告页新增 24 小时/7 天活跃度分布图、可折叠“待复核：近重复与不确定项”及本机梗图缩略图加载；周/月周期支持“加载更早周期”分页；导出弹窗新增保留链接、自定义标题、额外脱敏词与按需“生成海报预览”；设置页新增确定性阶段缓存体积展示与两步清空。
- **回归**：Analytics 增至 407 个测试（1 个 Windows 专属跳过）、Moect WSL 基线 8 个测试全绿；前端 Vitest 增至 36 个测试，`tsc --noEmit` 与 Vite 构建通过。

### 阶段 A 核心正确性、隐私边界与前端稳健性加固（`fix/stage-a-hardening`）
- **分析核心与隐私**：报告缓存键纳入运行状态与阶段输出指纹且仅缓存终态结果；桌面端 Provider 接入按次隔离的调用/Token 预算，Jev 语义阶段补齐群成员名脱敏词表；修复 `redact=False` 且 `include_canonical_urls=False` 时的链接脱敏与导出文件 POSIX `0600` 权限；运行删除记录目录清理异常并在启动/定时清理中回收孤儿目录；JSONL 适配器对未知时区与非法时间戳输出显式诊断；语义检索超限时保留最近 `max_items` 条消息。
- **前端拆分与稳健性**：拆分 `AnalyticsPage.tsx` 为 `frontend/src/analytics/` 子模块并修正 `ChatlensReport.activity` 嵌套类型；状态轮询改用 `useVisibleInterval`，补充轮询/报告加载失败重试、后台运行与历史查看分离、终态单条运行删除、证据弹窗加载/空/报错状态、大群重复簇默认折叠与展开；加固 `ProviderSettings` / `RetentionSettings` / `ExportReportDialog` 保存并发锁、待清除密钥状态及可访问性。
- **回归**：Analytics 增至 394 个测试（1 个 Windows 专属跳过）、Moect WSL 基线 8 个测试全绿；前端新增 4 套组件测试增至 28 个测试，`tsc --noEmit` 与 Vite 构建通过。

## 2026-12-09

### 前端可见性轮询（`perf/frontend-polling`）
- 主窗口与发布中心的轮询改为仅在页面可见时运行，隐藏时停止、恢复可见立即刷新；提取可测试的 `useVisibleInterval`。
- Analytics 群列表/周期下拉选项使用 `useMemo`，运行轮询期间不再重复生成选项数组。
- 回归：可见轮询、隐藏暂停、恢复刷新、禁用状态；前端测试增至 10 个。

### 报告组合缓存（`perf/report-cache`）
- `WorkflowService` 增加有界报告缓存，按 run、snapshot 可用性、focus、quote/banter 文件版本与 `REPORT_VERSION` 复用已组合报告；导出预览/保存和重复打开报告不再重复组合。
- 报告缓存命中时刷新群名；引文、打趣、focus 变化及删除运行/关闭服务时失效；缺失快照的限制结果不缓存。
- 回归：缓存命中、引文变化失效、focus 变化失效；Analytics 全量测试通过。

### 导出隐私标识（`fix/export-privacy-identifiers`）
- 默认导出掩码 `group_id`/`group_name`；新增 `include_group_identity` 显式保留选项、排除项与分享警告。
- 主题标签中的 `u_<12hex>` 成员化名也按 `include_member_pseudonyms` 策略掩码，补齐 topics 导出路径。
- 导出文件名默认不再包含群名；导出 UI 增加“保留群名与群 ID”开关；回归覆盖默认掩码与显式保留。

### 桥接空 payload 校验（`fix/bridge-empty-payload`）
- `WorkflowActions.dispatch` 不再把 `[]`、`false`、`0` 等 falsy 非 Mapping 值当作空对象；统一返回 `WorkflowError("payload must be a mapping")`。
- 回归：空列表 payload 被拒绝，现有 action 行为不变；Analytics 全量测试通过。

### 发布中心弹窗焦点（`fix/publisher-modal-focus-trap`）
- 发布中心自定义确认/公告预览弹窗增加焦点陷阱：打开时进入弹窗、Tab 在弹窗内循环、关闭后回到原触发按钮。
- 保留显式 `autoFocus` 的安全操作按钮，不被首项聚焦覆盖。
- 新增 `useFocusTrap` 回归测试；前端测试增至 8 个。

### 选择器焦点细节（`fix/searchable-select-focus-details`）
- Enter/点击选中后焦点回到触发按钮；Tab 或焦点移出菜单时自动关闭。
- 过滤结果为空时忽略方向键，避免 `aria-activedescendant` 指向不存在的选项。
- 选项区域改为独立 `listbox`，搜索框不再嵌套在 listbox 内；前端回归测试增至 6 个。

### 选择器键盘操作、成员列表切换与群列表扫描（`fix/remaining-low-priority`）
- `SearchableSelect` 支持 ↑/↓、Home/End、Enter 选择与 `aria-activedescendant` 高亮；Escape 关闭并归还焦点。
- 抽取 `useGroupMembers`：群或时间范围变化时立即清空旧成员，避免 120ms 防抖期间继续显示/选择上一组昵称。
- SQLite 群列表不再为每个群执行 `COUNT(*)`；`message_count_hint` 返回 `null`，界面未消费该提示。
- 前端引入 Vitest + Testing Library，覆盖选择器键盘与成员切换清理；Windows acceptance 增加 `frontend-tests` 步骤。

### 报告 schema 版本与成员聚焦口径（`fix/report-schema-version`）
- `REPORT_VERSION` 从 `cl-12-v1` 升至 `cl-12-v2`，覆盖 `member_focus` 与 `clusters_truncated` 等新增字段；聚焦缓存随报告版本失效。
- `docs/chatlens/03-data-model.md` 补充成员聚焦指标定义：顶层 owner 去重、转发子证据归并、分母口径、两两/簇截断与证据样本保留规则。
- 回归：报告 composer 测试锁定 `cl-12-v2`、导出 `report_version` 与 `clusters_truncated` 字段。

### 模型目录截断计数（`fix/provider-catalog-truncation`）
- 兼容模型超过 200 个时，`filtered_out_count` 只统计真正不兼容的模型；新增 `compatible_count` 与 `models_truncated`。
- 设置页在目录被截断时显示“兼容模型共 N 个，仅显示前 200 个”，协议字段无法识别时的全量回退也会标注总数。
- 回归：新增 250 个兼容模型 + 1 个不兼容模型的目录用例，校验返回上限、兼容计数、过滤计数与截断标志；Analytics 全量测试与前端构建通过。

### 分析流程性能缓存（`fix/analytics-cache-performance`）
- 成员聚焦结果写入运行工作区缓存，按 snapshot、focus 列表与 `REPORT_VERSION` 校验；重启后打开聚焦报告不再为计算聚焦而重建整份 snapshot。
- 成员列表增加默认 15 秒、有界 TTL 缓存，按群与时间范围复用，吸收 GUI 的重复请求；适配器直接支持列出成员时不再先扫描整份群列表。
- 回归：成员列表缓存命中/过期/禁用、聚焦缓存重启复用、focus 变更失效与清空删除均有测试；Analytics 全量测试与 8 个 Moect baseline tests 通过。

### 成员聚焦导出完整性（`fix/member-focus-export-truncation`）
- HTML 导出渲染全部聚焦成员（最多 50 名），不再静默截断到 20 名。
- 两两重合被跳过或截断、关联重复簇被截断时，HTML 导出与界面显式标注；报告新增 `clusters_truncated`。
- 回归：新增 21 名成员导出与 21 个关联簇截断用例；Analytics 377 tests OK（1 skip），前端 `tsc --noEmit` 与 Vite build 通过。

### 成员聚焦修正转发子消息重复归因（`fix/member-focus-forwarded-evidence`）
- 转发包内的文本/图片/链接/队形短句重复现在归因到顶层 `chatrecord` 发送者，并按顶层消息去重；同一转发包内的重复子项不再重复计数。
- 证据样本保留原始子消息 ID，成员重复率、两两重合与关联簇的 selected 计数统一按顶层 owner 计算。
- 回归：新增合成 `chatrecord` 与嵌套转发用例；Analytics 375 tests OK（1 skip），8 个 Moect baseline tests OK。

---

## 2026-12-08

### 群活跃排序、成员重复度聚焦与 OpenCode 目录过滤（`64cf4b9`）
- **群聊与成员发现**：群列表按微信最近活跃时间倒序并提供可搜索下拉；新增 `chatlens_group_members`，按时间范围返回本机成员昵称、消息数与稳定化名，供本机选择。
- **指定成员重复度聚焦（全群对照）**：无需重跑分析即可选择最多 50 位成员，输出各自复读率、复读来源拆分（他人/内部/自复读）、队形短句、两两撞车重合与关联重复簇；报告与导出继续使用 `u_*` 化名，真实昵称仅用于本机界面。选中超过 10 位时省略两两重合、超过 30 组时截断，并在界面标注。
- **导出与降级**：HTML 导出新增成员聚焦章节（JSON 原本已包含，PNG 保持摘要海报）；模型目录无法识别 `api`/`type` 协议字段时回退展示全部目录模型并提示，而不是返回空列表；成员聚焦所需的快照重建失败时在报告 `limitations` 中显式标注。
- **OpenCode 配置**：OpenCode Go Jev 端点更新为 `https://opencode.ai/inference/go/systemone/v1/systemone`，404 提示同步为 generation 新端点；模型列表按 `chat-completions` / `systemone` 协议过滤。
- **协作规则**：`AGENTS.md` 补充 Fork 分支策略与三层文件隔离。
- 本地验证：Analytics 全量 unittest（Windows 3.11 venv）与前端 `tsc --noEmit`/Vite 构建通过；原生 Windows WebView2、真实微信与实时供应商联调仍待人工验收。

---

## 2026-12-07

### 上游同步与 OpenCode Go 配置优化（`1f53a13`）
- **同步 Moect `1.4.0`**（`sync/upstream-1.4.0` @ `7fe8b00`，合并 `upstream/main` @ `6c658e0`）：吸收会话预览时间带入导出弹窗、磨砂弹窗复用、朋友圈/收藏/表情包去重读取优化与启动组件报错提示等上游改进，完整保留 Fork 发行隔离（空 `ui/online-config.json`、`Moect ChatLens` 安装标识）与 `_chatlens` 桥接。
- **OpenCode Go 默认配置与连接体验修复**（`fix/opencode-go-provider-ux` @ `5d2b4e7`）：
  - 更新 `OPENCODE_GO_GENERATION_ENDPOINT` 为 `https://opencode.ai/inference/go/openai/v1/chat/completions`，支持 `/inference/go`、`/zen/go/v1`、`/v1` 等常见短路径自动补全。
  - 为各预设提供独立默认模型（`opencode-go` 默认 `glm-5`、`opencode-zen` 默认 `qwen3-coder`）与推荐列表 `suggested_models`，切换预设时自动刷新默认模型。
  - 为 `opencode-*` 预设新增可配置 `session_id`（默认 `ses_chatlens_<16hex>`，作为 `x-opencode-session` 请求头发送）。
  - 新增桌面端“拉取模型”（`chatlens_providers_models`，支持 `/openai/v1/models` 404 自动回退 `/v1/models`）与草稿“测试连接”（`chatlens_providers_test`，附带 HTTP 401/403/404 排查建议），接入 `PillDropdown frosted` 推荐与实时模型下拉。

---

## 2026-12-06

### CL-19：桌面 AI 配置打通、`chatrecord` 整包判重、有据打趣、PNG 海报与 UI 风格统一（`c5a233e`）
- **桌面端 Jev / LLM 模型配置链路**：新增 `analytics/provider_config.py` 与设置页配置组件 `ProviderSettings.tsx`；API Key 在 Windows 使用 current-user DPAPI 加密持久化，非 Windows 宿主仅保留内存态；分析预览页支持逐项勾选与外发范围确认。
- **`chatrecord` 合并转发整包判重**：分析器升级至 v2 签名逻辑，将未截断的合并转发记录按有序规范化子消息摘要整包去重，并防止含图转发包在文本与媒体维度重复累计次数，精准归属群内转发发送者。
- **火星群友榜与 4 风格有据打趣**：支持 `温和调侃`、`火星救援播报`、`群聊颁奖词`、`鲁迅文风` 四种打趣生成与本地缓存重写，严格校验统计数字事实与化名边界。
- **本地 `1080px` PNG 总结海报导出**：使用 Pillow 与 `HarmonyOS Sans SC` 离线生成长图海报，跟随主题模式与 8 种强调色，默认对导出用户名进行 `member_#N` 脱敏。
- **Moect 二开客户端 UI 对齐**：统一使用 `PillDropdown`、`SelectionCheckbox`、`Switch`、`DialogContent frosted`、`toast` 与语义样式。

---

## 早期演进（CL-00 ~ CL-18，PR #26 ~ #32）

- 完成 Phase 0 上游源码与覆盖度审计、只读 SQLite / JSONL 数据适配器与不可变快照模型。
- 实现图片 / GIF / 表情 / 文本 / 链接多维重复检测、语义聚类与 Jev / LLM Provider 隔离适配与评估框架。
- 完成 Fork 独立打包与发行身份隔离（PR #26）、桌面端分析页与桥接接入（PR #28）、引用摘录与周期选择器（PR #29）、数据保留策略与导出交互（PR #30）、定时清理配置（PR #31）以及 Review 安全加固（PR #32）。

---

关于上游 Moect 自身版本历史，请参阅 [CHANGELOG.md](CHANGELOG.md)。
