<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiClientError, apiClient } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import type { DocumentSource, Evidence } from '../../types/api'

const { t } = useI18n()

const props = defineProps<{ visible: boolean; evidence: Evidence[]; selectedCitationId: string | null; docked?: boolean; dockedWidth?: number }>()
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
  const range = findExcerptRange(context, excerpt)
  if (!range) return [{ text: context, highlighted: false }]
  const [start, end] = range
  return [
    { text: context.slice(0, start), highlighted: false },
    { text: context.slice(start, end), highlighted: true },
    { text: context.slice(end), highlighted: false },
  ].filter((segment) => segment.text)
})

/**
 * PDF 抽取的页面上下文与引用摘录常在空格、换行上不一致，
 * 因此先做精确匹配，再忽略空白匹配，最后用摘录开头片段定位。
 */
function findExcerptRange(context: string, excerpt: string): [number, number] | null {
  const exact = context.indexOf(excerpt)
  if (exact >= 0) return [exact, exact + excerpt.length]
  // 忽略空白、表格分隔符与 Markdown 记号，并把全角/半角标点视为同一字符
  const chars = Array.from(excerpt.replace(/[\s|*#`]+/g, ''))
  if (chars.length < 4) return null
  const equivalents: Record<string, string> = {
    '(': '(（', ')': ')）', '（': '(（', '）': ')）',
    ':': ':：', '：': ':：', ',': ',，', '，': ',，',
    ';': ';；', '；': ';；', '!': '!！', '！': '!！', '?': '?？', '？': '?？',
    '-': '-－—–', '－': '-－—–', '—': '-－—–', '–': '-－—–',
  }
  const escape = (value: string) => value.replace(/[.*+?^${}()|[\]\\-]/g, '\\$&')
  const token = (ch: string) => (equivalents[ch] ? `[${escape(equivalents[ch])}]` : escape(ch))
  const build = (list: string[]) => new RegExp(list.map(token).join('[\\s|*#`]*'))
  const full = build(chars).exec(context)
  if (full) return [full.index, full.index + full[0].length]
  // 退化：用滑动窗口找到第一段能对上的片段，从那里起高亮约摘录长度
  const windowSize = Math.min(14, chars.length)
  for (let offset = 0; offset + windowSize <= chars.length; offset += 7) {
    const hit = build(chars.slice(offset, offset + windowSize)).exec(context)
    if (hit) {
      const remaining = chars.length - offset
      return [hit.index, Math.min(context.length, hit.index + Math.max(hit[0].length, Math.round(remaining * 1.1)))]
    }
  }
  return null
}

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
  <Teleport to="body" :disabled="Boolean(docked)">
    <div v-if="visible" :class="docked ? 'drawer-docked' : 'drawer-layer'">
      <button v-if="!docked" type="button" class="drawer-backdrop" :aria-label="t('drawer.closeBackdrop')" @click="emit('close')" />
      <aside
        class="evidence-drawer"
        :class="{ 'evidence-drawer--docked': docked }"
        :style="docked && dockedWidth ? { width: `${dockedWidth}px` } : undefined"
        :aria-label="t('drawer.aria')"
        role="dialog"
      >
        <header class="drawer-header">
          <div>
            <span class="drawer-kicker mono">{{ t('drawer.kicker') }}</span>
            <h2>{{ t('drawer.title') }}</h2>
          </div>
          <div class="header-actions">
            <span v-if="selected" class="header-page mono">{{ t('drawer.pageBadge', { page: selected.page }) }}</span>
            <button type="button" class="close" :aria-label="t('drawer.close')" @click="emit('close')">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
                <path d="M6 6l12 12M18 6 6 18" />
              </svg>
            </button>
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
                v-for="(item, index) in evidence"
                :key="item.evidence_id"
                type="button"
                :class="{ active: item.evidence_id === selected?.evidence_id }"
                :title="`${item.document_name} · p.${item.page}`"
                @click="emit('select', item.citation_id || '')"
              >
                [{{ index + 1 }}] <small>p.{{ item.page }}</small>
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
/* 窄屏 / 独立挂载：右侧滑出抽屉 */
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
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
}

/* 宽屏：与问答并排的内联 Inspector 分屏 */
.drawer-docked {
  display: flex;
  flex: none;
  min-width: 0;
}

.evidence-drawer {
  position: relative;
  display: flex;
  flex-direction: column;
  width: min(480px, 100%);
  height: 100%;
  border-left: 1px solid var(--color-line-strong);
  background: var(--color-surface);
  box-shadow: var(--shadow-overlay);
  animation: drawer-slide 0.18s ease-out;
}

.evidence-drawer--docked {
  position: sticky;
  top: 52px;
  width: 440px;
  height: calc(100vh - 52px);
  height: calc(100dvh - 52px);
  border-left: 1px solid var(--color-line);
  box-shadow: none;
  animation: drawer-fade 0.16s ease-out;
}

.drawer-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  min-height: 52px;
  padding: 8px 14px 8px 18px;
  border-bottom: 1px solid var(--color-line);
}

.drawer-kicker {
  display: block;
  color: var(--color-subtle);
  font-size: 10px;
  font-weight: 500;
  letter-spacing: 0.1em;
}

h2 {
  margin: 1px 0 0;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.header-page {
  padding: 2px 7px;
  border: 1px solid var(--color-line-strong);
  border-radius: 5px;
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 11px;
  font-weight: 500;
}

.close {
  display: inline-grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border: 1px solid transparent;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: transparent;
}

.close svg {
  width: 15px;
  height: 15px;
}

.close:hover {
  border-color: var(--color-line-strong);
  color: var(--color-ink);
  background: var(--color-surface-subtle);
}

.drawer-main {
  flex: 1;
  min-width: 0;
  overflow: auto;
  padding: 18px 18px 28px;
}

.evidence-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.relevance,
.page-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: 5px;
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font-size: 11px;
  font-weight: 500;
}

.relevance::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-success);
}

