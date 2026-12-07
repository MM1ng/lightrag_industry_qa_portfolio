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
            <strong class="mono">{{ details[kb.id]?.active_vector_generation || t('adminKb.genUnset') }}</strong>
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
.kb-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(296px, 1fr));
  gap: 16px;
}

.kb-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 16px;
  padding: 20px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;
}

.kb-card:hover {
  border-color: var(--color-brand-border);
  transform: translateY(-2px);
}

.kb-card.active {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-focus), var(--shadow-panel);
}

.card-body {
  display: grid;
  gap: 14px;
}

.card-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
}

.status {
  padding: 2px 9px;
  border: 1px solid var(--color-amber-border);
  border-radius: var(--radius-pill);
  color: var(--color-amber);
  background: var(--color-amber-soft);
  font-weight: 600;
}

.status--ready {
  border-color: var(--color-success-border);
  color: var(--color-success);
  background: var(--color-success-soft);
}

.active-label {
  padding: 2px 9px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  color: var(--color-brand);
  background: var(--color-brand-soft);
  font-weight: 600;
}

.kb-id {
  margin-left: auto;
  color: var(--color-muted);
  font-size: 11px;
}

h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.kb-desc {
  margin: 4px 0 0;
  min-height: 38px;
  color: var(--color-muted);
  font-size: 13px;
  line-height: 1.55;
}

.metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  padding: 11px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  text-align: center;
}

.metrics b {
  display: block;
  color: var(--color-ink);
  font-size: 17px;
}

.metrics span {
  display: block;
  margin-top: 2px;
  color: var(--color-muted);
  font-size: 11px;
}

.generation-note {
  display: grid;
  gap: 3px;
  margin: 0;
  padding: 9px 12px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-control);
  background: var(--color-brand-soft);
}

.generation-note span {
  color: var(--color-brand);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

.generation-note strong {
  color: var(--color-ink);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.card-actions > * {
  flex: 1 1 115px;
}

.browse {
  display: inline-grid;
  place-items: center;
  min-height: 38px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-control);
  color: #ffffff;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
  text-decoration: none;
  font-size: 13px;
  font-weight: 600;
  transition: filter 0.15s ease;
}

.browse:hover {
  filter: brightness(1.06);
}
</style>
