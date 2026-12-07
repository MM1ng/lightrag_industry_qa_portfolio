<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiClientError, apiClient } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import type { DocumentSource, Evidence } from '../../types/api'

const { t } = useI18n()

const props = defineProps<{ visible: boolean; evidence: Evidence[]; selectedCitationId: string | null }>()
const emit = defineEmits<{ close: []; select: [citationId: string] }>()
const session = useSessionStore()

const selected = computed(
  () => props.evidence.find((item) => item.citation_id === props.selectedCitationId) ?? props.evidence[0] ?? null,
)
const sourceState = ref<'empty' | 'loading' | 'success' | 'error'>('empty')
const source = ref<DocumentSource | null>(null)
const sourceError = ref('')
let latestRequestSeq = 0
let activeController: AbortController | null = null

function cancelPendingSource() {
  latestRequestSeq += 1
  activeController?.abort()
  activeController = null
}

const contextSegments = computed(() => {
  const context = source.value?.page_context ?? ''
  const excerpt = selected.value?.excerpt?.trim() ?? ''
  if (!context || !excerpt) return context ? [{ text: context, highlighted: false }] : []
  const segments: Array<{ text: string; highlighted: boolean }> = []
  let cursor = 0
  while (cursor < context.length) {
    const matchIndex = context.indexOf(excerpt, cursor)
    if (matchIndex < 0) {
      segments.push({ text: context.slice(cursor), highlighted: false })
      break
    }
    if (matchIndex > cursor) segments.push({ text: context.slice(cursor, matchIndex), highlighted: false })
    segments.push({ text: excerpt, highlighted: true })
    cursor = matchIndex + excerpt.length
  }
  return segments
})

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.visible) emit('close')
}

const canLookupSource = computed(() =>
  Boolean(session.activeKnowledgeBaseId && selected.value?.document_id && selected.value?.page),
)

async function loadSource() {
  cancelPendingSource()
  source.value = null
  sourceError.value = ''
  if (!props.visible || !selected.value) {
    sourceState.value = 'empty'
    return
  }
  if (!canLookupSource.value || !session.activeKnowledgeBaseId || !selected.value.document_id) {
    sourceState.value = 'error'
    sourceError.value = t('drawer.sourceErrorDefault')
    return
  }
  const requestSeq = latestRequestSeq
  const controller = new AbortController()
  activeController = controller
  sourceState.value = 'loading'
  try {
    const loaded = await apiClient.getDocumentSource({
      kbId: session.activeKnowledgeBaseId,
      documentId: selected.value.document_id,
      page: selected.value.page,
      generationId: selected.value.generation_id,
      evidenceId: selected.value.evidence_id,
      excerpt: selected.value.excerpt,
      signal: controller.signal,
    })
    if (requestSeq !== latestRequestSeq || controller.signal.aborted) return
    source.value = loaded
    sourceState.value = 'success'
  } catch (cause) {
    if (requestSeq !== latestRequestSeq || controller.signal.aborted) return
    sourceState.value = 'error'
    if (cause instanceof ApiClientError) {
      if (cause.code === 'SOURCE_DOCUMENT_NOT_FOUND') sourceError.value = t('drawer.sourceErrorNotFound')
      else if (cause.code === 'SOURCE_FORBIDDEN') sourceError.value = t('drawer.sourceErrorForbidden')
      else if (cause.code === 'SOURCE_PAGE_NOT_FOUND' || cause.code === 'SOURCE_PAGE_INVALID') sourceError.value = t('drawer.sourceErrorPage')
      else sourceError.value = cause.message
    } else {
      sourceError.value = t('drawer.sourceErrorDefault')
    }
  } finally {
    if (activeController === controller) {
      activeController = null
    }
  }
}

