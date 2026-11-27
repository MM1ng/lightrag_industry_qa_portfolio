<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import DocumentPreviewDialog from '../../components/admin/DocumentPreviewDialog.vue'
import type { DocumentSummary, KnowledgeBaseDetail } from '../../types/api'

const props = defineProps<{ kbId: string }>()
const session = useSessionStore()
const client = new ApiClient('', () => session.adminToken)
const pageSize = 25
const knowledgeBase = ref<KnowledgeBaseDetail | null>(null)
const documents = ref<DocumentSummary[]>([])
const previewDocument = ref<DocumentSummary | null>(null)
const loading = ref(false)
const error = ref('')
const offset = ref(0)
const total = ref(0)
let inFlight: AbortController | undefined

const statusLabels: Record<string, string> = {
  pending: '待处理',
  parsing: '解析中',
  parsed: '已解析',
  indexing: '索引中',
  indexed: '已索引',
  failed: '处理失败',
  inactive: '未启用',
  active: '已启用',
  uploaded: '已上传',
  deleted: '已删除',
  done: '已完成',
}

async function loadPage(nextOffset: number) {
  inFlight?.abort()
  const controller = new AbortController()
  inFlight = controller
  const kbId = props.kbId
  const needsDetails = knowledgeBase.value?.id !== kbId
  loading.value = true
  error.value = ''
  try {
    const [details, page] = await Promise.all([
      needsDetails ? client.getKnowledgeBase(kbId, controller.signal) : knowledgeBase.value,
      client.listDocumentPage(kbId, nextOffset, pageSize, controller.signal),
    ])
    if (controller.signal.aborted) return
    knowledgeBase.value = details
    documents.value = page.items
    offset.value = page.offset
    total.value = page.total
  } catch (cause) {
    if (controller.signal.aborted) return
    const status = cause instanceof ApiClientError ? cause.status : null
    error.value = status === 401 || status === 403
      ? '无法读取文档，请重新验证管理员凭据。'
      : status === 404
        ? '这个知识库不存在或已不可用。'
        : '文档暂时无法读取，请重试。'
  } finally {
    if (inFlight === controller) loading.value = false
  }
}

watch(
  () => props.kbId,
  () => {
    previewDocument.value = null
    knowledgeBase.value = null
    documents.value = []
    offset.value = 0
    total.value = 0
    void loadPage(0)
  },
  { immediate: true },
)
onBeforeUnmount(() => inFlight?.abort())
</script>

