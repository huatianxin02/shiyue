# 拾页 · Shiyue

本地文件资料库与 Agent 知识接口。为文件建立正文索引、9 级分类、书页阅读与可核对的原文引用；原件可就地保留，也可校验后托管复制。**MIT 开源，默认离线运行。**

An offline-first personal file library for macOS (with companion Android LAN reader source), featuring hierarchical collections, Chinese full-text and optional local hybrid semantic search, EPUB/document reading, verifiable citations, backups, and local Agent/MCP interfaces. The source is licensed under MIT; bundled dependencies retain their own licenses.

## 平台与范围

| 部分 | 状态 |
|---|---|
| macOS 1.11.0 | Apple Silicon；部署目标 macOS 13+；原生 Swift 助手（`MediaProbe`、`DocumentProbe`、`EventWatch`、`VectorSearch`、`LanQR`） |
| Agent 接入包 1.4.0 | 支持拾页 1.9.x–1.11.x、能力检查、混合检索模式与游标翻页 |
| Android 1.5.0 | 开放完整无 Gradle 源码（局域网按需阅读、阅读进度与批注同步、离线缓存、上传传回）；公开仓库不含预编译 APK 或个人证书，构建前需填入本机证书 |
| Windows / Linux 桌面 | 未提供安装包；不要将 Python 核心测试当作跨平台桌面支持 |

## 能做什么

- **导入与 9 级分类**：拖入文件或文件夹，或扫描磁盘候选勾选入库；最多 9 级分类，支持侧栏拖动排序、移动分支、分类规则预览与批次撤销、显式指定优先版本。
- **全文检索与本地混合语义检索（1.11.0）**：
  - 默认内置中文分词 + 字符匹配双路检索，零外部依赖即可离线使用。
  - 可在「AI 知识库 → 本地语义检索」按需启用本机 LM Studio（仅限 `127.0.0.1` / `localhost`）512 维 `int8` 量化向量检索，通过原生 Swift `Accelerate` 助手（`bin/VectorSearch`）按权限前置过滤打分并与词面结果做加权 RRF 融合；服务离线或超时自动回退词面检索。
  - 知识检索支持 `mode`（`auto` / `hybrid` / `lexical`）与 `cursor` 翻页。
- **数据库瘦身与双通道任务队列（1.11.0）**：
  - `passage_terms` 无内容 FTS5（经 `passage_seq` 关联）、`extractions.chunks_z` zlib 压缩正文与历史任务裁剪；资料健康页提供「压缩并瘦身数据库」维护入口。
  - 交互任务与低优后台任务（如语义向量构建）分通道调度，互不阻塞导入与加锁。
- **书页阅读与 EPUB 书架**：内置纸白 / 羊皮纸 / 夜读三种主题，支持 EPUB 2/3 分章阅读、书架封面缓存、书内逐处查找、版本绑定划线批注、可选本机 LM Studio 章节总结，以及 PDF/图片/HTML/Office 文档预览与本地 OCR。
- **局域网跨端共享**：在「设置 → 局域网共享」按设备精细授权分类、单文件与类型，与 Android 1.5.0 客户端完成扫码/六位码配对、流式阅读、阅读记录同步、离线缓存与文件上传。
- **版本化引用与数据保管**：固定提取版本的不可变引文（`shiyue://files/.../passages/...`），重建索引后旧引文不漂移；支持目录变化监听、一致性备份、含外部原件的增量备份（支持显式勾选跳过离线外部原件）与独立目录恢复。
- **Agent 接入**：提供幂等入库 CLI 与明确回执，以及只读 stdio MCP（`search_library`、`read_document`、`read_passage`、`search_reading_notes`、`library_info`）。

「设置」集中资料维护、分类规则、后台任务、局域网共享与 AI 接入。可选的 Agent 协作页面与内嵌藏页接口依赖另行安装的配套组件；普通资料管理、书页阅读、局域网共享、本地语义检索、MCP 和独立入库 CLI 均不依赖它们。

## 使用安装包