watch(
  () => [props.visible, props.selectedCitationId, selected.value?.evidence_id, session.activeKnowledgeBaseId],
  () => { void loadSource() },
  { immediate: true },
)
onMounted(() => window.addEventListener('keydown', handleKeydown))
onBeforeUnmount(() => {
  cancelPendingSource()
  window.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div v-if="visible" class="drawer-layer">
      <button type="button" class="drawer-backdrop" :aria-label="t('drawer.closeBackdrop')" @click="emit('close')" />
      <aside class="evidence-drawer" :aria-label="t('drawer.aria')" role="dialog">
        <header class="drawer-header">
          <div>
            <span class="drawer-kicker mono">{{ t('drawer.kicker') }}</span>
            <h2>{{ t('drawer.title') }}</h2>
          </div>
          <div class="header-actions">
            <span v-if="selected" class="header-page mono">{{ t('drawer.pageBadge', { page: selected.page }) }}</span>
            <button type="button" class="close" :aria-label="t('drawer.close')" @click="emit('close')">×</button>
          </div>
        </header>

        <div class="drawer-main">
          <div v-if="selected" class="evidence-content">
            <div class="evidence-badges">
              <span class="relevance">{{ selected.relevance_label || t('drawer.relevanceDefault') }}</span>
              <span v-if="selected.section_path?.length" class="page-chip">{{ selected.section_path.join(' / ') }}</span>
            </div>

            <h3>{{ selected.document_name }}</h3>
            <p class="page-label">
              {{ t('drawer.pageBadge', { page: selected.page }) }}
            </p>
            <p v-if="source?.generation_id || source?.document_version" class="page-label mono">
              {{ t('drawer.versionMeta', { gen: source?.generation_id || selected.generation_id || t('drawer.currentVersion'), docVer: source?.document_version ?? '—' }) }}
            </p>

            <blockquote>{{ selected.excerpt || t('drawer.noExcerpt') }}</blockquote>

            <div class="source-panel" :class="`source-panel--${sourceState}`">
              <div v-if="sourceState === 'loading'">{{ t('drawer.loadingSource') }}</div>
              <div v-else-if="sourceState === 'success' && source" class="source-result">
                <strong>{{ source.source_available ? t('drawer.sourceAvailable') : t('drawer.sourceUnavailable') }}</strong>
                <p v-if="source.page_context" class="page-context" :aria-label="t('drawer.pageContextAria')">
                  <template v-for="(segment, index) in contextSegments" :key="`${segment.text}-${index}`">
                    <mark v-if="segment.highlighted" class="source-highlight">{{ segment.text }}</mark>
                    <span v-else>{{ segment.text }}</span>
                  </template>
                </p>
                <p v-else-if="source.unavailable_reason">{{ source.unavailable_reason }}</p>
                <p v-else>{{ t('drawer.noPageContext') }}</p>
                <a
                  v-if="source.source_available && source.source_url"
                  class="context-button"
                  :href="source.source_url"
                  target="_blank"
                  rel="noreferrer"
                >
                  {{ t('drawer.openPdf') }} <span>{{ t('drawer.openPdfPage', { page: source.page }) }}</span>
                </a>
              </div>
              <div v-else class="source-result">
                <strong>{{ t('drawer.sourceUnavailable') }}</strong>
                <p>{{ sourceError || t('drawer.sourceFallback') }}</p>
                <button type="button" class="context-button" @click="loadSource">{{ t('topbar.retry') }}</button>
              </div>
            </div>

            <div v-if="evidence.length > 1" class="evidence-switch">
              <span>{{ t('drawer.sameAnswerEvidence') }}</span>
              <button
                v-for="item in evidence"
                :key="item.evidence_id"
                type="button"
                :class="{ active: item.evidence_id === selected?.evidence_id }"
                @click="emit('select', item.citation_id || '')"
              >
                {{ item.citation_id }}
              </button>
            </div>
          </div>

          <div v-else class="drawer-empty">
            <strong>{{ t('drawer.emptyTitle') }}</strong>
            <p>{{ t('drawer.emptyDesc') }}</p>
          </div>
        </div>
      </aside>
    </div>
  </Teleport>
</template>

<style scoped>
.drawer-layer {
  position: fixed;
  z-index: 25;
  inset: 0;
  display: flex;
  justify-content: flex-end;
}

.drawer-backdrop {
  position: absolute;
  inset: 0;
  width: 100%;
  border: 0;
  background: var(--color-backdrop);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}

.evidence-drawer {
  position: relative;
  display: flex;
  flex-direction: column;
  width: min(520px, 100%);
  height: 100%;
  border-left: 1px solid var(--color-line-strong);
  background: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.drawer-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 18px 22px;
  border-bottom: 1px solid var(--color-line);
  background: var(--color-surface-glass);
  backdrop-filter: blur(12px);
}

.drawer-kicker {
  display: block;
  color: var(--color-brand);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.1em;
}

h2 {
  margin: 3px 0 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--color-ink);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.header-page {
  padding: 4px 10px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 11.5px;
  font-weight: 700;
}

.close {
  display: inline-grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--color-line-strong);
  border-radius: 50%;
  color: var(--color-muted);
  background: var(--color-surface);
  font-size: 19px;
  line-height: 1;
}

.close:hover {
  border-color: var(--color-brand-border);
  color: var(--color-brand);
  background: var(--color-brand-soft);
}

.drawer-main {
  flex: 1;
  min-width: 0;
  overflow: auto;
  padding: 20px 22px 28px;
}

.evidence-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.relevance {
  display: inline-block;
  padding: 3px 10px;
  border: 1px solid var(--color-success-border);
  border-radius: var(--radius-pill);
  color: var(--color-success);
  background: var(--color-success-soft);
  font-size: 11.5px;
  font-weight: 600;
}

.page-chip {
  padding: 3px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font-size: 11.5px;
  font-weight: 600;
}

h3 {
  margin: 14px 0 4px;
  font-size: 16px;
  line-height: 1.45;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.page-label {
  margin: 2px 0 0;
  color: var(--color-muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

blockquote {
  margin: 16px 0;
  padding: 13px 15px;
  border: 1px solid var(--color-brand-border);
  border-radius: 12px;
  color: var(--color-ink);
  background: var(--color-brand-soft);
  font-size: 14px;
  line-height: 1.75;
}

.source-panel {
  padding: 14px 16px;
  border: 1px solid var(--color-line);
  border-radius: 12px;
  background: var(--color-surface-subtle);
  font-size: 13px;
  line-height: 1.7;
}

.source-result {
  display: grid;
  gap: 10px;
}

.source-panel--error {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
}

.source-panel p {
  margin: 0;
  color: var(--color-ink-secondary);
}

.page-context {
  white-space: pre-wrap;
  font-size: 12.5px;
  line-height: 1.8;
}

.source-highlight {
  padding: 1px 4px;
  border-radius: 4px;
  color: var(--color-highlight-ink);
  background: var(--color-highlight-bg);
  box-shadow: 0 0 0 1px var(--color-highlight-ring);
}

.context-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: fit-content;
  min-height: 36px;
  padding: 0 16px;
  border: 0;
  border-radius: var(--radius-pill);
  color: #ffffff;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
  text-decoration: none;
  font-size: 12.5px;
  font-weight: 600;
}

.context-button:hover {
  filter: brightness(1.06);
}

.context-button span {
  margin-left: 6px;
  font-size: 11px;
  opacity: 0.92;
}

.evidence-switch {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 22px;
  padding-top: 16px;
  border-top: 1px solid var(--color-line);
  color: var(--color-muted);
  font-size: 12px;
}

.evidence-switch span {
  width: 100%;
  font-weight: 600;
}

.evidence-switch button {
  min-width: 40px;
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 600;
}

.evidence-switch button:hover {
  border-color: var(--color-brand-border);
  color: var(--color-brand);
  background: var(--color-brand-soft);
}

.evidence-switch button.active {
  color: #ffffff;
  border-color: transparent;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
}

.drawer-empty {
  padding: 16px;
  border: 1px solid var(--color-amber-border);
  border-radius: 12px;
  background: var(--color-amber-soft);
  line-height: 1.65;
}

.drawer-empty p {
  margin: 6px 0 0;
  color: var(--color-ink-secondary);
  font-size: 13px;
}

@media (max-width: 1199px) {
  .evidence-drawer {
    width: min(460px, 100%);
  }
}

@media (max-width: 640px) {
  .drawer-layer {
    align-items: flex-end;
  }

  .evidence-drawer {
    width: 100%;
    height: min(82vh, 660px);
    border-top: 1px solid var(--color-line-strong);
    border-left: 0;
    border-radius: 20px 20px 0 0;
  }

  .drawer-header,
  .drawer-main {
    padding: 16px;
  }
}
</style>
