<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import type { DocumentSummary } from '../../types/api'
import DocumentActions from '../../components/admin/DocumentActions.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'

const { t } = useI18n()

const session = useSessionStore()
const client = new ApiClient('', () => session.adminToken)
const documents = ref<DocumentSummary[]>([])
const error = ref('')
const loading = ref(false)
const uploadBusy = ref(false)
const pendingDelete = ref<DocumentSummary | null>(null)
const replacementId = ref<string | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const kbId = computed(() => session.activeKnowledgeBaseId)

async function load() {
  if (!kbId.value) return
  loading.value = true
  error.value = ''
  try {
    documents.value = await client.listDocuments(kbId.value)
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminDocs.errLoad')
  } finally {
    loading.value = false
  }
}

async function upload(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file || !kbId.value) return
  uploadBusy.value = true
  error.value = ''
  try {
    if (replacementId.value) await client.replaceDocument(kbId.value, replacementId.value, file)
    else await client.uploadDocument(kbId.value, file)
    replacementId.value = null
    await load()
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminDocs.errUpdate')
  } finally {
    uploadBusy.value = false
    if (fileInput.value) fileInput.value.value = ''
  }
}

function replaceDocument(documentId: string) {
  replacementId.value = documentId
  fileInput.value?.click()
}

async function deleteDocument() {
  if (!pendingDelete.value || !kbId.value) return
  try {
    await client.deleteDocument(kbId.value, pendingDelete.value.id)
    pendingDelete.value = null
    await load()
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminDocs.errDelete')
  }
}

// 状态胶囊色调：只影响小圆点颜色
function statusTone(status: string | null | undefined): 'success' | 'warning' | 'danger' | 'neutral' {
  if (!status) return 'neutral'
  if (['indexed', 'active', 'done', 'parsed'].includes(status)) return 'success'
  if (['pending', 'parsing', 'indexing', 'uploaded'].includes(status)) return 'warning'
  if (status === 'failed') return 'danger'
  return 'neutral'
}

watch(kbId, load)
onMounted(load)
</script>

<template>
  <section class="admin-page">
    <div class="heading">
      <div>
        <span class="eyebrow">{{ t('adminDocs.eyebrow') }}</span>
        <h1>{{ t('adminDocs.title') }}</h1>
        <p>{{ t('adminDocs.desc') }}</p>
      </div>
      <label class="upload">
        <input ref="fileInput" type="file" accept="application/pdf" :disabled="uploadBusy" @change="upload" />
        {{ uploadBusy ? t('adminDocs.uploading') : (replacementId ? t('adminDocs.selectReplace') : t('adminDocs.uploadPdf')) }}
      </label>
    </div>

    <p v-if="!kbId" class="empty">{{ t('adminDocs.selectKbFirst') }}</p>
    <p v-else-if="error" class="error" role="alert">{{ error }}</p>
    <div v-else-if="loading && !documents.length" class="empty" role="status">{{ t('adminDocs.loading') }}</div>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{{ t('adminDocs.colFile') }}</th>
            <th>{{ t('adminDocs.colStatus') }}</th>
            <th class="num">{{ t('adminDocs.colPages') }}</th>
            <th class="num">{{ t('adminDocs.colChunks') }}</th>
            <th class="col-actions">{{ t('adminDocs.colActions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="doc in documents" :key="doc.id">
            <td>
              <strong class="doc-name">{{ doc.original_file_name }}</strong>
              <small class="mono">{{ doc.file_hash.slice(0, 12) }} · v{{ doc.version }}</small>
            </td>
            <td>
              <span class="pill" :class="[`pill--${statusTone(doc.status)}`, { 'pill--fail': doc.status === 'failed' }]">{{ doc.status }}</span>
              <small class="mono">{{ doc.parse_status }} / {{ doc.index_status }}</small>
            </td>
            <td class="mono num">{{ doc.page_count ?? '—' }}</td>
            <td class="mono num">{{ doc.child_chunk_count ?? 0 }}</td>
            <td class="col-actions">
              <DocumentActions :document="doc" @replace="replaceDocument" @delete="pendingDelete = doc" />
            </td>
          </tr>
          <tr v-if="!documents.length">
            <td colspan="5" class="empty-cell">{{ t('adminDocs.empty') }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <ConfirmDialog
      :open="Boolean(pendingDelete)"
      :title="t('adminDocs.deleteTitle')"
      :description="t('adminDocs.deleteDesc', { name: pendingDelete?.original_file_name ?? '' })"
      :confirm-label="t('adminDocs.deleteConfirm')"
      @cancel="pendingDelete = null"
      @confirm="deleteDocument"
    />
  </section>
</template>

<style scoped>
/* Linear Issues 风格紧凑列表 */
table {
  min-width: 680px;
}

.table-wrap td {
  padding-block: 9px;
  vertical-align: middle;
}

.table-wrap th {
  padding-block: 8px;
  font-weight: 500;
}

.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

td.num {
  font-size: 12px;
}

.doc-name {
  display: block;
  color: var(--color-ink);
  font-weight: 500;
  overflow-wrap: anywhere;
}

td small {
  display: block;
  margin-top: 3px;
  color: var(--color-subtle);
  font-size: 11px;
}

/* 状态胶囊：小圆点 + 文字 */
.pill {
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

.pill::before {
  content: '';
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.pill--success::before {
  background: var(--color-success);
}

.pill--warning::before {
  background: var(--color-amber);
}

.pill--danger::before,
.pill--fail::before {
  background: var(--color-danger);
}

.pill--fail {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.col-actions {
  text-align: right;
  white-space: nowrap;
}

.empty-cell {
  padding: 28px 16px;
  text-align: center;
  color: var(--color-muted);
  font-size: 13px;
}
</style>
