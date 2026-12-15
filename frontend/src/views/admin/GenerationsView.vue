<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import type { GenerationSummary } from '../../types/api'
import GenerationActions from '../../components/admin/GenerationActions.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import LifecycleTimeline from '../../components/admin/LifecycleTimeline.vue'

const { t } = useI18n()

const session = useSessionStore()
const client = new ApiClient('', () => session.adminToken)
const generations = ref<GenerationSummary[]>([])
const error = ref('')
const result = ref('')
const busy = ref(false)
const pending = ref<{ kind: 'promote' | 'rollback'; id: string } | null>(null)
const diff = ref('')
const kbId = computed(() => session.activeKnowledgeBaseId)

function statusTone(status: string) {
  const s = status.toLowerCase()
  if (s === 'active' || s === 'archived') return 'success'
  if (s === 'failed') return 'danger'
  return 'primary'
}

async function load() {
  if (!kbId.value) return
  error.value = ''
  try {
    generations.value = await client.listGenerations(kbId.value)
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminGens.errLoad')
  }
}

async function action(kind: 'validate' | 'promote' | 'rollback' | 'diff', id: string) {
  if (!kbId.value) return
  if (kind === 'promote' || kind === 'rollback') {
    pending.value = { kind, id }
    return
  }
  busy.value = true
  error.value = ''
  try {
    const response = kind === 'validate'
      ? await client.validateGeneration(kbId.value, id)
      : await client.diffGeneration(kbId.value, id)
    if (kind === 'diff') diff.value = JSON.stringify(response, null, 2)
    else result.value = t('adminGens.validateDone')
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminGens.errAction')
  } finally {
    busy.value = false
  }
}

async function confirmAction() {
  if (!pending.value || !kbId.value) return
  busy.value = true
  error.value = ''
  try {
    if (pending.value.kind === 'promote') await client.promoteGeneration(kbId.value, pending.value.id)
    else await client.rollbackGeneration(kbId.value, pending.value.id)
    result.value = pending.value.kind === 'promote' ? t('adminGens.promoteDone') : t('adminGens.rollbackDone')
    pending.value = null
    await load()
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminGens.errAction')
  } finally {
    busy.value = false
  }
}

watch(kbId, load)
onMounted(load)
</script>

<template>
  <section class="admin-page">
    <div class="heading">
      <div>
        <span class="eyebrow">{{ t('adminGens.eyebrow') }}</span>
        <h1>{{ t('adminGens.title') }}</h1>
        <p>{{ t('adminGens.desc') }}</p>
      </div>
      <button type="button" class="refresh" @click="load">{{ t('adminGens.refresh') }}</button>
    </div>

    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="result" class="success" role="status">{{ result }}</p>

    <p v-if="!kbId" class="empty">{{ t('adminGens.selectKbFirst') }}</p>
    <div v-else class="generation-list">
      <article v-for="generation in generations" :key="generation.id" class="generation">
        <div class="generation-main">
          <div class="generation-title">
            <strong class="mono">{{ generation.generation }}</strong>
            <span class="gen-badge" :class="`gen-badge--${statusTone(generation.status)}`">{{ generation.status }}</span>
          </div>
          <small class="gen-meta">{{ generation.backend }} · {{ generation.created_at || t('adminGens.createdUnknown') }}</small>
          <p v-if="generation.last_error" class="gen-error">{{ generation.last_error }}</p>
          <LifecycleTimeline :generation="generation" />
        </div>
        <GenerationActions :generation="generation" :busy="busy" @action="action" />
      </article>
      <div v-if="!generations.length" class="empty">{{ t('adminGens.empty') }}</div>
    </div>

    <pre v-if="diff" class="diff mono">{{ diff }}</pre>

    <ConfirmDialog
      :open="Boolean(pending)"
      :title="pending?.kind === 'promote' ? t('adminGens.promoteTitle') : t('adminGens.rollbackTitle')"
      :description="pending?.kind === 'promote' ? t('adminGens.promoteDesc') : t('adminGens.rollbackDesc')"
      :confirm-label="pending?.kind === 'promote' ? t('adminGens.promoteConfirm') : t('adminGens.rollbackConfirm')"
      @cancel="pending = null"
      @confirm="confirmAction"
    />
  </section>
</template>

<style scoped>
/* Issues 风格列表：单个面板 + 发丝线分隔的行 */
.generation-list {
  display: grid;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
  overflow: hidden;
}

.generation {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 14px 16px;
  transition: background-color 0.12s ease;
}

.generation + .generation {
  border-top: 1px solid var(--color-line);
}

.generation:hover {
  background: var(--color-hover-row);
}

.generation-list > .empty {
  border: 0;
  border-radius: 0;
  background: transparent;
}

.generation-main {
  flex: 1 1 auto;
  min-width: 0;
}

.generation-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

/* 代际 ID：等宽 */
.generation-title strong {
  font-size: 13px;
  font-weight: 500;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

/* 状态胶囊：小圆点 + 文字 */
.gen-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
}

.gen-badge::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.gen-badge--success::before {
  background: var(--color-success);
}

.gen-badge--primary::before {
  background: var(--color-brand);
}

.gen-badge--danger {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.gen-badge--danger::before {
  background: var(--color-danger);
}

.gen-meta {
  display: block;
  margin-top: 4px;
  color: var(--color-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
}

.gen-error {
  margin: 8px 0 0;
  padding: 7px 10px;
  border: 1px solid var(--color-danger-border);
  border-radius: var(--radius-control);
  background: var(--color-danger-soft);
  color: var(--color-danger);
  font-size: 12px;
  line-height: 1.5;
}

.diff {
  overflow: auto;
  margin-top: 16px;
  padding: 14px 16px;
  border: 1px solid var(--color-code-border);
  border-radius: var(--radius-panel);
  background: var(--color-code-bg);
  color: var(--color-code-ink);
  font-size: 12px;
  line-height: 1.6;
}

/* 成功提示：中性底 + 绿色圆点 */
.success {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 14px;
  padding: 9px 12px;
  border: 1px solid var(--color-success-border);
  border-radius: var(--radius-control);
  background: var(--color-success-soft);
  color: var(--color-success);
  font-size: 12.5px;
  font-weight: 500;
}

.success::before {
  content: '';
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-success);
}

.error {
  margin: 0 0 14px;
}

@media (max-width: 720px) {
  .generation {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
