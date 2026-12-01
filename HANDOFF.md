# 项目交接

更新于 2026-12-01 · 工业手册问答系统 · Antigravity

## 接手时先看这里

- 本机仓库：`D:\基于Lightrag的工业手册问答系统\ira-iteration-1`。父目录下的其他检出各有自己的分支和改动。
- 当前基线：`dev/iteration-1`。`2026-11-27` 已完成历史工作区按功能边界本地拆分提交（基线 `c895778b`）；`2026-11-30` 已完成**阶段 1** 两项低风险补丁及交接提交（`2b735498`、`0b115b8d`、`5889b465`），以及**阶段 2** MinerU 接入与代际策略冻结代码及交接提交（`6cd78e3b`、`7b6cab51`）；`2026-12-01` 已完成**空知识库首批启动**实现与交接提交（`e959e108`、`29a6c2b3`）及**阶段 2 稀疏检索入库/Dense-RRF 衔接修复与隔离对照收尾**代码提交（`55a3cb1f`）与本交接提交，**均未推送远程、未运行生产迁移，容器与存量索引保持现状**。
- 先读 [AGENTS.md](AGENTS.md) 和 [README.md](README.md)，再按当前任务查看相关差异。多个编码助手轮换时，由接手的助手更新本文件，同一时间只安排一个助手编辑这份工作区。

```powershell
git branch --show-current
git rev-parse --short HEAD
git status --short --branch --untracked-files=all
git diff HEAD --stat
```

## 2026-12-01 进展 · 阶段 2 稀疏检索入库/Dense-RRF 衔接修复与隔离对照收尾

- **阶段 2 收尾本地代码提交**（基于 `dev/iteration-1@29a6c2b3c695a576a5c2b68871dbc330271f1e73`，零 Alembic 迁移、零推送、零生产迁移、零容器/索引改动，不启动阶段 3）：
  - 完整 SHA：`55a3cb1ff02121f5de184d367fdd58b0930b1e85`（短 SHA `55a3cb1f`） · `fix(rag): fix candidate sparse bootstrap ingestion, dense-to-RRF bridging, and retrieval trace fields`（**5 文件**，+795/-7：[lightrag_service.py](src/industrial_rag/lightrag_service.py)、[retrieval_trace.py](src/industrial_rag/retrieval_trace.py)、[admin_diagnostics.py](src/industrial_rag/routers/admin_diagnostics.py)、[incremental_update_service.py](src/industrial_rag/services/incremental_update_service.py)、[test_stage2_bootstrap_sparse_and_trace.py](tests/test_stage2_bootstrap_sparse_and_trace.py)）。
- **核心修复范围**：
  1. **候选开启稀疏检索的入库初始化隔离**：[incremental_update_service.py](src/industrial_rag/services/incremental_update_service.py) `_ingest_document()` 完成代际配置校验后，仅向入库 `LightRAGService.initialize()` 传入 `replace(settings, sparse_retrieval_enabled=False)` 临时副本，保持候选冻结策略、`declared_strategy_hash`、`lexical_index.json` 与查询侧严格校验契约不变。
  2. **Dense 到 RRF 候选衔接（关闭剩余 P1）**：[lightrag_service.py](src/industrial_rag/lightrag_service.py) 新增 `_dense_candidates_for_rrf(dense_payload, registry)`，在 `LightRAGService.query()` 的 `dense_retriever` 适配边界传递经候选代际 `ChunkRegistry.record_for_chunk(...)` 核验的规范 `child_chunk_id` 与 `score`，完整保留 RRF 公式、单次去重与对未注册子块抛出 `UnresolvedChunkIdError` 的拒绝行为。
  3. **检索诊断 Trace 字段透传**：[retrieval_trace.py](src/industrial_rag/retrieval_trace.py)（`RetrievalTraceItem`）与 [admin_diagnostics.py](src/industrial_rag/routers/admin_diagnostics.py)（`RetrievalResultResponse`）透传 `dense_rank`、`dense_score`、`sparse_rank`、`sparse_score`、`rrf_rank`、`rrf_score`、`selected`、`rejected_reason`。
  4. **回归测试**：新增 [test_stage2_bootstrap_sparse_and_trace.py](tests/test_stage2_bootstrap_sparse_and_trace.py)，覆盖真实 `LightRAGService.initialize()`/`query()` 下的 `sparse=true` 入库与查询、Dense-only / 双路命中去重与双路排名透传、`UnresolvedChunkIdError` 拒绝、缺失/错配 `lexical_index.json` 拒绝及 `sparse=false` Bootstrap 回归。
