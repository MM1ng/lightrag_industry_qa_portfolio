# 工程归档、历史评测与运维排错记录

本文档收录原首页 `README.md` 中的历史迭代基线、冻结评测产物细节、语音链路实现参数、覆盖率与并发压测记录以及 Windows 本地排错备忘，以便首页保持简洁，同时完整保留所有工程证据。

> 本文档中的数据分别对应各自的冻结历史快照与独立评测口径，**不进行跨阶段指标拼接**。

---

## 1. 历史早期受控验证快照（双文档泵手册基线）

早期受控验证环境使用 Qdrant 单实例后端，Knowledge Base 已激活双文档 Generation：

| 项目 | 历史快照结果 |
| --- | --- |
| Active Knowledge Base | `Demo Bootstrap KB 2`（`c6e9f2fb…`） |
| Active Generation | `g907761ec7e5a5d2528c3c90b`（epoch 3） |
| 文档数 | **2** |
| Child chunks | **453** |
| Entities / Relationships | **1117 / 1559** |
| Canonical validation | **PASS** |
| Frozen acceptance suite | **18/18 positive, 2/2 negative** |
| Python tests | **1429 passed, 28 skipped, 0 failed** |
| Reranker | 关闭 |
| Vector backend | Qdrant（单实例） |

说明：上述数据来自该活跃代际实测：`/graph/overview` 返回 50 节点 / 105 边；验收题库 `iteration1-pump-manuals-v1`（v1.2.0，已在 `evaluation/bootstrap_suites/approved_suites.json` 登记）命中 18/18 正例、2/2 负例全部拒答。此前记录的 D005 recall edge case（`t1739cn.pdf` 第 12 页证据未进入 initial top-20）在检索链路修复后未再复现。

相关 walkthrough 与审计记录见 [`demo/demo-script.md`](demo/demo-script.md) 与 [`demo/readiness-audit.md`](demo/readiness-audit.md)。

---

## 2. 历史冻结评测与实验记录

### 2.1 Frozen retrieval baseline — 50 questions（Phase 6）

官方 FastAPI 入口完成 50 道人工黄金集问题；48 道可回答问题进入检索指标分母，2 道负样本单独评估拒答：

| Metric | Result |
| --- | ---: |
| HTTP success | 50 / 50 |
| Recall@5 | 36 / 48 = **75.00%** |
| MRR@5 | **0.6201** |
| Gold Document Recall | 48 / 48 = **100%** |
| Gold Page Recall | 45 / 48 = **93.75%** |
| No-evidence Refusal | 2 / 2 = **100%** |
| Structurally valid citation audit | 50 / 50 |
| Invalid document/page/chunk references | **0** |

产物来源：[`e2e/metrics.json`](../evaluation/experiments/phase6/e2e/metrics.json)、[`shadow_audit/validation_summary.json`](../evaluation/experiments/phase6/shadow_audit/validation_summary.json)。该组结果为冻结检索基线；原始 Phase 6 曾因答案引用准确率门禁失败拒绝 RC，随后 Phase 6B 统一 canonical 口径并批准本地 RC（未直接生产部署）。

### 2.2 Accepted local staging — 20-question subset（Phase 8）

受控本地 Staging 使用 18 道可回答问题与 2 道负样本，执行真实 Provider 请求及官方 FastAPI 路径：

| Metric | Result |
| --- | ---: |
| HTTP success | 20 / 20 = **100%** |
| Answer Citation Accuracy | 15 / 18 = **83.33%** |
| Emitted Citation Traceability | 15 / 15 = **100%** |
| No-evidence Refusal | 2 / 2 = **100%** |
| Answered without evidence | 0 / 18 |
| Error / fallback | 0 / 0 |
| P95 latency | **5.861 s** |

产物来源：[`phase8/acceptance/metrics.json`](../evaluation/experiments/phase8/acceptance/metrics.json)（`staging_deployment_approved=true`）。

### 2.3 Retrieval Foundation development evaluation & Frozen A2