1. 下载本版 `shiyue-1.11.0-macos-arm64.zip`，按发布目录中的 `SHA256SUMS` 核对校验值。
2. 解压，把实际的 `拾页资料库.app` 复制到「应用程序」后打开。
3. 添加少量资料试用：默认「就地索引」保留原位置；需要库内副本时选择「托管复制」。
4. 在「设置 → 保管与迁移」确认数据目录并安排备份。

社区构建使用临时签名，尚无 Apple Developer ID 签名或公证，macOS 可能要求用户自行确认来源。无需关闭 Gatekeeper 或系统完整性保护。应用包含固定 Python 3.13.18 与解析组件，使用成品无需安装 Python、Node 或模型。

## 从源码构建

需要 Apple Silicon Mac、Xcode Command Line Tools 和 Python 3.12+。首次构建会下载 `runtime-lock.json` 指定的 Python 归档并验证 SHA-256；其余运行依赖已经按哈希固定在 `vendor/` 中。运行时最低 Python 要求为 3.10，应用内置 3.13.18。

```sh
bash build-app.sh
open '拾页资料库.app'
```

构建从 Swift 源码编译全部五个本机助手（`MediaProbe`、`DocumentProbe`、`EventWatch`、`VectorSearch`、`LanQR`），再组装全新的 App；原有构建保留到 `backups/builds/`。图标成品随源码提供，日常构建不需要 Chrome。

开发验证需要 Node 22+：

```sh
npm ci
npm test
SHIYUE_TEST_APP="$PWD/拾页资料库.app" \
  '拾页资料库.app/Contents/Resources/python/bin/python3' -B -m unittest discover -s tests -v
'拾页资料库.app/Contents/Resources/python/bin/python3' -B \
  agent-kit/shiyue_agent.py --app "$PWD/拾页资料库.app" self-test
python3 tools/public_release.py --check
```

公开分享使用工具生成的干净源码包和 App 包。**不要直接压缩正在使用的开发目录或个人资料库。** 详见 [开发与发布](docs/DEVELOPMENT.md)。Android 客户端构建见 [android/README.md](android/README.md)。

## Agent 与数据保管

把 [Agent 操作规范](agent-kit/AGENTS.md) 交给 Agent，或从 [任务前缀](agent-kit/给Agent的任务开头.txt) 开始。HTTP/CLI 入库需要应用运行；只读 MCP 可以直接读取已建索引。调用方式与权限边界见 [Agent 接入](docs/AGENT.md)。

默认个人库是 `~/Library/Application Support/拾页资料库`。应用旁的 `data/`、环境变量 `SHIYE_DATA` 或已选择的恢复库可能覆盖默认位置，以「设置 → 保管与迁移」为准。

就地索引不是备份；同一磁盘上的托管副本也不是独立灾备。完整备份与资料包的覆盖范围不同，恢复会建立独立库。详见 [使用与迁移](docs/GUIDE.md)。

## 已知限制与安全边界

- 本地语义检索与章节总结为可选能力，仅允许连接本机回环地址（`127.0.0.1` / `localhost`）的 LM Studio 服务，不访问外网；未启用或服务离线时自动回退词面检索。
- 单次知识搜索最多返回 20 份候选，可通过 `next_cursor` 向后翻页；未命中不表示磁盘上不存在。
- 复杂文件在独立解析进程中运行，35 秒超时；最多索引 200 万字符，超限保留原件和明确状态。
- 扫描最多 5 万候选、25 万目录项或 5 分钟，默认跳过隐藏/系统/缓存/应用包和符号链接。
- 本机 HTTP 管理会话是所有者权限（`X-Vault-Token`）；MCP profile 是应用级前置过滤规则，不能隔离同一系统账户下的恶意程序。
- 拾页核心不上传文件。外部 AI 客户端或可选协作执行者可能把取到的内容发给其模型服务。
- 备份、托管对象与普通索引不额外加密；磁盘加密、账户权限和备份介质由使用者管理。

## 参与与许可

[更新记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全说明](SECURITY.md) · [发行审查](docs/RELEASE-AUDIT.md)

本项目代码与自制图标采用 [MIT](LICENSE)。第三方组件及其许可证见 [第三方声明](THIRD_PARTY_NOTICES.md)；素材、资料库文件不会因被导入而自动获得项目的开源许可。