h3 {
  margin: 14px 0 4px;
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.45;
  letter-spacing: -0.01em;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.page-label {
  margin: 2px 0 0;
  color: var(--color-muted);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

blockquote {
  margin: 16px 0;
  padding: 10px 14px;
  border: 1px solid var(--color-line);
  border-left: 2px solid var(--color-brand);
  border-radius: 0 var(--radius-control) var(--radius-control) 0;
  color: var(--color-ink);
  background: var(--color-surface-subtle);
  font-size: 13.5px;
  line-height: 1.75;
}

.source-panel {
  padding: 12px 14px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-canvas);
  box-shadow: var(--color-inner-highlight);
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--color-muted);
}

.source-result {
  display: grid;
  gap: 10px;
}

.source-result strong {
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 600;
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
  line-height: 1.85;
}

.source-highlight {
  padding: 1px 3px;
  border-radius: 3px;
  color: var(--color-highlight-ink);
  background: var(--color-highlight-bg);
  box-shadow: 0 0 0 1px var(--color-highlight-ring);
}

.context-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: fit-content;
  min-height: 30px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-control);
  color: var(--color-cta-ink);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  text-decoration: none;
  font-size: 12px;
  font-weight: 600;
  transition: background-color 0.12s ease;
}

.context-button:hover {
  background: var(--color-cta-hover);
}

.context-button span {
  margin-left: 6px;
  font-size: 11px;
  opacity: 0.7;
}

.evidence-switch {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 20px;
  padding-top: 14px;
  border-top: 1px solid var(--color-line);
  color: var(--color-muted);
  font-size: 11.5px;
}

.evidence-switch span {
  width: 100%;
  font-weight: 500;
}

.evidence-switch button {
  min-width: 34px;
  min-height: 26px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: 6px;
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 500;
}

.evidence-switch button small {
  margin-left: 3px;
  opacity: 0.6;
  font-size: 10px;
}

.evidence-switch button:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.evidence-switch button.active {
  border-color: transparent;
  color: var(--color-cta-ink);
  background: var(--color-cta-bg);
}

.drawer-empty {
  padding: 14px;
  border: 1px solid var(--color-amber-border);
  border-radius: var(--radius-panel);
  background: var(--color-amber-soft);
  line-height: 1.65;
}

.drawer-empty p {
  margin: 6px 0 0;
  color: var(--color-ink-secondary);
  font-size: 12.5px;
}

@keyframes drawer-slide {
  from { transform: translateX(16px); opacity: 0; }
}

@keyframes drawer-fade {
  from { opacity: 0; }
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
    border-radius: 14px 14px 0 0;
  }

  .drawer-header,
  .drawer-main {
    padding: 14px;
  }
}
</style>