开发态排序评测辅助模块位于 `industrial_rag.services.retrieval_evaluation`，使用 [`evaluation/retrieval_foundation/dev_cases.jsonl`](../evaluation/retrieval_foundation/dev_cases.jsonl)（与 Validation/Holdout 严格隔离），通过 `evaluate_rankings(cases, rankings_by_system)` 对比 LightRAG、Sparse/RRF 与重排输出。

以下指标来自冻结的 Development 产物 `evaluation/retrieval_foundation/formal_development_effectiveness_2026-09-03.json`（仓库内保留聚合摘要 [`...summary.json`](../evaluation/retrieval_foundation/formal_development_effectiveness_2026-09-03.summary.json)，含原文片段的明细仅留本地副本）：

| Metric | Frozen A2 |
| --- | ---: |
| Recall@5 | **0.818** |
| MRR@5 | **0.894** |
| Question Hit@5 | **1.000** |
| Complete Evidence Coverage@5 | **0.750** |

### 2.4 RAGAS 语义评估（Development-only · Phase 10）

`evaluation` 可选依赖提供 `ragas==0.3.9` 与 LangChain 组件：

```bash
pip install -e ".[dev,evaluation]"
pytest -q tests/evaluation/            # 未装依赖时相关用例自动 skip
```

仓库保留了既往真实运行的三份 Development 制品（见 [`evaluation/phase10/`](../evaluation/phase10/) 与 [`phase-10-conversation-e2e-ragas-development-report.md`](phase-10-conversation-e2e-ragas-development-report.md)）：

| 制品 | 内容 | 状态 |
| --- | --- | --- |
| `conversation_retrieval_development_report.json` | 会话改写前后的检索基线 | `READY` |
| `ragas_migration_development_report.json` | Ragas ID-based 指标迁移（无 LLM judge） | `MIGRATION_PASS` |
| `conversation_e2e_ragas_development_report.json` | Faithfulness / ResponseRelevancy（LLM judge） | `R3_MIXED` |

`tools/summarize_ragas.py` 从持久化 18 个 per-case 行重算聚合产出 `evaluation/phase10/ragas_summary_development.json`：

| 指标 | baseline | candidate |
| --- | --- | --- |
| Faithfulness（mean, n=18） | 0.9402 | 0.9215 |
| ResponseRelevancy（mean, n=18） | 0.5676 | 0.7322 |
| hit_recall@5 / @10（after） | — | 0.9444 / 1.0000 |
| MRR@5 / @10（after） | — | 0.7593 / 0.7662 |

说明：candidate 的 ResponseRelevancy 明显提升（`+0.165`），但 Faithfulness 略降（`-0.019`），因此 E2E gate 为 `R3_MIXED`（不解释为验收通过）。LLM judge 原模型 `qwen-plus-2025-07-28` 不在免费额度内，未重跑，且 `validation_holdout_accessed=false`。

### 2.5 受保护手册与 Phase 14a / Phase 16 记录

- **Phase 14a 身份断言**：`tests/test_phase14a_parser_ab.py` 中 2 条 PDF SHA256/页数身份校验断言采用动态条件 `skip`：设置 `IRA_KB_DATA_ROOT=/path/to/manuals` 且内容指纹命中时真实执行，否则自动跳过。
- **前端 E2E**：`frontend/e2e/chat-workbench.spec.ts` 全部通过 `page.route` mock（工作台走 SSE `/query/stream`），可在无真实后端或 API Key 的 CI 环境中运行。
- **Phase 16 历史备注**：早期迭代文档曾记录 D005 初始候选召回遗漏及当时 Active Generation 缺少 runtime sparse generation registry 的历史技术债；后续阶段已针对 Sparse/RRF 桥接与召回排序完成专项演进。

---

## 3. 审计与验收报告索引

完整报告索引见 [`reports/README.md`](../reports/README.md)：