- **隔离 SQLite + 真实 Qdrant 配对对照、隔离发布与重启恢复证据**（沿用已归档结果，本轮收尾未重建隔离服务）：
  - **隔离配置与审计**：同最终本地回环模型替身（非负词袋特征哈希编码 + 严格基于检索上下文与 `evidence_id` 的回答，源码 SHA-256 `56019e936838ab877d27c8357fd3fa72b740c116d50e745593e66cb36d3612fa`）、独立 SQLite（Alembic `i3c4d5e6f7a8`）、`qdrant/qdrant:v1.13.6`、PyMuPDF、`VECTOR_BACKEND=nano` 冷启动、全局 `QA_SPARSE_RETRIEVAL_ENABLED=false`、`Settings.from_env()` 一致性校验通过；两份原 PDF、`pymupdf_v1` / `pymupdf-v1` / `0.1.0`、原批准 G1 套件 `iteration1-pump-manuals-v1`（`suite_sha256=e835c2d3e0e6bb01a5eafdc33c3396fd078daefd38be801ba372870369ae0410`）。各隔离进程审计：`dotenv_open_blocked=0`、`non_loopback_connect_blocked=0`、`non_loopback_dns_blocked=0`。
  - **Arm A（`sparse=false` 对照组，`kb_id=5fde322ef32740e4a4a38db7693e1f82`、`generation_id=f94cedafc75f49ebae9d5ad4cee7098b`）**：冻结 `sparse=false` 且词法索引哈希匹配，`458` 子块 / `0` 跨页 / `18/18` 引用绑定，Promote 前查询 `503 INDEX_NOT_READY`，G1 `ADMITTED + PASSED (passed=true)`，正例 **`15/18`**（`P10`/`P13`/`P18` 失败），负例 **`2/2`**（`negative_unsupported_answer_rate=0.0`），`p1_dense_in_trace_summary.questions_with_dense_rank_in_initial=0/20`（纯 Dense 路径），未 Promote。
  - **Arm B（`sparse=true` 候选组，`kb_id=95dff3e9b4b148f0bcde338823a0d779`、`generation_id=af2cb1f2a97749009fc276b55d82ea01`）**：冻结 `sparse=true` 且词法索引哈希匹配，`458` 子块 / `0` 跨页 / `18/18` 引用绑定，Promote 前查询 `503 INDEX_NOT_READY`，G1 `ADMITTED + PASSED (passed=true)`，正例 **`18/18`**（相对 Arm A 配对提升 **`15/18 → 18/18`**，`P10`/`P13`/`P18` 由失败转为通过，0 回退），负例 **`2/2`**（`negative_unsupported_answer_rate=0.0`）；全部 `20/20` 题 `initial_results` 均含 `dense_rank`（共 `260` 项；18 道正例中预期 `child_chunk_id` 在初始追踪内 `dense_rank` 14/18、`sparse_rank` 18/18、双路命中 14/18）。
  - **隔离 Promote 与重启恢复**：仅在 Arm B 达到 `ADMITTED + PASSED + passed=true` 后执行隔离 Promote，发布后查询返回 `200`（`generation_id=af2cb1f2a97749009fc276b55d82ea01`）；以 `VECTOR_BACKEND=nano`、`QA_SPARSE_RETRIEVAL_ENABLED=false` 冷启动重启隔离 API 后，`/ready` 为 `ready`（`qdrant: n/a`），正例查询返回 `200` 仍命中同代际 `af2cb1f2a97749009fc276b55d82ea01`（`retrieval_source_set=["rrf"]`、`dense_rank_items_count=13`、`sparse_rank_items_count=13`，Top 1 同含 `dense_rank=1`/`sparse_rank=1`/`rrf_rank=1`），负例查询返回 `200`、`status="insufficient_evidence"`、`citations=[]`。隔离容器、卷、端口与 `C:\ira_boot_iso` 已清理归零。
  - **归档证据路径**：
    - 配对对照与清理核验总证：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/scratch/stage2_sqlite_qdrant_dense_rrf_paired_compare_evidence.json`
    - G1 原始逐题输出：`.../scratch/arm_a_sparse_false_c4fa6e4cb1d045c0a040dd85f16ae393.jsonl`、`.../scratch/arm_b_sparse_true_7d4fa754ceb248629dee243c189af944.jsonl`
    - 历史隔离 `18/18` 联调参考记录：`.../scratch/stage2_sqlite_qdrant_sparse_fix_compare_evidence.json`
- **全量与定向测试覆盖边界（严格分列，不合并报告）**：
  - **定向回归与静态检查**（Antigravity 与 Codex 独立复验均通过）：`pytest` 定向 7 个相关测试文件 **36 passed**；全库 Ruff（`ruff check`）与 `git diff --check` 通过。
  - **Codex 全量离线首轮**：**`1726 passed / 25 skipped / 5 failed`**。
  - **首轮 5 项失败拆分处置**：
    - 其中 **3 项**以非真实配置占位值及本地连接失败模拟定向复跑后通过；
    - 另有 **2 项**需要打开 `.env*`，受当前隔离约束（禁止读取 `.env*`）标注为**未完成验证**。
- **验证边界与当前状态**：
  - 隔离联调使用本地模型替身、独立 SQLite 与临时 Qdrant，模型替身通过仅证明隔离联调链路，不代表真实在线模型生成质量；真实 PostgreSQL、双会话锁语义、真实在线模型/MinerU 端到端及上述 2 项需 `.env*` 的用例仍待后续授权窗口验证。
  - 当前停在阶段 2 本地提交边界，保持 `.env*`、存量环境与部署状态原样，**未推送远程、未启动阶段 3**。

## 2026-12-01 进展 · 空知识库首批启动实现、审校修复与本地提交

- **空知识库首批启动本地代码提交**（基于 `dev/iteration-1@7b6cab51`，零 Alembic 迁移、复用现有数据模型字段；零推送、零生产迁移、零容器/索引改动，暂不启动阶段 3）：
  - `e959e108f2162981cb7109de7c4a76633dfee092`（短 SHA `e959e108`） · `feat(rag): bootstrap empty knowledge bases`（**16 文件**：15 个已跟踪文件修改、1 个新增测试文件 [test_stage2_empty_kb_bootstrap.py](tests/test_stage2_empty_kb_bootstrap.py)，+3385/-507）。
- **公开 HTTP 首批启动流程**：
  - 管理员在空库（`active_generation_id=None`）通过 `POST /documents?stage_only=true` 暂存首批多份文档（保持 `is_active=False`），并可按需删除暂存文档；
  - 通过 `POST /generations/bootstrap` 在 KB 写租约保护下一次接单创建首批候选：即使请求省略 `candidate_config`，也冻结有效策略与完整 `document_bindings`，并将 bootstrap 标记纳入 `v2` `input_digest`（兼容历史 `None`/`v1`/`v2` 快照）；执行期以按文档 attempt 产物注册机制完成多文档解析与构建，生成首候选；
  - `Promote` 前 `POST /query` 返回 `503`（空库不对外泄露未发布内容）；随后严格按原始 `G1` 准入与阈值执行 `POST /validate` → `POST /promote` 批量激活清单文档 → `POST /query` 返回 `200`。
- **审校三项修复点**：
  1. **普通 `UpdateJob` `resume_job` 与 bootstrap 共用 KB 写租约**：拿到租约后刷新作业与候选状态，在同一租约内完成竞争检查与恢复状态提交，释放租约后再进入执行；使用双独立数据库会话验证「旧普通作业 resume × 新 bootstrap」两种接单顺序，均确认被拒绝方返回 `409`，原作业状态、`retry_count`、候选关联及候选状态均保持原值，同时保留旧 bootstrap resume 用例。
  2. **收回新增首批 `ready` 拦截范围，保留存量活跃库既有语义**：将新引入的 `ready` 候选拦截严格限定于空库首批启动路径；补测活跃库存在普通 `ready` 候选时重复上传同一 PDF 仍返回 `no_change`，并核对普通 `reindex` 与 `LifecycleTask` 路径；同时继续保留空库存在暂存批次或首批 `ready` 候选时，普通上传在 SHA-256 查重之前门禁返回 `409 knowledge_base_busy` 的原断言。
  3. **`G1` 清单比对仅归一化顺序**：移除隐式 `str()`/`int()` 转换，严格校验原始字段键集合与字段类型（拒绝 `bool` 与浮点数版本如 `1.9`），按原值排序后精确比对并保留重复项。
- **验收结果（纯本地离线）**：
  - **Antigravity 定向回归**（Windows 默认临时目录，10 个测试文件）：**158 passed**；
  - **Antigravity 全量离线回归**（`pytest -q --basetemp=C:\pt_s2b`，已清理临时目录）：**1726 passed / 25 skipped**（0 failed）；
  - **Codex 独立复验**：**14 passed**，Ruff（`ruff check src tests`）与 `git diff --check` 通过。
- **离线替身与仍待验证项**：
  - 本轮离线测试使用本地替身与测试夹具：`sqlite+aiosqlite`、`_OfflineQdrant`、`_OfflineLightRAG`、`_OfflineFrozenQueryRuntime` 与 `ASGITransport`；
  - 仍待在后续隔离联调窗口验证的真实链路：**真实 PostgreSQL、真实 Qdrant、服务重启恢复，以及在线模型链路**。
- **当前状态**：停在本地提交边界，未推送远程、未执行生产迁移、未改动容器或存量索引，暂不启动阶段 3。

## 2026-11-30 进展 · 阶段 2 MinerU 接入与代际策略冻结验收及本地提交

- **阶段 2 本地代码提交**（基于 `dev/iteration-1@5889b465`，零推送、零生产迁移、零容器/索引改动，暂不启动阶段 3）：
  - `6cd78e3b` · `feat(rag): integrate MinerU ingestion and generation safeguards`（**39 文件**：33 个已跟踪文件修改、6 个新增文件，+8205/-561）。
  - **Alembic 迁移 revision**：`i3c4d5e6f7a8`（[i3c4d5e6f7a8_stage2_generation_config_and_provenance.py](migrations/versions/i3c4d5e6f7a8_stage2_generation_config_and_provenance.py)，仅入库待后续发布窗口执行，本轮未运行生产迁移）。
  - **核心实现范围**：
    1. **统一 MinerU 解析核心与失败/取消/超时契约**（[mineru_parse_core.py](src/industrial_rag/services/mineru_parse_core.py)、[mineru_client.py](src/industrial_rag/mineru_client.py)、[parse_service.py](src/industrial_rag/services/parse_service.py)）：普通入库与 `UpdateJob` 共用 `parse_pdf_with_policy`、`ParsePolicy`、`structured_content.json` 优先与物理总页数/未知页防御；`download_result` 将响应头等待、慢流读取、外层任务取消回收与 `.part` 清理纳入统一 `effective_deadline` / `cancel_event` / `MinerULocalIOError` 边界，并用短前缀临时目录与长路径策略兼容 Windows 260 字符限制（含 [qdrant_graph_reader.py](src/industrial_rag/qdrant_graph_reader.py) GraphML 落盘修复）。
    2. **代际策略冻结与 `v1`/`v2` 全链路一致性**（[generation_config.py](src/industrial_rag/services/generation_config.py)、[generation_artifacts.py](src/industrial_rag/services/generation_artifacts.py)、[generation_fingerprint_service.py](src/industrial_rag/services/generation_fingerprint_service.py)、[update_job_snapshot.py](src/industrial_rag/services/update_job_snapshot.py)、[kb_runtime_settings.py](src/industrial_rag/kb_runtime_settings.py)、[incremental_update_service.py](src/industrial_rag/services/incremental_update_service.py)）：冻结入队 `strategy_config_snapshot` 与 `declared_strategy_hash` 并执行 DB/Manifest 双侧核验；阻止增量候选跨不同 embedding 模型/维度继承向量（提示使用 `reindex` 重建）；`v1` 作业及 legacy 代际通过入队配置、`industrial_rag_index.json`（含 `OSError`/`UnicodeDecodeError`/`JSONDecodeError` 严格 409 防护）与 `embedding_config_hash` 保持构建、Validate 与正式查询一致；保留 `reparse` 活跃文档延迟发布与 `IndexService` 激活前门禁（[index_service.py](src/industrial_rag/services/index_service.py)）。
    3. **管理路由、并发取消与应急回滚证据绑定**（[documents.py](src/industrial_rag/routers/documents.py)、[generations.py](src/industrial_rag/routers/generations.py)、[schemas.py](src/industrial_rag/routers/schemas.py)、[document_service.py](src/industrial_rag/services/document_service.py)、[handler_impls.py](src/industrial_rag/services/handler_impls.py)、[update_job_repository.py](src/industrial_rag/repositories/update_job_repository.py)、[validation_gate_service.py](src/industrial_rag/services/validation_gate_service.py)）：支持 `reparse`/`reindex` `candidate_config`、`POST .../generations/{generation_id}/republish`、在途构建并发取消，以及应急回滚严格校验 `ValidationRun` 与 `measure_qdrant=True` 指纹绑定。
- **验收结果（Windows 默认临时目录，纯离线夹具与模拟传输）**：
  - **P2 小修前全量离线回归（Antigravity）**：Windows 默认临时目录 `pytest -q` → **1716 passed, 25 skipped, 0 failed**（说明：该全量结果为 `kb_runtime_settings.py` P2 小修补充捕获 `UnicodeDecodeError` 之前运行）。
  - **P2 小修后验证（关闭全部 P1 与 P2）**：
    - **独立第三方复核（Codex）**：独立复跑阶段 2 定向测试（26 项）与 AC-30 产物完整性测试（9 项）共 **35 项**，全部通过；
    - **主仓定向验证（Antigravity）**：Windows 默认临时目录运行 [test_stage2_mineru_parse_core.py](tests/test_stage2_mineru_parse_core.py)、[test_stage2_unknown_page_and_transport.py](tests/test_stage2_unknown_page_and_transport.py)、[test_stage2_generation_config_and_gates.py](tests/test_stage2_generation_config_and_gates.py) 与 [test_phase15c_ac30_artifact_integrity.py](tests/test_phase15c_ac30_artifact_integrity.py) → **35 passed**；`ruff check src tests` → **All checks passed!**；`git diff --check` → **0 错误**。
- **当前状态**：阶段 2 已完成实现、独立复核及本地提交（`6cd78e3b`）；等待后续人工评估切换窗口执行 Alembic `i3c4d5e6f7a8` 迁移与两份真实手册隔离验证，**暂不启动阶段 3**。

## 2026-11-30 进展 · 阶段 1 低风险补丁验收与本地提交

- **独立本地提交清单**（基于 `dev/iteration-1@c895778b`，零推送、零容器/索引改动）：
  1. `2b735498` · `fix(prompt): preserve unitless table values verbatim in structured citation prompt`（2 文件，+74）：[lightrag_service.py](src/industrial_rag/lightrag_service.py)、[test_phase10b3j_structured_runtime.py](tests/test_phase10b3j_structured_runtime.py)——在 `_structured_citation_system_prompt` 中明确要求无单位表值逐字保留原始写法，禁止自行补写或换算未出现的单位；离线回放验证自行补写单位的历史输出仍被拒收、原样保留无单位值的新输出通过。
  2. `0b115b8d` · `fix(chunker): anchor child chunks strictly to physical pages`（5 文件，+726/-22）：[structured_chunker.py](src/industrial_rag/structured_chunker.py)、[parse_service.py](src/industrial_rag/services/parse_service.py)、[incremental_update_service.py](src/industrial_rag/services/incremental_update_service.py)、[test_phase12b3a_r1_hydration.py](tests/test_phase12b3a_r1_hydration.py)、[test_structured_chunker.py](tests/test_structured_chunker.py)——`build_parent_child_chunks` 新增 `_split_blocks_by_physical_page`，保留跨页 `ParentChunk` 上下文的同时使已知页码的 `ChildChunk` 严格保持单物理页（`page_start == page_end == page_num`），未知页保持 `(None, None)` 不发明页码。
- **生效范围说明**：`S020` 页码锚定修复仅对实际重新切出的子块生效，`reindex` 继承的旧块沿用原页码，生产切换和回滚耗时待实测。
- **双重验收结果**：
  - **独立第三方复核（Codex）**：独立复跑 **65 项定向测试**全部通过；用主仓当前代码重新切分两份真实 PDF，均未产生跨物理页子块，`2196` 手册填料环与水封环两段证据均精确落于物理第 **29** 页；全仓 `ruff check`、`git diff --check` 与生产源码禁用词扫描均通过。
  - **主仓全量离线回归（Antigravity）**：`ruff check src tests` → **All checks passed!**；`git diff --check` → **0 错误**；`src/industrial_rag/` 禁用词扫描 → **0 命中**；全量离线 `pytest -q --basetemp="C:\pt"`（`PYTHONPATH=src;.`）→ **1690 passed, 25 skipped, 0 failed**（`180.51s`，较基线 `c895778b` 净增阶段 1 新增 11 项用例；25 项 skipped 均为未分发受保护原始手册/历史回放产物或需显式开启的真实外部集成用例）。
- **隔离边界与下一步**：角度候选补丁与表格接地 v3 继续保持隔离暂不合入；阶段 2 已完成设计、实施、独立复核与本地提交（`6cd78e3b`，见上节），后续在授权窗口另行开展迁移及隔离实测，暂不启动阶段 3。

## 2026-11-27 进展 · 基线收口与 C+ 规程续页回取隔离实测

- **主仓全量回归与收口提交（已完成）**：
  - 后端代码检查：`ruff check src tests` → **All checks passed!**
  - 后端单测：默认临时路径全量 `pytest` 为 `1651 passed, 25 skipped`（`tests/test_phase9.py` 26 项因 Windows 260 字符 `MAX_PATH` 触发路径过长）；指定短临时路径 `pytest -q --basetemp="C:\pt" tests/test_phase9.py` → **28 passed**，总计 **0 failed**。
  - 前端回归：`npm --prefix frontend run test -- --run` → **17 文件 / 82 passed**；`npm --prefix frontend run build`（`vue-tsc --noEmit && vite build`）→ **通过**（132 模块，1.65s）。
  - 敏感信息扫描：`deploy/docker/*` 与 `HANDOFF.md` 均 **0 命中**。
- **C+ 规程与续页回取隔离实测（已完成全量无重排 + 84/84 真实 `qwen3-rerank`）**：
  - 在隔离目录 `C:/Users/mming/Documents/Codex/2026-11-26/pdf-parser-comparison/retrieval-c-plus/` 完成 `C0`（0 偏差复刻）与 `C1`/`C2`/`C3` 消融。`procedure_graph.py` 自动识别出 6 个多块规程组（0 误杀），跨页步骤按 `source_fragments` 精确拆回各自单物理页。
  - **关闭重排（Dense + BM25 + RRF）**：`C3`（规程/续页单物理页回取 + 目录降权 + 仅 BM25 首页标识前缀）在 24 道开发题上将 `Recall@5` 从 C0 的 **89.6%** 提升至 **95.8%**、Top 5 正确页升至 **23/24（95.8%）**、多证据完整@5 从 **76.9%** 跃升至 **92.3%（12/13）**；4 道专项题全部 **100.0%** 完整召回且保留各自原页（`S011` 前 5 为 `8/8`，`P-04` 前 5 为 `4/4`，`P-02` `5/5`，`P-03` `3/3`，`D-V2-012` `2/2`；仅 `D-V2-007` 因候选深度扩至 30 引入同义 `2796` 零件表使 R@10 从 `0.50` 降至 `0.00`）。
  - **真实 `qwen3-rerank`（84/84 次 `measured`，0 fallback）**：`C3_rerank` 开发题 `Recall@5` **99.5%**、`Recall@10` **100.0%**、Top 5 正确页 **24/24（100.0%）**、多证据完整@5 **92.3%（12/13）**、多证据完整@10 **100.0%（13/13）**；专项题 Top 5 **100.0%**；全 28 题合计 `Recall@5` **99.6%**、`Recall@10` **100.0%**，且对 C0 重排 **28/28 题零回退**（`D-V2-007` 反升至 `R@5=1.00`）。
  - **证据入口**：`C:/Users/mming/Documents/Codex/2026-11-26/pdf-parser-comparison/retrieval-c-plus/` 下的 `C+规程回取实测报告.md`、`results.json`、`procedure_groups.json`、`experiment-manifest.json`、`procedure_graph.py`、`eval_c_plus.py`。
- **下一步（接手继续）**：
  - 将 **MinerU + C3 方案**（结构化细切 + 规程/续页单物理页回取 + 目录降权 + BM25 文档首页标识前置）接入主仓并编写单元测试；
  - 本机 Docker Desktop Linux 引擎当前未运行（`dockerDesktopLinuxEngine` 管道不可连），待启动 Docker Desktop 后再执行容器重建与完整 LightRAG 服务 golden set 50 题端到端评测。

## 2026-11-26 交接 · PDF 解析与检索切块实验

**接手结论：A（PyMuPDF + 现有切块）仍作为当前基线。** MinerU 的原页定位与完整警告块值得保留，连续步骤的完整召回仍需修复。本轮在独立索引中完成评测，未改动项目代码、运行配置或在用索引。完整 LightRAG 服务、答案生成及最终引用效果仍待测。

- **解析对照**。两份公开工业泵手册共 117 页，MinerU 4.2.3 Standard 与百度 Unlimited-OCR 2 均保留 117/117 个物理页号，抽查 18 页。SUMMIT 第 19 页的 50 个参数单元格，MinerU 正确 50 个，百度正确 48 个。两者均保留 SUMMIT 第 23 页的 5 项安全步骤。百度把 DESMI 第 41 页的目标续表行并入第 38 页，把第 51 页第 3–6 步并入第 50 页。MinerU 保留了原始页号和对应步骤。
- **检索对照**。24 道原开发题 + 4 道专项题，67 条证据逐条核对原页。主表固定 `text-embedding-v4`、BM25、RRF 并保持本地配置关闭重排。三组分别跑了补充 `qwen3-rerank`，84/84 次成功。Recall 指每题必要证据召回比例的平均值。

| 方案 | 子块数 | 开发题 Recall@5 | Recall@10 | Top 5 正确页 | 多证据完整@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| A · PyMuPDF + 现有切块 | 453 | 87.0% | 93.1% | 22/24 | 61.5% |
| B · MinerU + 现有切块 | 230 | 87.5% | 95.8% | 17/24 | 84.6% |
| C · MinerU + 结构化切块 | 719 | 89.6% | 93.8% | 22/24 | 76.9% |

- **接手首项**。在隔离索引验证按行命中后回取同规程的完整步骤和明确关联的续页，各项证据仍用自己的物理页。先复测 `S011`（SUMMIT 第 17–18 页启动流程，C 组 8/8 条进入初始候选，融合前 20 仅剩 3/8）与 `P-04`（DESMI 第 51 页拆装，C 组前 10 命中 3/4 条，页码均正确）。同时保住 `P-02` 的完整警告（C 前 5 为 5/5）和 `P-03` 的第 41 页正确引用（C 为 3/3）。通过专项复核后，再跑全开发集，保留候选、融合、重排及最终排名。
- **证据入口**。本机实验根目录为 `C:/Users/mming/Documents/Codex/2026-11-26/pdf-parser-comparison/`。根目录的 `PDF解析对照报告.md` 是解析报告。`retrieval-abc/` 下的 `检索切块实测报告.md`、`results.json`、`cases.json`、`experiment-manifest.json` 分别记录检索结论、逐题链路、证据标签和校验值。可按 `runs.C.S011`、`runs.C.P-04` 查逐阶段证据。
- **工作区与运行核对**。本次交接核对 `dev/iteration-1`、HEAD `1cfe7933`。2026-11-26 16:24 复核，迁移后的前端、后端和 Qdrant 容器均在运行，后端和 Qdrant 为健康状态，`http://127.0.0.1:5181/readyz` 返回 HTTP 200，状态 `ready`。以下 11 月 25 日端到端指标为历史存证。
- **接手确认**。Antigravity 已在项目会话中回复，确认只读查看本节，接收了基线、实验结果和复测顺序。回复标注本次仅同步进度，后续实验待安排。

## 当前工作进度

| 工作项 | 当前源码或文档中的进展 | 接手时关注 |
| --- | --- | --- |
| 跨手册检索、证据多样性与部分回答提示修复 | 已完成 live 追踪问题 `C009` 暴露出的 3 项 RAG 缺陷修复，并按 `2026-11-25` 代码评审意见完成 v2 修订：<br>1. **证据筛选**（[evidence_policy.py](src/industrial_rag/evidence_policy.py)）：新增 `is_toc_chunk` / `structural_penalty`（目录块与非零件问句中的零件清单柔和降权），以及公开函数 `normalize_line_wraps`、`match_terms`、`distinct_terms`、`is_continuation_step`。`_select_diversified` 的前 2 个名额沿用原有宽松规则，第 3 个名额要求 ≥2 个新的独立概念（或 1 个新概念且得分不低于首条的一半）；跨页续接只认锚点页的下一页，不链式扩展。**默认路径（`diversify=False`）的排序与 `_tokens` 分词保持不变**，结构降权与断行合并只作用于分册检索路径。<br>2. **多手册作用域展开与多子问融合检索**（[manual_retrieval.py](src/industrial_rag/services/manual_retrieval.py)，已纳入 git 跟踪）：v3 起只在「要求综合多份手册、但只点名了其中一部分」时启用以下逻辑；点名手册的题沿用原有逻辑，只说「两份/所有手册」的题交给全局检索。启用时展开到其余手册，超过 `_MAX_MANUALS=4` 回退全局检索；子查询按子句轮流分配（上限 8 条），2 字修饰词并入最长片段，“及”不再切碎“涉及/及时”；只点名被排除手册的子句不参与检索；续接候选按独立概念计数。<br>3. **提示词与部分回答状态区分**（[lightrag_service.py](src/industrial_rag/lightrag_service.py)）：区分「整册缺失（`<manual> 的相关要求`）」与「已引用手册部分子问题未覆盖（`<manual> 中涉及的部分子问题`）」，保留 `trace.unresolved_requirement_ids` 契约。<br>回归测试：[test_manual_retrieval_fixes.py](tests/test_manual_retrieval_fixes.py)（13 项）。 | 已随 `ira-container-backend:20261124-rag-scope-fix-v2` 上线 `http://127.0.0.1:5181`。遗留：「中涉及的部分子问题」文案仍较笼统；负例拒答文案会列出「无法确认：各手册的相关要求」，需产品确认；C009 中 p.13（硅脂/肥皂水）已送入模型，但模型有时不引用（生成端波动）。 |
| 前端重构与评估中心/管理端修复 | 已完成硅基流动（`siliconflow.cn` / SiliconCloud）设计语言重构、评审 4 项交互修复，以及 `2026-11-24` `/admin/login`、评估中心（「不可比较」分场景提示与「在线对话评测」页签）和 `Generations` 展示优化（零新增 UI 依赖）：<br>1. **电光紫品牌令牌与浅/深双模式**：[tokens.css](frontend/src/styles/tokens.css)、[workbench.css](frontend/src/styles/workbench.css)、[index.html](frontend/index.html)。<br>2. **AI Studio 壳层与交互/可访问性**：[WorkspaceLayout.vue](frontend/src/layouts/WorkspaceLayout.vue)、[ConfirmDialog.vue](frontend/src/components/ConfirmDialog.vue)、[focus.ts](frontend/src/utils/focus.ts)、[AppStatusBadge.vue](frontend/src/components/AppStatusBadge.vue)。<br>3. **无框问答工作台与证据抽屉防竞态**：[ChatView.vue](frontend/src/views/ChatView.vue)、[ChatComposer.vue](frontend/src/components/chat/ChatComposer.vue)、[HighFrequencyPrompts.vue](frontend/src/components/chat/HighFrequencyPrompts.vue)、[ChatTimeline.vue](frontend/src/components/chat/ChatTimeline.vue)、[AnswerMessage.vue](frontend/src/components/chat/AnswerMessage.vue)、[CitationTag.vue](frontend/src/components/chat/CitationTag.vue)、[FeedbackActions.vue](frontend/src/components/chat/FeedbackActions.vue)、[EvidenceDrawer.vue](frontend/src/components/chat/EvidenceDrawer.vue)、[client.ts](frontend/src/api/client.ts)。<br>4. **图谱与管理端修复/在线评测 UI**：[GraphView.vue](frontend/src/views/GraphView.vue) 等图谱组件；[AdminGateView.vue](frontend/src/views/admin/AdminGateView.vue) 中等桌面宽度单行标题与断点（`980px`）；[api.ts](frontend/src/types/api.ts)、[EvaluationQuestionTable.vue](frontend/src/components/admin/EvaluationQuestionTable.vue)、[EvaluationSummary.vue](frontend/src/components/admin/EvaluationSummary.vue)、[EvaluationComparison.vue](frontend/src/components/admin/EvaluationComparison.vue)、[GenerationActions.vue](frontend/src/components/admin/GenerationActions.vue)；新增 [EvaluationView.vue](frontend/src/views/admin/EvaluationView.vue) 双 Tab 切换、[useOnlineEvaluation.ts](frontend/src/composables/useOnlineEvaluation.ts)、[OnlineEvaluationSummary.vue](frontend/src/components/admin/OnlineEvaluationSummary.vue)（含 `ConfirmDialog` 确认批量评测）、[OnlineEvaluationTable.vue](frontend/src/components/admin/OnlineEvaluationTable.vue)（多维筛选、AI 三维分值与内联人工复核）。<br>新增回归测试：[online-evaluation.test.ts](frontend/src/components/admin/online-evaluation.test.ts)、[evaluation-and-generation.test.ts](frontend/src/components/admin/evaluation-and-generation.test.ts)、[workspace-layout.test.ts](frontend/src/layouts/workspace-layout.test.ts)、[confirm-dialog.test.ts](frontend/src/components/confirm-dialog.test.ts)、[evidence-drawer.test.ts](frontend/src/components/chat/evidence-drawer.test.ts)、[admin-gate.test.ts](frontend/src/views/admin/admin-gate.test.ts)、[document-preview-dialog.test.ts](frontend/src/components/admin/document-preview-dialog.test.ts)。 | 前端改动已随 `ira-container-frontend:20261124-online-eval-v1`（同打 tag `20261124-rag-scope-fix-v1`）运行于 `http://127.0.0.1:5181`（同时 `5173` Vite 开发服务实时生效）；待在人工授权下走查管理页写操作、实机点击 AI 裁判打分与整份 PDF 预览。 |
| 评估中心离线与在线评测 | 1. **离线口径与对比诊断修复**（[evaluation_center_service.py](src/industrial_rag/services/evaluation_center_service.py)）：非 `BLOCKED` 读取官方 `summary.gates` 解决 `Trace gate` 误判；`_incomparable_reason` 拆分 `NOT_MEASURED`、题量/ID 不匹配、旧格式缺失指纹、指纹不同等中文原因。<br>2. **线上真实对话在线评测**（零新增第三方依赖，`src/industrial_rag/` 保持零禁忌词约束）：Alembic 迁移 [h2b3c4d5e6f7_add_online_evaluations.py](migrations/versions/h2b3c4d5e6f7_add_online_evaluations.py) 新增 `online_evaluations` 表与 `answer_feedback.latency_ms`；新增 [online_evaluation_repository.py](src/industrial_rag/repositories/online_evaluation_repository.py)、[online_evaluation_service.py](src/industrial_rag/services/online_evaluation_service.py)（真实对话聚合、P50/P95 延迟、`openai.AsyncOpenAI` 轻量原生裁判输出 `Faithfulness`/`AnswerRelevance`/`CitationSupport`、`asyncio.create_task` 非阻塞采样默认 `ONLINE_EVAL_SAMPLE_RATE=0.0`）；[api.py](src/industrial_rag/api.py) / [answer_feedback_service.py](src/industrial_rag/services/answer_feedback_service.py) 透传耗时并调度采样；[evaluation.py](src/industrial_rag/routers/evaluation.py) 新增 4 个 `/v1/admin/evaluation/online/*` 管理端接口。 | 后端 58 项单测（含 [test_online_evaluation_service.py](tests/test_online_evaluation_service.py)、[test_evaluation_center_service.py](tests/test_evaluation_center_service.py) 等）与容器内只读接口均已实测通过；默认关闭自动采样，需开启时配置环境变量 `ONLINE_EVAL_SAMPLE_RATE`（`0.0`~`1.0`）。 |
| Docker 容器化 | 已有 [Docker 文件和脚本](deploy/docker/)及[迁移方案](docs/operations/2026-11-19-lossless-docker-migration-plan.md)。`2026-11-25` 后端已无损切换至 `ira-container-backend:20261124-rag-scope-fix-v3`（前端沿用 `20261124-online-eval-v1` 镜像并打了同名标签；v2/v1 镜像保留可回滚）。 | `ira-mig-final-qdrant-1`（`Up 5 hours (healthy)`）与 5 个外部数据卷零变动，保留 `20261124-online-eval-v1`、`20261124-ui-eval-fix-v2`、`20261124-ui-eval-fix` 与 `20261120-*` 回滚镜像；[backend.Dockerfile](deploy/docker/backend.Dockerfile) 在装包层前声明了 `ARG SOURCE_REVISION`，传入 `HEAD` SHA（`1cfe7933ccd94fee1d3d483cf91765af24dab992`）可复用既有依赖缓存层。 |

## 验证状态与下一步

- **2026-11-25 golden set 端到端评测与 v3 收敛（`20261124-rag-scope-fix-v3` 上线 · 最新）**：
  - 评测方法：在后端容器内调用与评估中心相同的 generation 查询接口，关闭 LLM 缓存，跑 golden set 50 题加 C009，每题实际调用模型。脚本：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/scratch/golden_e2e_eval.py`；结果文件 `golden_e2e_{baseline,v2,v3}.json` 在同一目录。
  - 修复前（`online-eval-v1`）：期望页被引用 35/49 题（39/74 页），误拒答 11，部分回答 6，负例 2/2，P50/P95 4.1s/6.0s。
  - v2：期望页被引用 30/49，误拒答 16，属于回归。原因有两个：
    - 单手册题的多样化选择把同页的兄弟分块（答案常在里面）换成了其他页的块；第 3 条证据冲淡了上下文。
    - 只说「两份手册」的题改走分册检索，丢失了关键页（如 C004、C008）。
  - **v3（当前上线）**：新的检索与选择逻辑只在「要求综合多份手册、但只点名了其中一部分」时启用（C009 类问题）。点名手册的题恢复原有逻辑；只说「两份/所有手册」的题交还全局检索。
    - 离线检索对比：golden set 50 题与修复前完全一致，仅 C009 变化。
    - 端到端：期望页被引用 36/49（42/74 页），误拒答 11（与修复前持平），部分回答 6→2，负例 2/2，P50/P95 4.3s/7.7s。C009 由误拒答变为完整回答，引用 2196 p.12/p.13 与 t1739cn p.38/p.41。
    - 单测 116 passed，`ruff check` 通过。
  - 注意：每个版本只跑了一次，模型生成存在波动（例如 D020 前后两次都没命中期望页，只是回答状态不同）。
  - 遗留问题：修复前就存在的 11 道误拒答（S003/S007/D005/D006/D011/D017/C001/C006 等）建议单独排查；「中涉及的部分子问题」文案仍较笼统。
- **2026-11-25 代码评审修订（`20261124-rag-scope-fix-v2`，已被 v3 取代）**：
  - 单测：同一组 9 个测试文件 → **116 passed**；`ruff check` → **All checks passed!**
  - 离线检索对比（三版镜像只读挂载 `ira-mig-final-kb`，不调用模型；脚本 `C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/scratch/compare_manual_retrieval.py`，覆盖 golden set 50 题与 C009/N003）：
    - 修复前已走分册检索的 42 题：命中 31→32 题，页召回 33/53→36/53，选中证据 83→101 条（v1 为 109 条）。
    - 新纳入分册检索的 6 道跨手册题：命中 0→4 题，页召回 0/20→7/20。
    - 全部分册题：v1 与 v2 页召回同为 43/73，选中证据 132→123 条。
    - 负例 N002（变频器）会命中 t1739cn p.21 并通过证据门槛；历史 trace 显示全局路径对同类问题也选中这一块，由模型最终拒答，不属于新引入的风险。
  - 线上复测（`1440×900`，经 `BROWSER_HOST_FACTS` 验证访问源含 `http://127.0.0.1:5181`）：C009 为「可执行回答」、`8883 ms`、无警告条，引用 t1739cn p.38/p.41 与 2196 p.12，trace 显示 p.13 已送入模型但未被引用；N002 与 N001 正确拒答（「证据不足」）；控制台和接口 4xx/5xx 均为 0。宿主机截图：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/browser_evidence/354be9a9-fd30-4eda-96ef-574ae4b9ada5/final_step_215.png`。
  - 未执行：含模型生成的完整 golden set 端到端评测、Python 全库回归。
- **2026-11-24 跨手册检索、证据覆盖与部分回答提示修复（`20261124-rag-scope-fix-v1` 上线验收）**：
  - 后端离线单元测试与契约回归：`.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_retrieval_fixes.py tests/test_evidence_policy.py tests/test_phase10b3_evidence_completion.py tests/test_phase10b3j_structured_runtime.py tests/test_structured_citation_output.py tests/test_evaluation_trace_contract.py tests/test_online_evaluation_service.py tests/test_p3_chat.py tests/evaluation/test_ragas_migration.py`（从仓库根设置 `PYTHONPATH=src;.`）→ **110 passed in 9.74s**（含 `src/industrial_rag/` 零禁用词检验）。
  - 后端代码检查：`.\.venv\Scripts\python.exe -m ruff check src/industrial_rag/evidence_policy.py src/industrial_rag/services/manual_retrieval.py src/industrial_rag/lightrag_service.py tests/test_manual_retrieval_fixes.py` → **All checks passed!**
  - 无损滚动上线：`ira-mig-final-backend-1` 已切换至 `ira-container-backend:20261124-rag-scope-fix-v1`（`healthy`），`qdrant` 持续 `Up 5 hours (healthy)` 未重创。
  - `http://127.0.0.1:5181/chat` 线上端到端实测与容器内 `retrieval_traces` 核验（`1440×900` · `Demo Bootstrap KB 2`）：
    - `C009`（`request_id=304adb0b46fd4cfeaa54399d7ab08f0b`）：`final_selected_chunks` 命中 `t1739cn.pdf`（p.38/p.41/p.10）与 `2196-ANSI-Manual-Chinese.pdf`（p.12/p.13/p.24）共 6 条；`answer_plan` 的 `P1`/`P2`/`P3` 全部 `supported`；`unresolved_requirement_ids=[]`；页面绿色徽章「可执行回答」、无黄色矛盾警告条，底部 4 个来源芯片精确显示 `[1] t1739cn.pdf · p.38`、`[2] t1739cn.pdf · p.41`、`[3] 2196-ANSI-Manual-Chinese.pdf · p.12`、`[4] 2196-ANSI-Manual-Chinese.pdf · p.13`（同屏截图：`C:/Users/mming/.gemini/antigravity/brain/354be9a9-fd30-4eda-96ef-574ae4b9ada5/browser_sandbox/screenshots/step_201_shot_1.png`）。
    - `N003`（`request_id=253ee6ccde98402286a70bae71399214`）：`final_selected_chunks=[]`，正确拒答（「证据不足」，`3074 ms`），浏览器控制台与服务端 `0` 报错；经 `BROWSER_HOST_FACTS` 验证访问源含 `http://127.0.0.1:5181`，宿主机收尾截图：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/browser_evidence/354be9a9-fd30-4eda-96ef-574ae4b9ada5/final_step_204.png`。
- **2026-11-24 在线对话评测（Online Evaluation）全链路开发与 `20261124-online-eval-v1` 上线验收**：
  - 后端单测、迁移与契约检查：`pytest tests/test_online_evaluation_service.py tests/test_evaluation_center_service.py tests/test_canonical_evaluation_artifact_v2.py tests/test_evaluation_trace_contract.py tests/test_phase11_feedback_migration.py tests/test_phase11_feedback_api.py tests/test_phase11_feedback_review_and_export.py tests/test_phase11_feedback_service.py tests/evaluation/test_ragas_migration.py`（从仓库根设置 `PYTHONPATH=src;.`）→ **58 passed in 18.30s**（含 `h2b3c4d5e6f7` 升级/回滚往返、`src/industrial_rag/` 零禁用词与无真实外部调用的裁判/并发/采样测试）。
  - 后端代码检查：`ruff check` 覆盖全部 11 个新增与修改 Python 文件 → **All checks passed!**
  - 前端单元测试：`npm --prefix frontend run test -- --run` → **17 个测试文件 / 82 个测试全部通过**（6.73s，含 [online-evaluation.test.ts](frontend/src/components/admin/online-evaluation.test.ts) 3 项）。
  - 前端类型检查与构建：`npm --prefix frontend run build`（`vue-tsc --noEmit && vite build`）→ **通过**（132 个模块，1.66s）。
  - 前端 Playwright E2E：`npm --prefix frontend run e2e` → **5/5 用例全部通过**（3.2s）；旧色值扫描 → **HEX_SCAN_CLEAN**。
  - 容器迁移与线上只读核验：`20261124-online-eval-v1` 构建并无损切换 `backend` 与 `frontend`，`ira-mig-final-qdrant-1` 持续 `Up 5 hours (healthy)`；日志确认 `Running upgrade g1a1b2c3d4e5 -> h2b3c4d5e6f7`、`ACTIVE_INDEX_OK`、`Application startup complete.` 与 `/readyz 200 OK`；容器内只读验收确认 `alembic_version == 'h2b3c4d5e6f7'`、`online_evaluations` 表及 `answer_feedback.latency_ms` 存在，且 `OnlineEvaluationService.get_summary('c6e9f2fb47e54ab9b55891da2b3658c9')` 聚合近 30 天 **724** 条真实对话（总计 950 条，回答引用率 `527/531`、`sample_rate: 0.0`、`judge_model: qwen3.8-flash`、`judge_configured: true`）。
  - `http://127.0.0.1:5181/chat` 硬刷新回归冒烟（`1440×900`）：经 `BROWSER_HOST_FACTS` 验证访问源含 `http://127.0.0.1:5181`，加载最新入口 `index-Ch8U9YNN.js`、`/health` 与 `/v1/knowledge-bases` 返回 `200 OK`，`0` 控制台/接口报错、无横向溢出；最终截图：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/browser_evidence/354be9a9-fd30-4eda-96ef-574ae4b9ada5/final_step_189.png`。
- **2026-11-24 早期记录（评估对比分场景中文诊断 + `v2` / 初版容器与 `/admin/login` 验证）**：
  - `20261124-ui-eval-fix-v2` 评估对比接口实测与 `5181` 冒烟截图：`.../final_step_183.png`；`20261124-ui-eval-fix` `/chat` 与 `/graph` 实机验收截图：`.../final_step_177.png`。
  - 本地 Vite 开发服务运行中日志：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/.system_generated/tasks/task-649.log`（端口 `5173` 反代至 `127.0.0.1:5181`）；`1024×900` `/admin/login` 排版修复实机截图：`.../final_step_166.png`。
- **2026-11-23 二轮重改实机联调与键盘/无障碍复验（`http://127.0.0.1:5173` 反代至 `ira-mig-final`）**：
  - 残留旧色值扫描 → **0 命中**。
  - 浏览器子代理与实机轨迹日志：`C:/Users/mming/.gemini/antigravity/brain/354be9a9-fd30-4eda-96ef-574ae4b9ada5/.system_generated/logs/transcript.jsonl`（经 `BROWSER_HOST_FACTS` 验证访问源 `http://127.0.0.1:5173`，全程 `0` 条 console error / 未捕获 pageerror、无横向溢出）。
  - **已实测并存证的浏览器检查项与本机截图路径**：
    1. 浅色 `/chat` 空态首屏与等高三列 Bento 卡片（`1440×900`）：`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/browser_evidence/354be9a9-fd30-4eda-96ef-574ae4b9ada5/final_step_74.png`
    2. 实时流式问答（`Demo Bootstrap KB 2`、`可执行回答`）与 `EvidenceDrawer` 抽屉：`.../final_step_86.png`
    3. 曜石深色模式 `/chat` 对话流与顶栏单箭头选择器：`.../final_step_102.png`
    4. 真实 `/graph` 知识图谱与「轴承」邻域检索（`HTTP 200`）：`.../final_step_114.png`
    5. `390×844` 移动端响应式与导航抽屉开启/关闭验证：`.../final_step_138.png`
    6. **评审修复及复验关闭全部问题**：`390×844` 移动导航抽屉（鼠标点击 & 键盘 `Enter` 均在未按任何 `Tab` 前即入焦首位「智能问答」、`<main inert>`、`Tab × 8` / `Shift+Tab × 2` 抽屉内闭环、`Escape` 归还焦点 `.mobile-menu`）；移动/桌面 `<select>` `combobox "当前手册"` 固定名称；`ConfirmDialog` 初始聚焦「取消」+ `Tab`/`Shift+Tab` 循环 + `Escape` 恢复焦点；终版桌面与移动聚焦截图：`.../final_step_150.png`、`C:/Users/mming/.gemini/antigravity/brain/d13e1f90-9a74-4e39-85b6-dd9ae51940cb/browser_evidence/354be9a9-fd30-4eda-96ef-574ae4b9ada5/final_step_156.png`
- **尚未在本次执行的项目（标注「未执行」）**：
  - Python 全库回归 pytest 与全库 `ruff check .`：**未执行**（本次仅对改动文件及关联评估契约运行了定向 pytest `16` 项与定向 `ruff check`）。
  - 真实管理员凭据登录后的管理端写操作及整份 PDF 预览弹窗浏览器走查：**未执行**（遵循凭据不入仓/不透传给浏览器代理约束）。
  - 授权设备真机语音录音/转写/朗读触发：**未执行**（避免触发付费语音接口）。
- **建议下一步**：
  1. 在管理员凭据授权场景下访问 `http://127.0.0.1:5181/admin/login` 走查管理后台写操作、评估中心页面（确认前端也呈现 `Trace gate` 通过）及 PDF 预览弹窗，并用真实语音硬件联调语音链路；
  2. 执行全量后端回归（`python -m ruff check .` 与完整 `pytest`）并按功能边界拆分提交当前工作区改动。

## 每次交班怎么更新

1. 接手时核对分支、HEAD、未提交改动及最新用户指令。
2. 停手前更新日期、正在做的事和第一个可继续的动作。完成或暂停的事项附上关键文件、提交或问题位置。
3. 对新增验证记录写清命令或操作、结果、验证范围，以及可查阅的日志路径。对尚未运行的项目直接写「未执行」。
4. 把过时条目改成当前状态。有追溯价值的记录放到对应报告中，在本页保留链接。交接只写必要的环境信息和证据路径，凭据留在原有受控位置。
