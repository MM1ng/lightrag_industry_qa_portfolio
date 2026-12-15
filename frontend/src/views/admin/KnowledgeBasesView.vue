<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import type { KnowledgeBase, KnowledgeBaseDetail } from '../../types/api'

const { t } = useI18n()

const session = useSessionStore()
const client = new ApiClient('', () => session.adminToken)
const items = ref<KnowledgeBase[]>([])
const details = ref<Record<string, KnowledgeBaseDetail>>({})
const error = ref('')
const loading = ref(false)

async function load() {
  loading.value = true
  error.value = ''
  try {
    items.value = await client.listKnowledgeBases()
    const loaded = await Promise.all(
      items.value.map(async (item) => {
        try {
          return [item.id, await client.getKnowledgeBase(item.id)] as const
        } catch {
          return null
        }
      }),
    )
    details.value = Object.fromEntries(
      loaded.filter((item): item is readonly [string, KnowledgeBaseDetail] => item !== null),
    )
  } catch (cause) {
    error.value = cause instanceof ApiClientError ? cause.message : t('adminKb.loadError')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <section class="admin-page">
    <div class="heading">
      <div>
        <span class="eyebrow">{{ t('adminKb.eyebrow') }}</span>
        <h1>{{ t('adminKb.title') }}</h1>
        <p>{{ t('adminKb.desc') }}</p>
      </div>
      <button type="button" class="refresh" @click="load">{{ t('adminKb.refresh') }}</button>
    </div>

    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-else-if="loading" class="empty" role="status">{{ t('adminKb.loading') }}</div>

    <div v-else class="kb-grid">
      <article
        v-for="kb in items"
        :key="kb.id"
        class="kb-card"
        :class="{ active: session.activeKnowledgeBaseId === kb.id }"
      >
        <div class="card-body">
          <div class="card-top">
            <span class="status" :class="{ 'status--ready': kb.status === 'ready' }">{{ kb.status }}</span>
            <span v-if="session.activeKnowledgeBaseId === kb.id" class="active-label">{{ t('adminKb.activeBadge') }}</span>
            <span class="mono kb-id">{{ kb.id.slice(0, 8) }}</span>
          </div>

          <div>
            <h2>{{ kb.name }}</h2>
            <p class="kb-desc">{{ kb.description || t('adminKb.noDesc') }}</p>
          </div>

          <div class="metrics">
            <div>
              <b class="mono">{{ kb.document_count }}</b>
              <span>{{ t('adminKb.docsMetric') }}</span>
            </div>
            <div>
              <b class="mono">{{ kb.active_document_count ?? 0 }}</b>
              <span>{{ t('adminKb.activeDocsMetric') }}</span>
            </div>
            <div>
              <b class="mono">{{ kb.chunk_count ?? 0 }}</b>
              <span>{{ t('adminKb.chunksMetric') }}</span>
            </div>
          </div>

          <p class="generation-note">
            <span class="mono">Active Generation</span>
            <strong class="mono" :title="details[kb.id]?.active_vector_generation || undefined">{{ details[kb.id]?.active_vector_generation || t('adminKb.genUnset') }}</strong>
          </p>
        </div>

        <div class="card-actions">
          <RouterLink
            class="browse"
            :to="{ name: 'admin-kb-contents', params: { kbId: kb.id } }"
            :aria-label="t('adminKb.browseAria', { name: kb.name })"
          >
            {{ t('adminKb.browseContents') }}
          </RouterLink>
          <button type="button" class="select" @click="session.selectKnowledgeBase(kb.id)">
            {{ session.activeKnowledgeBaseId === kb.id ? t('adminKb.selected') : t('adminKb.selectBtn') }}
          </button>
        </div>
      </article>

      <div v-if="!items.length" class="empty">{{ t('adminKb.empty') }}</div>
    </div>
  </section>
</template>

<style scoped>
/* 知识库卡片网格：细边框卡片 + 顶部微高光 */
.kb-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 12px;
}

.kb-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 14px;
  padding: 16px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight);
  transition: border-color 0.14s ease, background-color 0.14s ease;
}

.kb-card:hover {
  border-color: var(--color-line-hover);
  background: var(--color-surface-elevated);
}

/* 当前选中：品牌描边，克制不发光 */
.kb-card.active {
  border-color: var(--color-brand-border);
  box-shadow: var(--color-inner-highlight), 0 0 0 1px var(--color-brand-border);
}

.card-body {
  display: grid;
  gap: 12px;
}

.card-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 11.5px;
}

/* 状态胶囊：小圆点 + 文字 */
.status,
.active-label {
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
}

.status::before,
.active-label::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-amber);
}

.status--ready::before {
  background: var(--color-success);
}

.active-label::before {
  background: var(--color-brand);
}

.kb-id {
  margin-left: auto;
  color: var(--color-subtle);
  font-size: 11px;
}

h2 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.kb-desc {
  margin: 4px 0 0;
  min-height: 36px;
  color: var(--color-muted);
  font-size: 12.5px;
  line-height: 1.5;
}

/* 指标：三列等宽数字，左对齐，发丝线分隔 */
.metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.metrics > div {
  padding: 8px 10px;
}

.metrics > div + div {
  border-left: 1px solid var(--color-line);
}

.metrics b {
  display: block;
  color: var(--color-ink);
  font-size: 16px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
}

.metrics span {
  display: block;
  margin-top: 1px;
  color: var(--color-muted);
  font-size: 11px;
}

.generation-note {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  padding: 0;
  font-size: 11.5px;
}

.generation-note span {
  flex: none;
  color: var(--color-subtle);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.generation-note strong {
  min-width: 0;
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
  text-align: right;
  /* 代际哈希单行省略，完整值见悬停提示，避免换行后只剩 1 个字符 */
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--color-line);
}

.card-actions > * {
  flex: 1 1 110px;
}

/* 高对比反色主操作 */
.browse {
  display: inline-grid;
  place-items: center;
  min-height: 32px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-control);
  color: var(--color-cta-ink);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  text-decoration: none;
  font-size: 12.5px;
  font-weight: 500;
  transition: background-color 0.14s ease;
}

.browse:hover {
  background: var(--color-cta-hover);
}

.card-actions .select {
  min-height: 32px;
}
</style>
