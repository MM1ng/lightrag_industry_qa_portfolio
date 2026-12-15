<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import DocumentPreviewDialog from '../../components/admin/DocumentPreviewDialog.vue'
import { useI18n } from '../../i18n'
import type { DocumentSummary, KnowledgeBaseDetail } from '../../types/api'

const { t } = useI18n()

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

const statusLabels = computed<Record<string, string>>(() => ({
  pending: t('docStatus.pending'),
  parsing: t('docStatus.parsing'),
  parsed: t('docStatus.parsed'),
  indexing: t('docStatus.indexing'),
  indexed: t('docStatus.indexed'),
  failed: t('docStatus.failed'),
  inactive: t('docStatus.inactive'),
  active: t('docStatus.active'),
  uploaded: t('docStatus.uploaded'),
  deleted: t('docStatus.deleted'),
  done: t('docStatus.done'),
}))

// 状态胶囊色调：仅决定小圆点颜色，不改变文案
function statusTone(status: string | null | undefined): 'success' | 'warning' | 'danger' | 'neutral' {
  if (!status) return 'neutral'
  if (['indexed', 'active', 'done', 'parsed'].includes(status)) return 'success'
  if (['pending', 'parsing', 'indexing', 'uploaded'].includes(status)) return 'warning'
  if (status === 'failed') return 'danger'
  return 'neutral'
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
      ? t('adminContents.errAuth')
      : status === 404
        ? t('adminContents.errNotFound')
        : t('adminContents.errOther')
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
    <RouterLink class="back" to="/admin/knowledge-bases">{{ t('adminContents.back') }}</RouterLink>

    <header class="heading">
      <div>
        <span class="eyebrow">{{ t('adminContents.eyebrow') }}</span>
        <h1>{{ knowledgeBase?.name ?? t('adminContents.fallbackTitle') }}</h1>
        <p>{{ knowledgeBase?.description || t('adminContents.fallbackDesc') }}</p>
      </div>
      <span v-if="knowledgeBase" class="document-count">{{ t('adminContents.totalCount', { total }) }}</span>
    </header>

    <section class="contents-panel" aria-labelledby="documents-title">
      <div class="panel-heading">
        <h2 id="documents-title">{{ t('adminContents.panelTitle') }}</h2>
      </div>

      <p v-if="loading" class="panel-state" role="status">{{ t('adminContents.loading') }}</p>
      <div v-else-if="error" class="panel-state">
        <p class="error" role="alert">{{ error }}</p>
        <button class="secondary" type="button" @click="loadPage(offset)">{{ t('topbar.retry') }}</button>
      </div>
      <p v-else-if="!documents.length" class="panel-state" role="status">
        {{ offset > 0 ? t('adminContents.emptyPage') : t('adminContents.emptyAll') }}
      </p>

      <div v-else class="contents-table" tabindex="0" role="region" aria-labelledby="documents-title">
        <table aria-labelledby="documents-title">
          <thead>
            <tr>
              <th scope="col">{{ t('adminContents.colName') }}</th>
              <th scope="col">{{ t('adminContents.colStatus') }}</th>
              <th scope="col" class="num">{{ t('adminContents.colPages') }}</th>
              <th scope="col" class="num">{{ t('adminContents.colChunks') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="doc in documents" :key="doc.id">
              <th scope="row">
                <button
                  class="preview-link"
                  type="button"
                  :aria-label="t('adminContents.previewAria', { name: doc.original_file_name })"
                  aria-haspopup="dialog"
                  @click="previewDocument = doc"
                >
                  <span>{{ doc.original_file_name }}</span>
                  <span class="preview-tag">{{ t('adminContents.previewTag') }}</span>
                </button>
                <small class="mono">{{ t('adminContents.version', { version: doc.version }) }}</small>
              </th>
              <td>
                <span class="status-pill" :class="[`status-pill--${statusTone(doc.status)}`, { 'status-pill--fail': doc.status === 'failed' }]">
                  {{ statusLabels[doc.status] ?? doc.status }}
                </span>
                <small v-if="doc.index_status">{{ t('adminContents.indexLabel', { status: statusLabels[doc.index_status] ?? doc.index_status }) }}</small>
              </td>
              <td class="mono num">{{ doc.page_count ?? '—' }}</td>
              <td class="mono num">{{ doc.child_chunk_count ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <nav v-if="offset > 0 || offset + pageSize < total" class="pagination" :aria-label="t('adminContents.paginationAria')">
        <button
          class="secondary"
          type="button"
          :disabled="loading || offset === 0"
          @click="loadPage(offset - pageSize)"
        >
          {{ t('adminContents.prevPage') }}
        </button>
        <span class="mono" aria-live="polite">{{ t('adminContents.pageNum', { page: Math.floor(offset / pageSize) + 1 }) }}</span>
        <button
          class="secondary"
          type="button"
          :disabled="loading || offset + pageSize >= total"
          @click="loadPage(offset + pageSize)"
        >
          {{ t('adminContents.nextPage') }}
        </button>
      </nav>
    </section>

    <DocumentPreviewDialog :kb-id="kbId" :document="previewDocument" @closed="previewDocument = null" />
  </section>
</template>

<style scoped>
/* 次级按钮与返回链接：Linear 细边框控件 */
.back,
.secondary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 30px;
  padding: 0 11px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  font-size: 12.5px;
  font-weight: 500;
  text-decoration: none;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.back {
  margin-bottom: 14px;
  border-color: transparent;
  background: transparent;
  box-shadow: none;
  padding-left: 6px;
  color: var(--color-muted);
}

.back:hover,
.secondary:enabled:hover {
  background: var(--color-surface-muted);
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.back:hover {
  border-color: transparent;
  background: var(--color-hover-row);
}

.secondary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.document-count {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 11.5px;
  font-weight: 500;
}

/* Issues 风格面板 */
.contents-panel {
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
  overflow: hidden;
}

.panel-heading,
.pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  padding: 10px 16px;
}

.panel-heading h2 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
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
  padding: 9px 16px;
  vertical-align: middle;
}

thead {
  background: var(--color-surface-subtle);
  color: var(--color-muted);
}

thead th {
  padding-block: 8px;
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  border-bottom: 1px solid var(--color-line);
  white-space: nowrap;
}

.num {
  text-align: end;
  font-variant-numeric: tabular-nums;
}

td.num {
  color: var(--color-ink-secondary);
  font-size: 12px;
}

tbody tr + tr {
  border-block-start: 1px solid var(--color-line);
}

tbody tr {
  transition: background-color 0.12s ease;
}

tbody tr:hover {
  background: var(--color-hover-row);
}

tbody th {
  overflow-wrap: anywhere;
  inline-size: 52%;
  font-weight: 500;
}

small {
  display: block;
  margin-block-start: 3px;
  color: var(--color-subtle);
  font-size: 11px;
  font-weight: 400;
}

/* 状态胶囊：小圆点 + 文字 */
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: transparent;
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.status-pill::before {
  content: '';
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.status-pill--success::before {
  background: var(--color-success);
}

.status-pill--warning::before {
  background: var(--color-amber);
}

.status-pill--danger::before,
.status-pill--fail::before {
  background: var(--color-danger);
}

.status-pill--fail {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.panel-state {
  margin: 0;
  padding: 18px 16px;
  color: var(--color-muted);
  border-block-start: 1px solid var(--color-line);
  font-size: 13px;
}

.panel-state .error {
  margin-bottom: 10px;
}

.pagination {
  justify-content: center;
  color: var(--color-muted);
  font-size: 12px;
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
  color: var(--color-ink);
  background: transparent;
  text-align: start;
  font-size: 13px;
  font-weight: 500;
  overflow-wrap: anywhere;
}

.preview-link:hover span:first-child {
  color: var(--color-brand);
}

/* 预览标签：仅在悬停行时显现 */
.preview-tag {
  display: inline-flex;
  align-items: center;
  height: 18px;
  padding: 0 6px;
  border: 1px solid var(--color-line-strong);
  border-radius: 5px;
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 500;
  opacity: 0;
  transition: opacity 0.12s ease;
}

tbody tr:hover .preview-tag,
.preview-link:focus-visible .preview-tag {
  opacity: 1;
}

@media (hover: none) {
  .preview-tag {
    opacity: 1;
  }
}
</style>
