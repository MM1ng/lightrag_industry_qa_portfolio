<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import type { UpdateJob } from '../../types/api'

const session = useSessionStore()
const client = new ApiClient('', () => session.adminToken)
const jobs = ref<UpdateJob[]>([])
const error = ref('')
const loading = ref(false)
const kbId = computed(() => session.activeKnowledgeBaseId)

function statusTone(status: string) {
  const s = status.toLowerCase()
  if (s === 'completed' || s === 'done' || s === 'succeeded') return 'success'
  if (s === 'failed' || s === 'error') return 'danger'
  return 'warn'
}

async function load() {
  if (!kbId.value) return
  loading.value = true
  error.value = ''
  try {
    jobs.value = await client.listUpdateJobs(kbId.value)
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : '任务列表暂时无法读取。'
  } finally {
    loading.value = false
  }
}

watch(kbId, load)
onMounted(load)
</script>

<template>
  <section class="admin-page">
    <div class="heading">
      <div>
        <span class="eyebrow">ADMIN / UPDATE JOBS</span>
        <h1>更新任务</h1>
        <p>跟踪文档解析、索引和 Generation 更新的安全状态。</p>
      </div>
      <button type="button" class="refresh" :disabled="loading || !kbId" @click="load">刷新任务</button>
    </div>

    <p v-if="!kbId" class="empty">请先在顶部选择知识库。</p>
    <p v-else-if="error" class="error" role="alert">{{ error }}</p>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>任务</th>
            <th>操作</th>
            <th>阶段</th>
            <th>状态</th>
            <th>重试</th>
            <th>错误码</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.job_id">
            <td>
              <strong class="job-id mono">{{ job.job_id.slice(0, 12) }}</strong>
              <small>{{ job.document_id || '知识库级任务' }}</small>
            </td>
            <td class="mono">{{ job.operation }}</td>
            <td class="mono">{{ job.current_stage || '—' }}</td>
            <td>
              <span class="status" :class="`status--${statusTone(job.status)}`">{{ job.status }}</span>
            </td>
            <td class="mono">{{ job.retry_count }}</td>
            <td class="mono" :class="{ 'error-code': Boolean(job.error_code) }">{{ job.error_code || '—' }}</td>
          </tr>
          <tr v-if="!jobs.length">
            <td colspan="6" class="empty-cell">暂无更新任务。</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
table {
  min-width: 680px;
}

.job-id {
  display: block;
  color: var(--color-ink);
  font-size: 12.5px;
}

td small {
  display: block;
  margin-top: 3px;
  color: var(--color-muted);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.status {
  display: inline-block;
  padding: 2px 8px;
  border: 1px solid var(--color-line);
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.status--success {
  border-color: var(--color-success-border);
  color: var(--color-success);
  background: var(--color-success-soft);
}

.status--warn {
  border-color: var(--color-amber-border);
  color: var(--color-amber);
  background: var(--color-amber-soft);
}

.status--danger {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.error-code {
  color: var(--color-danger);
  font-weight: 600;
}

.empty-cell {
  padding: 24px 16px;
  text-align: center;
  color: var(--color-muted);
}
</style>