| Report | 核查内容与结论摘要 |
| --- | --- |
| [`audit-report-2026-10-23.md`](../reports/audit-report-2026-10-23.md) | 安全与稳定性审计：5 项高优先级（H1–H5）、8 项中等（M1–M8），精确到文件行号 |
| [`fix-report-2026-10-23.md`](../reports/fix-report-2026-10-23.md) | H1–H5 修复方案及各自拦截的失败模式 |
| [`takeover-gate-check-2026-10-29.md`](../reports/takeover-gate-check-2026-10-29.md) | 接手前独立门禁基线状态记录 |
| [`iteration-1-plan-2026-10-29.md`](../reports/iteration-1-plan-2026-10-29.md) | 代码逐条复核与实测指标（连接池占用、图谱事件循环阻塞实测） |
| [`iteration-1-qa-verification-2026-10-29.md`](../reports/iteration-1-qa-verification-2026-10-29.md) | 独立验收第 1 轮（YELLOW，附对照组测量与 2 项缺陷） |
| [`iteration-1-qa-verification-2026-10-29-round2.md`](../reports/iteration-1-qa-verification-2026-10-29-round2.md) | 独立验收第 2 轮（同一口径复测通过，门禁转绿） |
| [`iteration-1-acceptance-checklist-2026-10-29.md`](../reports/iteration-1-acceptance-checklist-2026-10-29.md) | 四层可复跑验收程序（环境、门禁、逐项证据、运维冒烟） |
| [`iteration-1-acceptance-run-2026-10-29.md`](../reports/iteration-1-acceptance-run-2026-10-29.md) | 清单实测结果（22/23 通过，含 `X-Forwarded-For` 限流对照实验） |

---

## 4. 语音输入与朗读设计细节

语音功能默认关闭（`IRA_VOICE_ENABLED=false`），开启后工作台提供麦克风转写与答案朗读：

| 能力 | 模型 | 说明 |
| --- | --- | --- |
| 语音转写 | `qwen3-asr-flash` | 浏览器原生 `audio/webm` 上传，后端代理识别 |
| 朗读回答 | `qwen3-tts-flash` | 音色 `Cherry`，仅朗读答案正文 |

核心工程处理要点（详参 [`specs/2026-11-12-voice-io-design.md`](specs/2026-11-12-voice-io-design.md) 与 [`plans/2026-11-12-voice-io.md`](plans/2026-11-12-voice-io.md)）：
- 识别结果回填输入框供人工核对工业术语，不自动发送；
- 朗读前剥离 `[1]` 引用标记并转换单位（如 `°C` → `摄氏度`）；
- **长回答分段合成拼接单 WAV**：仅按 `。！？；` 切段（避免切断 `0.6MPa`、`3.5mm` 小数点）；解析流式 WAV 占位长度并重写真实 `RIFF`/`data` 头，校验 PCM 参数一致后拼接；受 `IRA_VOICE_TTS_MAX_SEGMENTS`（默认 8）、`IRA_VOICE_TTS_BUDGET_SECONDS`（默认 120s）及 `IRA_VOICE_TIMEOUT_SECONDS`（默认 120s）保护，中途失败返回已付费片段并置 `X-Voice-Truncated: true` 与 `X-Voice-Segments`；
- **ASR 防幻觉三道防线**：前端最短时长 500ms、后端文件头校验（415）、低置信度拒识；音频仅内存流转不落盘；受 `BUCKET_VOICE`（默认 10 次/分钟）限流。

---

## 5. 测试覆盖率基线与 Windows 环境排错

### 5.1 覆盖率基线命令

基于 `pytest-cov`（branch 模式，范围 `src/industrial_rag`）：

```bash
python -m pytest -q --basetemp=.run/pytest-tmp -p no:cacheprovider \
  --cov=src/industrial_rag --cov-report=term-missing \
  --cov-report=xml:.run/coverage/coverage.xml --cov-report=html:.run/coverage/html
```

