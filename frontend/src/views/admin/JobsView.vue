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
            <th>{{ t('adminJobs.colRetry') }}</th>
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
            <td class="mono">{{ job.retry_count }}</td>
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
