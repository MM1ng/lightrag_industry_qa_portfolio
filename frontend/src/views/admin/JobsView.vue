<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import type { UpdateJob } from '../../types/api'

const { t } = useI18n()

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
    error.value = cause instanceof ApiClientError ? cause.message : t('adminJobs.errLoad')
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
        <span class="eyebrow">{{ t('adminJobs.eyebrow') }}</span>
        <h1>{{ t('adminJobs.title') }}</h1>
        <p>{{ t('adminJobs.desc') }}</p>
      </div>
      <button type="button" class="refresh" :disabled="loading || !kbId" @click="load">{{ t('adminJobs.refresh') }}</button>
    </div>

    <p v-if="!kbId" class="empty">{{ t('adminJobs.selectKbFirst') }}</p>
    <p v-else-if="error" class="error" role="alert">{{ error }}</p>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{{ t('adminJobs.colJob') }}</th>
            <th>{{ t('adminJobs.colOp') }}</th>
            <th>{{ t('adminJobs.colStage') }}</th>
            <th>{{ t('adminJobs.colStatus') }}</th>
            <th class="num">{{ t('adminJobs.colRetry') }}</th>
            <th>{{ t('adminJobs.colError') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.job_id">
            <td>
              <strong class="job-id mono">{{ job.job_id.slice(0, 12) }}</strong>
              <small>{{ job.document_id || t('adminJobs.kbLevelJob') }}</small>
            </td>
            <td class="mono">{{ job.operation }}</td>
            <td class="mono">{{ job.current_stage || '—' }}</td>
            <td>
              <span class="status" :class="`status--${statusTone(job.status)}`">{{ job.status }}</span>
            </td>
            <td class="mono num">{{ job.retry_count }}</td>
            <td class="mono" :class="{ 'error-code': Boolean(job.error_code) }">{{ job.error_code || '—' }}</td>
          </tr>
          <tr v-if="!jobs.length">
            <td colspan="6" class="empty-cell">{{ t('adminJobs.empty') }}</td>
          </tr>
        </tbody>
      </table>
    </div>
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

td.mono {
  font-size: 12px;
}

.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.job-id {
  display: block;
  color: var(--color-ink);
  font-size: 12px;
  font-weight: 500;
}

td small {
  display: block;
  margin-top: 3px;
  color: var(--color-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
  overflow-wrap: anywhere;
}

/* 状态胶囊：小圆点 + 文字 */
.status {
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

.status::before {
  content: '';
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.status--success::before {
  background: var(--color-success);
}

.status--warn::before {
  background: var(--color-amber);
}

.status--danger {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.status--danger::before {
  background: var(--color-danger);
}

.error-code {
  color: var(--color-danger);
  font-weight: 500;
}

.empty-cell {
  padding: 28px 16px;
  text-align: center;
  color: var(--color-muted);
  font-size: 13px;
}
</style>
