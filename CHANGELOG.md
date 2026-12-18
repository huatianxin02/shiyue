# 更新记录

## 1.11.0 — 2026-12-19

### 存储瘦身与双通道任务队列
- 新增 `passage_seq` 整型映射表并将 `passage_terms` 升级为 `content='', contentless_delete=1` 无内容分词 FTS5，保留 `passages` 原 11 列不变；升级前自动执行 `sqlite3.backup()` 快照并支持幂等迁移。
- 为 `extractions` 新增 `chunks_z`（zlib 压缩正文列），为 `objects.chunks_json` 引入轻量预览机制并统一所有读取入口；新增 `compact_db` 维护任务（`POST /api/maintenance/compact` 与资料健康页入口），可裁剪旧任务、压缩存量提取正文并执行 `VACUUM`。
- `jobs` 任务表扩展 `lane` / `priority` / `cursor` 字段，引入独立的低优 `background` 后台工作线程与独立暂停控制（`bg_paused`），避免长耗时 AI 后台任务阻塞导入或原件加锁。

### 本地混合语义检索
- 新增 `embedding_models` 与 `passage_vectors`（MRL 512 维 + L2 归一化 + `int8` 对称量化），外键绑定 `(passage_seq, extraction_id)` 防止引文漂移；原件加锁与清理链路同步清除向量与序号。
- 新增原生 Swift `Accelerate` 向量打分助手 `native/VectorSearch.swift`（`bin/VectorSearch`），支持常驻 `--daemon`（按 `PRAGMA data_version` 自动清零重载）与只读 `--oneshot` 双模式。
- `Knowledge.search()` 升级为前置权限过滤 + `exact` / `word` / `semantic` 三路加权 RRF 融合，支持 `mode`（`auto` / `hybrid` / `lexical`）与 `cursor` 翻页；仅允许本机回环地址（`127.0.0.1` / `localhost`），服务离线自动降级词面检索并启用 15 秒冷却熔断。
- 新增 `GET /api/knowledge/semantic/status`、`POST /api/knowledge/semantic/config`、`POST /api/knowledge/semantic/build` 路由（受 `X-Vault-Token` 保护）与 AI 知识库设置界面；Agent 接入包升级至 1.4.0，支持 1.9.x–1.11.x。

### 跨端阅读、EPUB 书架与局域网共享（合入 1.10.1–1.10.12）
- 书页阅读与 EPUB 书架：支持纸白 / 羊皮纸 / 夜读主题、EPUB 2/3 分章阅读与封面持久缓存、书内逐处查找、版本绑定划线批注、可选本机 LM Studio 章节总结，以及只读 MCP `search_reading_notes`。
- 局域网跨端共享与 Android 1.5.0 源码开源：桌面端按设备精细授权分类、单文件与类型，支持扫码/六位码配对（`native/LanQR.swift`）、按需流式阅读、阅读记录同步、离线缓存与文件上传；同步开源 Android 1.5.0 无 Gradle 源码（不含预编译 APK 与个人证书）。
- 备份与兼容性增强：增量备份支持显式勾选跳过离线外部原件；支持原件加锁接口兼容与旧 `v1` 快照无损恢复；消除 Python 3.13 导入 `jieba` 时的 `SyntaxWarning`；更新应用图标。

## 1.10.0 — 2026-11-15

- 准备 MIT 开源社区发行：公开源码与个人开发资料分离，增加显式白名单打包、隐私检查、校验清单与组件清单。
- PDF 组件固定升级为 pypdf 7.1.0；复杂文档在独立进程解析，具备 35 秒时限、资源约束与退出取消。
- 媒体凭证移出 URL，使用仅限媒体 GET/HEAD 的独立 HttpOnly 会话；管理 API 继续只接受请求头凭证。
- 补充跨站请求与不完整 JSON 防护；拒绝带 DTD/实体的 Office XML。
- 从源码编译所有本机助手，重新组装干净 App，并记录源码指纹；避免依赖开发机已有的二进制。
- Agent 接入包 1.3.0 支持 1.9.x / 1.10.x；说明改为可移植路径。
- Android 构建去掉固定正式签名口令，默认明确生成 debug 构建。
- 增加原生“设置…”菜单与快捷键；保留现有资料、分类、固定引用和备份格式。
- 修复托管视频对象没有扩展名导致封面和时长读取失败；使用库内临时硬链接，不复制大视频、不修改原件。

## 1.9.1

侧栏管理入口集中到“设置”；管理页可返回设置，保留资料搜索与选择状态。

## 1.9.0

服务端分类/标签筛选、显式优先版本关系、入库规则预览和批次撤销、便携 Agent 自检。

## 1.8.0–1.8.1

分类最多 9 级，支持分支移动、拖动排序、完整路径与子分类范围。

## 1.4.0–1.7.0

版本化段落引用、中文检索、只读 MCP、变化监听、独立恢复与增量备份、磁盘候选扫描和 Agent 幂等入库。