历史覆盖率基线（2026-11-11，1512 passed / 23 skipped）：总覆盖率 **82.42%**（13725 语句，无 0% 覆盖模块；`vector_collections.py`、`errors.py`、`kb_lease_service.py`、`generation_fingerprint_service.py`、`qdrant_compatibility.py` 等达 100%）。

### 5.2 未接入主链路的契约模块说明

- `observability.py`（脱敏追踪）与 `retrieval_context.py`（父块上下文扩展，集成约束见 [`parent-child-chunking-design.md`](parent-child-chunking-design.md) §14）已通过 `tests/test_observability_trace.py` 与 `tests/test_retrieval_context_expansion.py` 固化契约，其中未接入的安全警告扫描由 `test_safety_warning_scan_is_a_documented_gap` 显式约束。

### 5.3 Windows 本地运行陷阱排查

1. **`--basetemp` 路径长度（`MAX_PATH=260`）**：嵌套的 generation workspace `.graphml.tmp` 路径较长，在 Windows 下建议保持短路径如 `--basetemp=.run/t3`，避免触发 `FileNotFoundError`。
2. **`NO_PROXY` 含 `[::1]`**：部分系统或代理软件会在 `NO_PROXY` 中注入 `[::1]` 导致 `httpx` 抛出 `InvalidURL`；项目内 `src/industrial_rag/http_client.py` 的 `build_async_client()` 已做捕获降级（`trust_env=False` 并记录 warning）。

---

## 6. HTTP 并发压测基线

`scripts/benchmark_http.py` 支持 GET 健康压测与 POST `/v1/knowledge-bases/{kb}/query` 真实业务压测（同时统计 HTTP 状态与 `status != insufficient_evidence`）：

```bash
# GET 基线
python scripts/benchmark_http.py --requests 50 --concurrency 10

# Query 模式
IRA_BENCH_KB_ID=<kb-id> IRA_BENCH_ADMIN_KEY=<admin-key> \
  python scripts/benchmark_http.py --query "泵的轴承温度上限是多少？" \
    --requests 16 --concurrency 8 --timeout 120 --max-p95-ms 60000 \
    --json-out .run/bench_query.json
```

历史 Docker Compose 单 Provider 账号压测基线（2026-11-09）：

| 并发 | 请求数 | 成功 | P50 | P95 | 吞吐 |
| --- | --- | --- | --- | --- | --- |
| 1 | 3 | 3/3 | 3006 ms | 3006 ms | 0.31 RPS |
| 4 | 8 | 8/8 | 9138 ms | 13701 ms | 0.38 RPS |
| 8 | 16 | 16/16 | 11891 ms | 20939 ms | 0.57 RPS |

结论：端到端瓶颈在 LLM 推理耗时（约占 83.6%），单纯提高并发线程会造成 Provider 排队与延迟成倍上升，核心优化手段应为缓存与批处理/配额扩展（样本量小，仅作瓶颈形态参考）。

---

## 7. Docker 挂载已有 Qdrant 卷与代际复用

新启动的空白 Qdrant 卷不包含向量索引。如需在 Docker Compose 中挂载已有 Qdrant 数据卷与业务数据库：

```bash
# 查看现有 Qdrant 卷宿主路径
docker inspect ira-qdrant-16333-recovered --format '{{range .Mounts}}{{.Source}}{{end}}'

# 指定数据目录、Qdrant 卷路径启动
IRA_KB_DATA=/srv/ira_data \
QDRANT_STORAGE_SOURCE=/var/lib/docker/volumes/ira-qdrant-16333-recovered-data/_data \
  docker compose up -d
```

- 业务数据库通过 `IRA_DB_FILE` 复用宿主机 SQLite（含 KB 与活跃代际指针）；
- 如需切换 Docker Compose 默认代际，须同步更新 `docker-compose.yml` 中的 `QDRANT_GENERATION` 与 `LIGHTRAG_WORKING_DIR`；
- 运行冻结验收 profile：`docker compose --profile acceptance run --rm acceptance`。