<template>
  <section class="admin-page contents-page">
    <RouterLink class="back" to="/admin/knowledge-bases">← 返回知识库</RouterLink>

    <header class="heading">
      <div>
        <span class="eyebrow">知识库 / 文档清单</span>
        <h1>{{ knowledgeBase?.name ?? '查看知识库内容' }}</h1>
        <p>{{ knowledgeBase?.description || '查看此知识库中的文档及索引状态；点击文档可预览原始 PDF。' }}</p>
      </div>
      <span v-if="knowledgeBase" class="document-count">共 {{ total }} 份</span>
    </header>

    <section class="contents-panel" aria-labelledby="documents-title">
      <div class="panel-heading">
        <h2 id="documents-title">文档清单</h2>
      </div>

      <p v-if="loading" class="panel-state" role="status">正在读取文档…</p>
      <div v-else-if="error" class="panel-state">
        <p class="error" role="alert">{{ error }}</p>
        <button class="secondary" type="button" @click="loadPage(offset)">重试</button>
      </div>
      <p v-else-if="!documents.length" class="panel-state" role="status">
        {{ offset > 0 ? '这一页没有文档。' : '此知识库暂无文档。' }}
      </p>

      <div v-else class="contents-table" tabindex="0" role="region" aria-labelledby="documents-title">
        <table aria-labelledby="documents-title">
          <thead>
            <tr>
              <th scope="col">文档名称</th>
              <th scope="col">处理状态</th>
              <th scope="col">登记页数</th>
              <th scope="col">索引片段</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="doc in documents" :key="doc.id">
              <th scope="row">
                <button
                  class="preview-link"
                  type="button"
                  :aria-label="'预览：' + doc.original_file_name"
                  aria-haspopup="dialog"
                  @click="previewDocument = doc"
                >
                  <span>{{ doc.original_file_name }}</span>
                  <span class="preview-tag">预览</span>
                </button>
                <small class="mono">版本 v{{ doc.version }}</small>
              </th>
              <td>
                <span class="status-pill" :class="{ 'status-pill--fail': doc.status === 'failed' }">
                  {{ statusLabels[doc.status] ?? doc.status }}
                </span>
                <small v-if="doc.index_status">索引：{{ statusLabels[doc.index_status] ?? doc.index_status }}</small>
              </td>
              <td class="mono">{{ doc.page_count ?? '—' }}</td>
              <td class="mono">{{ doc.child_chunk_count ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <nav v-if="offset > 0 || offset + pageSize < total" class="pagination" aria-label="文档分页">
        <button
          class="secondary"
          type="button"
          :disabled="loading || offset === 0"
          @click="loadPage(offset - pageSize)"
        >
          上一页
        </button>
        <span class="mono" aria-live="polite">第 {{ Math.floor(offset / pageSize) + 1 }} 页</span>
        <button
          class="secondary"
          type="button"
          :disabled="loading || offset + pageSize >= total"
          @click="loadPage(offset + pageSize)"
        >
          下一页
        </button>
      </nav>
    </section>

    <DocumentPreviewDialog :kb-id="kbId" :document="previewDocument" @closed="previewDocument = null" />
  </section>
</template>

<style scoped>
.back,
.secondary {
  display: inline-flex;
  align-items: center;
  min-height: 36px;
  padding: 0 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 13px;
  font-weight: 600;
  text-decoration: none;
}

.back {
  margin-bottom: 14px;
}

.back:hover,
.secondary:enabled:hover {
  background: var(--color-brand-soft);
  border-color: var(--color-brand-border);
  color: var(--color-brand);
}

.secondary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.document-count {
  padding: 4px 10px;
  border: 1px solid var(--color-line);
  border-radius: 999px;
  background: var(--color-surface);
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 600;
}

.contents-panel {
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
  overflow: hidden;
}

.panel-heading,
.pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  padding: 12px clamp(14px, 2.5vw, 20px);
}

.panel-heading h2 {
  margin: 0;
  font-size: 15px;
  color: var(--color-ink);
}

.contents-table {
  max-inline-size: 100%;
  overflow: auto;
  border-block-start: 1px solid var(--color-line);
}

.contents-table:focus-visible {
  outline-offset: -3px;
}

table {
  inline-size: 100%;
  min-inline-size: 520px;
  border-collapse: collapse;
  font-size: 13px;
}

th,
td {
  text-align: start;
  padding: 12px clamp(14px, 2vw, 20px);
  vertical-align: top;
}

thead {
  background: var(--color-surface-subtle);
  color: var(--color-muted);
}

thead th {
  font-size: 11.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  border-bottom: 1px solid var(--color-line);
}

thead th:not(:first-child) {
  white-space: nowrap;
}

tbody tr + tr {
  border-block-start: 1px solid var(--color-line);
}

tbody tr:hover {
  background: var(--color-hover-row);
}

tbody th {
  overflow-wrap: anywhere;
  inline-size: 48%;
}

small {
  display: block;
  margin-block-start: 4px;
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 400;
}

.status-pill {
  display: inline-block;
  padding: 2px 8px;
  border: 1px solid var(--color-success-border);
  border-radius: 999px;
  color: var(--color-success);
  background: var(--color-success-soft);
  font-size: 11.5px;
  font-weight: 600;
}

.status-pill--fail {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.panel-state {
  margin: 0;
  padding: 18px clamp(14px, 2.5vw, 20px);
  color: var(--color-muted);
  border-block-start: 1px solid var(--color-line);
  font-size: 13.5px;
}

.pagination {
  justify-content: center;
  color: var(--color-muted);
  font-size: 13px;
  border-block-start: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
}

.preview-link {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  padding: 0;
  border: 0;
  color: var(--color-cobalt);
  background: transparent;
  text-align: start;
  font-weight: 700;
  overflow-wrap: anywhere;
}

.preview-link:hover span:first-child {
  text-decoration: underline;
}

.preview-tag {
  border: 1px solid var(--color-cobalt-border);
  border-radius: 4px;
  padding: 2px 7px;
  background: var(--color-cobalt-soft);
  color: var(--color-cobalt);
  font-size: 11px;
  font-weight: 600;
}
</style>
