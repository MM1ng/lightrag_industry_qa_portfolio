<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import type { DocumentSummary } from '../../types/api'
import DocumentActions from '../../components/admin/DocumentActions.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'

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
    error.value = cause instanceof ApiClientError ? cause.message : '文档列表暂时无法读取。'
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
    error.value = cause instanceof ApiClientError ? cause.message : '文档更新未完成。'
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
    error.value = cause instanceof ApiClientError ? cause.message : '文档删除未完成。'
  }
}

watch(kbId, load)
onMounted(load)
</script>

<template>
  <section class="admin-page">
    <div class="heading">
      <div>
        <span class="eyebrow">ADMIN / DOCUMENTS</span>
        <h1>文档与更新</h1>
        <p>当前知识库中的原始文档和索引状态。</p>
      </div>
      <label class="upload">
        <input ref="fileInput" type="file" accept="application/pdf" :disabled="uploadBusy" @change="upload" />
        {{ uploadBusy ? '上传中…' : (replacementId ? '选择替换 PDF' : '上传 PDF') }}
      </label>
    </div>

    <p v-if="!kbId" class="empty">请先在顶部选择知识库。</p>
    <p v-else-if="error" class="error" role="alert">{{ error }}</p>
    <div v-else-if="loading && !documents.length" class="empty" role="status">读取中…</div>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>文件</th>
            <th>状态</th>
            <th>页数</th>
            <th>Chunks</th>
            <th class="col-actions">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="doc in documents" :key="doc.id">
            <td>
              <strong class="doc-name">{{ doc.original_file_name }}</strong>
              <small class="mono">{{ doc.file_hash.slice(0, 12) }} · v{{ doc.version }}</small>
            </td>
            <td>
              <span class="pill" :class="{ 'pill--fail': doc.status === 'failed' }">{{ doc.status }}</span>
              <small>{{ doc.parse_status }} / {{ doc.index_status }}</small>
            </td>
            <td class="mono">{{ doc.page_count ?? '—' }}</td>
            <td class="mono">{{ doc.child_chunk_count ?? 0 }}</td>
            <td class="col-actions">
              <DocumentActions :document="doc" @replace="replaceDocument" @delete="pendingDelete = doc" />
            </td>
          </tr>
          <tr v-if="!documents.length">
            <td colspan="5" class="empty-cell">暂无文档。</td>
          </tr>
        </tbody>
      </table>
    </div>

    <ConfirmDialog
      :open="Boolean(pendingDelete)"
      title="删除这份文档？"
      :description="`将提交删除任务：${pendingDelete?.original_file_name ?? ''}。后端会保留任务状态并执行真实权限校验。`"
      confirm-label="确认删除"
      @cancel="pendingDelete = null"
      @confirm="deleteDocument"
    />
  </section>
</template>

<style scoped>
table {
  min-width: 680px;
}

.doc-name {
  display: block;
  color: var(--color-ink);
  font-weight: 700;
  overflow-wrap: anywhere;
}

td small {
  display: block;
  margin-top: 3px;
  color: var(--color-muted);
  font-size: 11.5px;
}

.pill {
  display: inline-block;
  padding: 2px 8px;
  border: 1px solid var(--color-success-border);
  border-radius: 999px;
  color: var(--color-success);
  background: var(--color-success-soft);
  font-size: 11.5px;
  font-weight: 600;
}

.pill--fail {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.col-actions {
  text-align: right;
  white-space: nowrap;
}

.empty-cell {
  padding: 24px 16px;
  text-align: center;
  color: var(--color-muted);
}
</style>
