# Industrial LightRAG QA

**面向工业与企业级技术手册的可追溯知识库问答平台（LightRAG + Qdrant + FastAPI + Vue 3）**

围绕长篇设备规格书与技术白皮书场景，重点解决多轮指代串号、扩词穿透拒答、跨文档越权引用、复杂表格切块、无依据幻觉与异常超时清理问题，让每条结论都可追溯至物理页码与原始文档块，在证据不足时稳定拒答。

> **系统边界**：本项目仅用于基于上传文档的知识问答与证据核验，不执行任何真实设备控制。
>
> **演示用途与非商业声明**：当前演示与评测环境使用的知识库文档为**超聚变（xFusion）公开产品技术手册、规格书与白皮书（共 10 份，中英文混合）**，**仅用于个人技术演示、学习研究与系统评测验证，严禁用于任何商业用途**。所有相关产品名称、商标及文档版权均归原版权方所有；本仓库**不分发**任何原始厂商 PDF、运行数据库、模型缓存或向量索引文件。

---

## 当前可交付基线（`dev/iteration-1`）

当前本地独立 Qdrant 验证环境接入了 **10 份超聚变（xFusion）公开技术文档**作为非商业演示知识库，涵盖：
- `FusionServer 2288H V7` / `5288 V7` / `G5500 V7` / `G8600 V7` 服务器规格书
- `超聚变液冷集成解决方案服务说明书`、`冷板式液冷服务器可靠性白皮书（英文）`
- `FusionOne HCI` / `FusionOne AI` / `FusionDirector` / `FusionOS` 产品彩页

最近一轮全量验证与对抗评审结果：

| 验证维度 | 实测结果 |
| --- | --- |
| **独立架构评审（9 轮闭环）** | **通过（可以合入提交）**，0 项 P0 / P1 阻塞 |
| **Python 后端全量测试** | **1796 passed, 25 skipped, 0 failed**（`ruff check src tests` 与 `git diff --check` 全通过） |
| **前端单测与生产构建** | **18 个测试文件 / 92 passed**，`vue-tsc --noEmit && vite build` 零报错 |
| **线上 `20+1` 基准实测** | 正例作答率 **100%**、目标文档命中率 **100%**、事实覆盖率 **100%**、负例拒答率 **100%** |
| **典型难例实测** | `"GPU 延保报价是多少？"` → `insufficient_evidence`（**0 引用**）；`A2` 规格总览 **17 条子行引用全闭环** |
| **线上响应延迟（20 题）** | 平均 **7.86s**（P50 **7.28s** / P95 **13.97s**） |

---

## 系统架构与核心工程特性

```mermaid
flowchart LR
    subgraph Ingestion[文档生命周期与隔离索引]
        A[PDF 手册] --> B[Document API]
        B --> C[PyMuPDF / MinerU<br/>含表格行级切块]
        C --> D[Parent-Child Chunks<br/>+ 页码/文档元数据]
        D --> E[Generation 隔离索引]
        E --> F[(Qdrant / NanoVectorDB)]
        E --> G[LightRAG GraphML]
    end

    subgraph Query[可追溯多轮问答链路]
        Q[问题 + 有界历史] --> R[Query Rewriter<br/>活跃焦点 & 否定追踪]
        R --> S[全局 / 分册检索 + 条件重排<br/>扩词与准入解耦]
        F --> S
        S --> T[Evidence Guard<br/>所问属性 & 跨语种主体对齐]
        T --> U[LLM 生成 + 引用投影]
        U -->|证据充分| W[答案 + 页码/原文引用]
        U -->|证据不足| X[insufficient_evidence]
        S --> Y[Retrieval Trace]
    end

    G --> Z[只读知识图谱视图]
```

### 核心模块与工程加固亮点

