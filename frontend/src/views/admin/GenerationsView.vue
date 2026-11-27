<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import type { GenerationSummary } from '../../types/api'
import GenerationActions from '../../components/admin/GenerationActions.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import LifecycleTimeline from '../../components/admin/LifecycleTimeline.vue'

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
    error.value = cause instanceof ApiClientError ? cause.message : 'Generation 列表暂时无法读取。'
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
    else result.value = '验证结果已返回。'
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : 'Generation 操作未完成。'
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
    result.value = `${pending.value.kind === 'promote' ? 'Promote' : 'Rollback'} 已提交。`
    pending.value = null
    await load()
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : 'Generation 操作未完成。'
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
        <span class="eyebrow">ADMIN / GENERATIONS</span>
        <h1>Generation 生命周期</h1>
        <p>验证、提升、回滚和比较索引代际；所有危险动作都需要二次确认。</p>
      </div>
      <button type="button" class="refresh" @click="load">刷新</button>
    </div>

    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="result" class="success" role="status">{{ result }}</p>

    <p v-if="!kbId" class="empty">请先选择知识库。</p>
    <div v-else class="generation-list">
      <article v-for="generation in generations" :key="generation.id" class="generation">
        <div class="generation-main">
          <div class="generation-title">
            <strong class="mono">{{ generation.generation }}</strong>
            <span class="gen-badge" :class="`gen-badge--${statusTone(generation.status)}`">{{ generation.status }}</span>
          </div>
          <small class="gen-meta">{{ generation.backend }} · {{ generation.created_at || '创建时间未知' }}</small>
          <p v-if="generation.last_error" class="gen-error">{{ generation.last_error }}</p>
          <LifecycleTimeline :generation="generation" />
        </div>
        <GenerationActions :generation="generation" :busy="busy" @action="action" />
      </article>
      <div v-if="!generations.length" class="empty">暂无 Generation。</div>
    </div>

    <pre v-if="diff" class="diff mono">{{ diff }}</pre>

    <ConfirmDialog
      :open="Boolean(pending)"
      :title="pending?.kind === 'promote' ? '提升这个 Generation？' : '回滚到这个 Generation？'"
      :description="pending?.kind === 'promote' ? '提升会改变当前知识库的活动指针，请确认校验结果和影响范围。' : '回滚会改变当前知识库的活动指针，请确认这是经过验证的安全代际。'"
      :confirm-label="pending?.kind === 'promote' ? '确认 Promote' : '确认 Rollback'"
      @cancel="pending = null"
      @confirm="confirmAction"
    />
  </section>
</template>

<style scoped>
.generation-list {
  display: grid;
  gap: 12px;
}

.generation {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 18px 20px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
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

.generation-title strong {
  font-size: 14.5px;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.gen-badge {
  padding: 2px 8px;
  border: 1px solid var(--color-line);
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.gen-badge--success {
  border-color: var(--color-success-border);
  color: var(--color-success);
  background: var(--color-success-soft);
}

.gen-badge--primary {
  border-color: var(--color-cobalt-border);
  color: var(--color-cobalt);
  background: var(--color-cobalt-soft);
}

.gen-badge--danger {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.gen-meta {
  display: block;
  margin-top: 5px;
  color: var(--color-muted);
  font-size: 12px;
}

.gen-error {
  margin: 8px 0 0;
  padding: 8px 10px;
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
  padding: 16px;
  border: 1px solid var(--color-code-border);
  border-radius: var(--radius-panel);
  background: var(--color-code-bg);
  color: var(--color-code-ink);
  font-size: 12px;
  line-height: 1.6;
}

.success {
  margin: 0 0 14px;
  padding: 12px 14px;
  border: 1px solid var(--color-success-border);
  border-radius: var(--radius-control);
  background: var(--color-success-soft);
  color: var(--color-success);
  font-size: 13px;
  font-weight: 600;
}

@media (max-width: 720px) {
  .generation {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