| 模块 | 核心能力与工程保障 |
| --- | --- |
| **文档解析与切块** | 支持 PyMuPDF 与 MinerU 双后端，新增表格行级切块与 `Parent–Child` 身份锚定，保留物理页码与 `chunk_id` |
| **多轮查询改写** | 有界历史（最多 10 条）不作为事实证据；支持子句级活跃焦点提取、版本隔离（如 `V6 != V7`）、中英文否定/转向与跨轮否定扣减，兼容无型号括号后缀文档 |
| **范围隔离与扩展分册** | 文档别名全局去重；允许/排除过滤与结构化引用开关解耦，在主检索、分册超限（`>4` 册）、`always` 重排与补充检索中全部强制生效 |
| **检索扩词与条件重排** | 检索扩词仅用于召回排序，准入统一使用独立原问题，杜绝扩词误放负例；支持多子题/多手册对比条件重排 |
| **证据准入与防幻觉** | 严格/部分作答/恢复三条准入链路统一收口：同句绑定所问属性（拦截整机价、纯张数伪命中，保留表格 `|` 与冒号键值正例），跨语种功耗问答校验主体对齐（`GPU` / `CPU` / 处理器 ≠ 机箱电源） |
| **运行时与超时保护** | 全链路共享单调截止时间；冷启动失败或请求超时取消时，后台独立释放部分初始化的存储句柄，并通过重试互斥避免重复冷启动 |
| **可观测性与图谱** | 每次问答生成 `request_id` 与完整 `Retrieval Trace`；提供 2D 力导向图 / 3D WebGL / 分页数据表 / PyVis 四模知识图谱（支持全量实体关系探索）；支持中英文双语界面切换，以及按需开关的语音转写（ASR）与分段 WAV 朗读（TTS） |

---

## 界面功能示例

> 下面三张界面截图为工作台核心页面功能示例（含问答与引用核验抽屉、知识库版本管理、只读知识图谱）。

| 问答工作台与引用原文核验 | Knowledge Base 管理页 | LightRAG 知识图谱 |
| :---: | :---: | :---: |
| ![问答工作台](docs/assets/qa-workbench.png) | ![知识库管理](docs/assets/knowledge-base.png) | ![知识图谱](docs/assets/knowledge-graph.png) |

---

## 项目结构

```text
.
├── src/industrial_rag/     # FastAPI 入口、LightRAG 服务、改写/准入/分册检索、Lifecycle 与运行时管理
├── frontend/               # Vue 3 + TypeScript 问答工作台与管理员界面
├── app/                    # Streamlit 回退客户端
├── scripts/                # 启动、摄取、压测与验证脚本
├── tests/                  # Python 单元测试、集成测试与对抗回归测试
├── evaluation/             # 冻结评测基线、开发态评测集与统计脚本
├── docs/                   # 架构设计、运维指南、历史工程归档
├── reports/                # 审计报告与多轮独立验收记录
└── migrations/             # Alembic 数据库迁移脚本
```

---

## 快速启动与验证（Quick Start）

### 方式一：Docker Compose 一键启动（推荐）

需安装 Docker 24+ 与 Docker Compose v2：

```bash
cp .env.docker.example .env.docker
# 编辑 .env.docker，填入 DASHSCOPE_API_KEY 及各 >=32 字符的 SERVICE_API_KEY / ADMIN_API_KEY
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/health
```

- 默认启动 `qdrant`（`16333 -> 6333`）与 `backend`（`8000`，启动前自动执行 `alembic upgrade head`）。
- 如需挂载宿主机已有 Qdrant 数据卷或业务库，请参见 [`docs/engineering-notes.md`](docs/engineering-notes.md#7-docker-挂载已有-qdrant-卷与代际复用)。

### 方式二：本地开发进程

环境要求：Python `3.11`、Node.js + npm、OpenAI-compatible LLM/Embedding Provider（可选本地 Qdrant，开发轻量启动支持 `VECTOR_BACKEND=nano`）。

```powershell
git clone https://github.com/MM1ng/lightrag_industry_qa_portfolio.git
cd lightrag_industry_qa_portfolio
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
```

编辑 `.env` 填写 `DASHSCOPE_API_KEY`，并生成两个 **≥32 字符** 的密钥填入 `SERVICE_API_KEY` 与 `ADMIN_API_KEY`（`python -c "import secrets; print(secrets.token_urlsafe(32))"`）。系统默认 fail-closed，缺少密钥时除健康检查外均返回 `401`（纯本地免密调试需在 `local_dev` 下显式设置 `IRA_DEV_INSECURE=1`）。

启动后端与前端工作台：

```powershell
# 1. 启动后端 API（先确认已完成 alembic upgrade head）
python -m alembic upgrade head
python -m uvicorn industrial_rag.api:app --host 127.0.0.1 --port 8000

# 2. 启动 Vue 3 前端（默认访问 http://127.0.0.1:5173/chat）
npm --prefix frontend install
npm --prefix frontend run dev
```

Windows 本地可直接使用 `.\scripts\start_workbench.ps1 -NoBrowser` 拉起本地验证工作台；新库可在管理端 `/admin/login` 上传自有合法 PDF 并触发解析索引。

### 测试与构建验证命令

```powershell
# 后端全量单测与代码风格检查（真实外部模型/Qdrant/受保护PDF集成测试为 opt-in skip）
.\.venv\Scripts\python.exe -m pytest -q tests/
.\.venv\Scripts\ruff.exe check src tests

# 前端单测、TypeScript 检查与生产构建
npx --prefix frontend vitest run
npm --prefix frontend run build
npm --prefix frontend run e2e      # Playwright E2E（基于 route mock）
```

---

## 历史评测、工程归档与延伸阅读

为保持首页精简，既往阶段评测基线、语音合成细节、覆盖率与并发压测及 Windows 环境排错已归档至独立文档：

- **历史工程与评测总档**：[`docs/engineering-notes.md`](docs/engineering-notes.md)（含 Phase 6 / 8 / 10 / 14a、Ragas 实验说明、语音 WAV 分段拼接、82.42% 覆盖率命令与 `MAX_PATH`/`NO_PROXY` 排错）
- **独立审计与验收报告索引**：[`reports/README.md`](reports/README.md)
- **系统流程与核心设计**：[`docs/current-system-flow.md`](docs/current-system-flow.md) · [`docs/parent-child-chunking-design.md`](docs/parent-child-chunking-design.md) · [`docs/architecture-audit.md`](docs/architecture-audit.md)
- **运维、降级、安全与发布门禁**：[`docs/operations/deployment.md`](docs/operations/deployment.md) · [`docs/operations/degradation.md`](docs/operations/degradation.md) · [`docs/operations/security-audit.md`](docs/operations/security-audit.md) · [`docs/operations/performance.md`](docs/operations/performance.md) · [`docs/operations/quality-gate.md`](docs/operations/quality-gate.md)
- **工作台演示与就绪检查**：[`docs/demo/demo-script.md`](docs/demo/demo-script.md) · [`docs/demo/readiness-audit.md`](docs/demo/readiness-audit.md)

---

## 已知边界、许可证与非商业版权声明

- **功能与环境边界**：系统不执行工业设备控制；不随仓库分发原始手册 PDF、向量库数据、模型权重缓存与 API 密钥；高并发长回答受上游 LLM 推理延迟影响，偶发超时返回可重试的 `504 QA_TIMEOUT`。
- **代码许可说明**：本仓库目前未声明开源许可证；在许可证补充前，不应默认获得复制、修改或再分发代码的授权。
- **演示文档声明（非商业用途）**：本项目当前演示与评测环境选用的**超聚变（xFusion）**公开产品规格书、彩页与白皮书仅用于个人技术演示、学术交流与 RAG 效果验证，**不涉及任何商业用途**，亦不代表原厂任何形式的背书或授权。所有涉及的产品名称、商标及技术文档版权均归原权利方所有；本仓库不含原始 PDF 文件，如有任何版权疑虑请联系移除相关说明。
