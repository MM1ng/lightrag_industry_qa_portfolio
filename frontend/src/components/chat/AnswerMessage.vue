<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { PendingAnswer } from '../../composables/useChatAnswerStream'
import type { AssistantMessage } from '../../app/stores/session'
import type { RetrievalMode } from '../../types/api'
import { useI18n } from '../../i18n'
import FeedbackActions from './FeedbackActions.vue'
import CitationTag from './CitationTag.vue'

const { t } = useI18n()

const props = defineProps<{ message: AssistantMessage | PendingAnswer }>()
const emit = defineEmits<{
  selectCitation: [citationId: string]
  selectSuggestedSource: [index: number]
  retry: [question: string]
  feedback: [payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }]
  retryWith: [payload: { question: string; mode?: RetrievalMode; thinking?: boolean }]
  editQuestion: [question: string]
}>()

const thinkingUserExpanded = ref<boolean | null>(null)
const thinkingBodyRef = ref<HTMLElement | null>(null)

/**
 * Structured answers are assembled from the same `answer_points` that become
 * `claims`, so `claim.text` is usually byte-identical to a paragraph of
 * `answer`. Rendering both shows every sentence twice, so the verification
 * block is limited to claims that actually add something the body does not
 * already say.
 */
function normalizeSentence(value: string): string {
  return value
    .replace(/\[\d+\]/g, '')
    .replace(/[*`]/g, '')
    .replace(/^\s*(?:#{1,3}|[-*]|\d+[.)])\s*/, '')
    .replace(/\s+/g, '')
}

const finalized = computed(() => (props.message.role === 'assistant' ? props.message : null))
const preview = computed(() => (props.message.role === 'pending' ? props.message : null))
const result = computed(() => finalized.value?.result)
const answerText = computed(() => preview.value?.text ?? result.value?.answer ?? '')
const thinkingText = computed(() => (preview.value?.thinkingText || result.value?.thinking_content || '').trim())
const isThinkingLive = computed(() => preview.value?.stage === 'thinking')
const thinkingSeconds = computed(() => {
  const ms = preview.value?.thinkingDurationMs ?? result.value?.thinking_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms <= 0) return null
  return (ms / 1000).toFixed(1)
})
const thinkingLabel = computed(() => {
  if (isThinkingLive.value) {
    return thinkingSeconds.value
      ? t('answer.thinkingActive', { seconds: thinkingSeconds.value })
      : t('answer.thinking')
  }
  return thinkingSeconds.value
    ? t('answer.thinkingDone', { seconds: thinkingSeconds.value })
    : t('answer.thinkingDoneSimple')
})
const thinkingExpanded = computed(() => (
  thinkingUserExpanded.value !== null ? thinkingUserExpanded.value : isThinkingLive.value
))

// 流式阶段的实时计时：仅在生成中每 100ms 刷新一次
const now = ref(typeof performance !== 'undefined' ? performance.now() : 0)
let ticker: ReturnType<typeof setInterval> | undefined
watch(
  () => Boolean(preview.value),
  (live) => {
    if (ticker) clearInterval(ticker)
    ticker = live ? setInterval(() => { now.value = performance.now() }, 100) : undefined
  },
  { immediate: true },
)
onBeforeUnmount(() => { if (ticker) clearInterval(ticker) })

interface ProgressStep { key: string; label: string; state: 'done' | 'active' | 'pending'; seconds: string | null }

const progressSteps = computed<ProgressStep[]>(() => {
  const current = preview.value
  if (!current) return []
  const marks = current.stageMarks ?? {}
  const order: Array<'retrieving' | 'thinking' | 'generating'> = ['retrieving']
  if (marks.thinking !== undefined || current.stage === 'thinking') order.push('thinking')
  order.push('generating')
  const labels = { retrieving: t('answer.stepRetrieve'), thinking: t('answer.stepThink'), generating: t('answer.stepGenerate') }
  const activeIndex = order.indexOf(current.stage)
  const steps: ProgressStep[] = order.map((key, index) => {
    const start = marks[key]
    const next = order.slice(index + 1).map((item) => marks[item]).find((value) => value !== undefined)
    const end = index < activeIndex ? next : now.value
    const state = index < activeIndex ? 'done' : index === activeIndex ? 'active' : 'pending'
    const seconds = start !== undefined && end !== undefined && state !== 'pending'
      ? (Math.max(0, end - start) / 1000).toFixed(1)
      : null
    return { key, label: labels[key], state, seconds }
  })
  steps.push({ key: 'verify', label: t('answer.stepVerify'), state: 'pending', seconds: null })
  return steps
})

const showNextSteps = computed(() => {
  const status = result.value?.status
  return Boolean(finalized.value && !finalized.value.stopped && (status === 'insufficient_evidence' || status === 'partial_answer'))
})
const suggestedSources = computed(() => result.value?.suggested_sources ?? [])

function toggleThinking() {
  thinkingUserExpanded.value = !thinkingExpanded.value
}

function renderThinkingHtml(raw: string) {
  return raw
    .split(/\r?\n+/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => `<p>${escapeHtml(line)}</p>`)
    .join('')
}

watch(thinkingText, async () => {
  if (!isThinkingLive.value || !thinkingExpanded.value) return
  await nextTick()
  const el = thinkingBodyRef.value
  if (el) el.scrollTop = el.scrollHeight
})
const normalizedAnswer = computed(() => normalizeSentence(result.value?.answer ?? ''))
const uniqueClaims = computed(() => {
  const body = normalizedAnswer.value
  return (result.value?.claims ?? []).filter((claim) => {
    const text = normalizeSentence(claim.text)
    return text.length > 0 && !body.includes(text)
  })
})

const statusCopy = computed<Record<string, string>>(() => ({
  success: t('answer.statusSuccess'),
  partial_answer: t('answer.statusPartial'),
  insufficient_evidence: t('answer.statusInsufficient'),
  safety_blocked: t('answer.statusSafetyBlocked'),
  failed: t('answer.statusFailed'),
  clarification_required: t('answer.statusClarification'),
  out_of_scope: t('answer.statusOutOfScope'),
}))

const statusTone: Record<string, string> = {
  success: 'success',
  partial_answer: 'warning',
  insufficient_evidence: 'warning',
  safety_blocked: 'danger',
  failed: 'danger',
}

function escapeHtml(value: string) {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function renderAnswerMarkdown(markdown: string, citationCount: number) {
  const lines = markdown.split(/\r?\n/)
  let html = ''
  let list: 'ol' | 'ul' | null = null
  const closeList = () => {
    if (list) {
      html += `</${list}>`
      list = null
    }
  }
  const inline = (value: string) => value
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    // Inline markers are the reader's fastest path to the source, so they stay
    // clickable in the body instead of only inside the verification block.
    .replace(/\[(\d+)\]/g, (marker, index: string) => (Number(index) > 0 && Number(index) <= citationCount
      ? `<button type="button" class="inline-citation" data-cite-index="${index}">[${index}]</button>`
      : marker))

  const splitRow = (row: string) => row.replace(/^\|/, '').replace(/\|$/, '').split('|').map((cell) => cell.trim())
  const isSeparator = (row: string) => /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$/.test(row)

  for (let index = 0; index < lines.length; index += 1) {
    const line = escapeHtml(lines[index].trim())
    if (!line) {
      closeList()
      continue
    }
    // 对比类回答常输出 Markdown 表格：表头行 + 分隔行 + 数据行
    if (line.startsWith('|') && index + 1 < lines.length && isSeparator(lines[index + 1].trim())) {
      closeList()
      const header = splitRow(line)
      const rows: string[][] = []
      index += 2
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        rows.push(splitRow(escapeHtml(lines[index].trim())))
        index += 1
      }
      index -= 1
      html += '<div class="answer-table-wrap"><table><thead><tr>'
      html += header.map((cell) => `<th>${inline(cell)}</th>`).join('')
      html += '</tr></thead><tbody>'
      html += rows
        .map((row) => `<tr>${header.map((_, col) => `<td>${inline(row[col] ?? '')}</td>`).join('')}</tr>`)
        .join('')
      html += '</tbody></table></div>'
      continue
    }
    const heading = line.match(/^(#{1,3})\s+(.+)$/)?.[2]
      ?? (/^(结论|操作步骤|注意事项|处理建议|核验结果)$/.test(line) ? line : '')
    if (heading) {
      closeList()
      html += `<h3>${inline(heading)}</h3>`
      continue
    }
    const ordered = line.match(/^\d+[.)]\s+(.+)$/)?.[1]
    const unordered = line.match(/^[-*]\s+(.+)$/)?.[1]
    if (ordered || unordered) {
      const nextList = ordered ? 'ol' : 'ul'
      if (list !== nextList) {
        closeList()
        list = nextList
        html += `<${list}>`
      }
      html += `<li>${inline(ordered || unordered || '')}</li>`
      continue
    }
    closeList()
    html += `<p>${inline(line)}</p>`
  }
  closeList()
  return html
}

function handleBodyClick(event: MouseEvent) {
  const target = (event.target as HTMLElement | null)?.closest<HTMLElement>('button[data-cite-index]')
  if (!target) return
  const citation = result.value?.citations[Number(target.dataset.citeIndex) - 1]
  if (citation) emit('selectCitation', citation.citation_id)
}
</script>

<template>
  <article
    class="answer-card"
    :class="`answer-card--${preview ? 'pending' : finalized?.stopped ? 'neutral' : statusTone[result?.status ?? ''] ?? 'neutral'}`"
  >
    <header class="card-header">
      <strong v-if="preview" class="answer-progress">
        <span class="progress-dot" aria-hidden="true" />
        {{
          preview.stage === 'retrieving'
            ? t('answer.retrieving')
            : preview.stage === 'thinking'
              ? t('answer.thinking')
              : t('answer.generating')
        }}
      </strong>
      <strong v-else class="status-pill">
        <span class="status-dot" aria-hidden="true" />
        {{ finalized?.stopped ? t('answer.stopped') : statusCopy[result?.status ?? ''] || t('answer.statusDefault') }}
      </strong>
      <span v-if="result?.latency_ms" class="answer-latency mono">{{ result.latency_ms }} ms</span>
    </header>

    <ol v-if="progressSteps.length" class="answer-steps" aria-hidden="true">
      <li v-for="step in progressSteps" :key="step.key" class="answer-step" :class="`answer-step--${step.state}`">
        <span class="answer-step-mark" />
        <span class="answer-step-label">{{ step.label }}</span>
        <span v-if="step.seconds" class="answer-step-time mono">{{ step.seconds }}s</span>
      </li>
    </ol>

    <template v-if="result && finalized && !finalized.stopped">
      <div v-if="result.status === 'partial_answer' && result.partial_reason" class="state-note">
        {{ result.partial_reason }}
      </div>
      <div v-if="result.status === 'insufficient_evidence'" class="state-note">
        {{ t('answer.insufficientNote') }}
      </div>
      <div v-if="result.status === 'safety_blocked'" class="state-note">
        {{ t('answer.safetyNote') }}
      </div>
    </template>

    <section v-if="thinkingText" class="thinking-panel" :class="{ 'thinking-panel--live': isThinkingLive }">
      <button
        type="button"
        class="thinking-toggle"
        :aria-expanded="thinkingExpanded"
        @click="toggleThinking"
      >
        <span class="thinking-icon" aria-hidden="true" />
        <span class="thinking-label">{{ thinkingLabel }}</span>
        <span class="thinking-chevron" :class="{ 'thinking-chevron--open': thinkingExpanded }" aria-hidden="true">▸</span>
      </button>
      <div
        v-if="thinkingExpanded"
        ref="thinkingBodyRef"
        class="thinking-body"
        :class="{ 'thinking-body--streaming': isThinkingLive }"
        v-html="renderThinkingHtml(thinkingText)"
      />
    </section>

    <div
      v-if="answerText"
      class="answer-body"
      :class="{ 'answer-body--streaming': preview }"
      v-html="renderAnswerMarkdown(answerText, result?.citations.length ?? 0)"
      @click="handleBodyClick"
    />

    <template v-if="result && finalized">
      <div v-if="uniqueClaims.length" class="claims">
        <span class="section-label mono">{{ t('answer.claimsLabel') }}</span>
        <p v-for="claim in uniqueClaims" :key="claim.claim_id">
          {{ claim.text }}
          <button
            v-for="id in claim.citation_ids"
            :key="id"
            type="button"
            class="inline-citation"
            @click="emit('selectCitation', id)"
          >
            [{{ result.citations.findIndex((citation) => citation.citation_id === id) + 1 }}]
          </button>
        </p>
      </div>

      <div v-if="result.citations.length" class="citations">
        <span class="section-label mono">{{ t('answer.citationsLabel') }}</span>
        <div class="citation-list">
          <CitationTag
            v-for="(citation, index) in result.citations"
            :key="citation.citation_id"
            :citation="citation"
            :index="index"
            @select="emit('selectCitation', $event)"
          />
        </div>
      </div>

      <div v-if="showNextSteps" class="next-steps">
        <div v-if="suggestedSources.length" class="suggested-sources">
          <span class="section-label mono">{{ t('answer.suggestedSourcesTitle') }}</span>
          <div class="suggested-list">
            <button
              v-for="(item, index) in suggestedSources"
              :key="`${item.document_name}-${item.page}-${index}`"
              type="button"
              class="suggested-card"
              @click="emit('selectSuggestedSource', index)"
            >
              <div class="suggested-card-head">
                <strong class="suggested-doc">{{ item.document_name }}</strong>
                <span class="suggested-page mono">p.{{ item.page }}</span>
                <span class="suggested-inspect">{{ t('answer.suggestedInspect') }} ↗</span>
              </div>
              <p v-if="item.excerpt" class="suggested-excerpt">{{ item.excerpt }}</p>
            </button>
          </div>
        </div>
        <span class="section-label mono">{{ t('answer.nextTitle') }}</span>
        <p v-if="!result.citations.length && !suggestedSources.length" class="next-hint">{{ t('answer.nextHint') }}</p>
        <div class="next-actions">
          <button type="button" class="next-action" @click="emit('retryWith', { question: finalized.question, mode: 'global' })">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M3.6 9h16.8M3.6 15h16.8M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18" /></svg>
            {{ t('answer.nextGlobal') }}
          </button>
          <button type="button" class="next-action" @click="emit('retryWith', { question: finalized.question, thinking: true })">
            <span aria-hidden="true">✦</span>
            {{ t('answer.nextThinking') }}
          </button>
          <button type="button" class="next-action" @click="emit('editQuestion', finalized.question)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></svg>
            {{ t('answer.nextEdit') }}
          </button>
        </div>
      </div>

      <div
        v-if="result.request_id || result.status === 'failed' || result.status === 'insufficient_evidence'"
        class="answer-footer"
      >
        <FeedbackActions
          v-if="result.request_id"
          :submitted="finalized.feedbackSubmitted"
          @submit="emit('feedback', $event)"
        />
        <button
          v-if="result.status === 'failed' || result.status === 'insufficient_evidence'"
          type="button"
          class="retry-link"
          @click="emit('retry', finalized.question)"
        >
          {{ t('answer.retryQuery') }}
        </button>
      </div>
    </template>
  </article>
</template>

<style scoped>
.answer-card {
  position: relative;
  overflow: hidden;
  padding: 14px 16px 14px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
}

.answer-card--pending {
  min-height: 68px;
}

/* 流式生成顶部克制银白—靛蓝流光 */
.answer-card--pending::before {
  content: '';
  position: absolute;
  inset: 0 0 auto 0;
  height: 1px;
  background: linear-gradient(90deg, transparent, var(--color-ink-secondary), var(--color-brand), transparent);
  background-size: 200% 100%;
  animation: stream-shimmer 1.8s linear infinite;
}

.answer-card--danger {
  border-color: var(--color-danger-border);
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--color-line);
}

.status-pill,
.answer-progress {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 2px 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: 5px;
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
}

.status-dot,
.progress-dot {
  width: 6px;
  height: 6px;
  flex: 0 0 6px;
  border-radius: 50%;
  background: var(--color-muted);
}

.answer-card--success .status-dot {
  background: var(--color-success);
  box-shadow: 0 0 0 3px var(--color-success-soft);
}

.answer-card--warning .status-dot {
  background: var(--color-amber);
  box-shadow: 0 0 0 3px var(--color-amber-soft);
}

.answer-card--danger .status-pill {
  color: var(--color-danger);
  border-color: var(--color-danger-border);
}

.answer-card--danger .status-dot {
  background: var(--color-danger);
}

.answer-progress {
  color: var(--color-ink);
}

.progress-dot {
  background: var(--color-brand);
  animation: answer-pulse 1.4s ease-in-out infinite;
}

.answer-latency {
  color: var(--color-subtle);
  font-size: 11px;
}

.state-note {
  margin-top: 12px;
  padding: 9px 12px;
  border: 1px solid var(--color-amber-border);
  border-radius: var(--radius-control);
  color: var(--color-amber);
  background: var(--color-amber-soft);
  font-size: 12.5px;
  line-height: 1.6;
}

.answer-card--danger .state-note {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

/* Linear Activity 细竖线思考链 */
.thinking-panel {
  margin-top: 12px;
}

.thinking-toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 3px 8px 3px 6px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.thinking-toggle:hover {
  background: var(--color-rail-hover-bg);
  color: var(--color-ink);
}

.thinking-panel--live .thinking-toggle {
  color: var(--color-ink-secondary);
}

.thinking-icon {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
  flex: 0 0 6px;
}

.thinking-panel--live .thinking-icon {
  background: var(--color-brand);
  animation: answer-pulse 1.2s ease-in-out infinite;
}

.thinking-chevron {
  display: inline-block;
  font-size: 10px;
  line-height: 1;
  transition: transform 0.15s ease;
}

.thinking-chevron--open {
  transform: rotate(90deg);
}

.thinking-body {
  margin: 6px 0 0 8px;
  padding: 4px 0 4px 14px;
  border-left: 1px solid var(--color-line-strong);
  max-height: 260px;
  overflow-y: auto;
  color: var(--color-muted);
  font-size: 12.5px;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.thinking-body :deep(p) {
  margin: 0 0 6px;
}

.thinking-body > :deep(:last-child) {
  margin-bottom: 0;
}

.thinking-body--streaming :deep(p:last-child)::after {
  content: '';
  display: inline-block;
  width: 2px;
  height: 0.95em;
  margin-inline-start: 3px;
  vertical-align: -0.12em;
  background: var(--color-brand);
}

.answer-body {
  margin-top: 12px;
  color: var(--color-ink);
  font-size: 14.5px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.answer-body :deep(p) {
  margin: 0 0 10px;
}

.answer-body > :deep(:last-child) {
  margin-bottom: 0;
}

.answer-body :deep(strong) {
  font-weight: 600;
}

.answer-body :deep(h3) {
  margin: 16px 0 6px;
  color: var(--color-ink);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.answer-body :deep(ol),
.answer-body :deep(ul) {
  margin: 0 0 12px;
  padding-left: 20px;
}

.answer-body :deep(li) {
  margin: 4px 0;
}

.answer-body :deep(li)::marker {
  color: var(--color-subtle);
}

.answer-body :deep(.answer-table-wrap) {
  max-width: 100%;
  margin: 4px 0 14px;
  overflow-x: auto;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  box-shadow: var(--color-inner-highlight);
}

.answer-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  line-height: 1.6;
}

.answer-body :deep(th) {
  padding: 8px 12px;
  border-bottom: 1px solid var(--color-line-strong);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 600;
  text-align: left;
  white-space: nowrap;
}

.answer-body :deep(td) {
  padding: 8px 12px;
  border-bottom: 1px solid var(--color-line);
  color: var(--color-ink-secondary);
  vertical-align: top;
}

.answer-body :deep(td:first-child) {
  color: var(--color-ink);
  font-weight: 500;
}

.answer-body :deep(tbody tr:last-child td) {
  border-bottom: 0;
}

.answer-body :deep(tbody tr:hover td) {
  background: var(--color-hover-row);
}

.answer-body :deep(code) {
  padding: 1px 5px;
  border: 1px solid var(--color-line);
  border-radius: 4px;
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font-family: var(--font-mono);
  font-size: 0.86em;
}

.answer-body :deep(.inline-citation),
.inline-citation {
  display: inline-flex;
  align-items: center;
  min-height: 0;
  padding: 0 4px;
  margin: 0 2px;
  border: 1px solid var(--color-line-strong);
  border-radius: 4px;
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font: inherit;
  font-family: var(--font-mono);
  font-size: 0.74em;
  font-weight: 500;
  line-height: 1.6;
  vertical-align: 0.12em;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.answer-body :deep(.inline-citation:hover),
.inline-citation:hover {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-ink);
}

.answer-body--streaming :deep(p:last-child)::after,
.answer-body--streaming :deep(h3:last-child)::after,
.answer-body--streaming :deep(:last-child > li:last-child)::after {
  content: '';
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-inline-start: 3px;
  vertical-align: -0.12em;
  background: var(--color-brand);
}

/* 流式阶段步骤条 */
.answer-steps {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 4px;
  margin: 12px 0 0;
  padding: 0;
  list-style: none;
  font-size: 12px;
}

.answer-step {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px 3px 7px;
  border: 1px solid var(--color-line);
  border-radius: 6px;
  color: var(--color-subtle);
  transition: color 0.2s ease, border-color 0.2s ease, background-color 0.2s ease;
}

.answer-step + .answer-step::before {
  content: '';
  width: 10px;
  height: 1px;
  margin: 0 4px 0 -12px;
  background: var(--color-line-strong);
}

.answer-step-mark {
  width: 6px;
  height: 6px;
  flex: none;
  border: 1px solid var(--color-subtle);
  border-radius: 50%;
}

.answer-step--done {
  color: var(--color-muted);
}

.answer-step--done .answer-step-mark {
  border-color: var(--color-success);
  background: var(--color-success);
}

.answer-step--active {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-ink);
}

.answer-step--active .answer-step-mark {
  border-color: var(--color-brand);
  background: var(--color-brand);
  animation: answer-pulse 1.2s ease-in-out infinite;
}

.answer-step-time {
  color: var(--color-subtle);
  font-size: 11px;
}

/* 拒答 / 部分回答后的下一步引导 */
.next-steps {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--color-line);
}

.next-hint {
  margin: 6px 0 0;
  color: var(--color-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.next-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.next-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font-size: 12px;
  font-weight: 500;
  transition: border-color 0.12s ease, color 0.12s ease, background-color 0.12s ease;
}

.next-action svg {
  width: 13px;
  height: 13px;
}

.next-action:hover {
  border-color: var(--color-line-hover);
  background: var(--color-surface-muted);
  color: var(--color-ink);
}

/* 拒答时返回的最接近候选手册（点击可在右侧分屏查看原页） */
.suggested-sources {
  margin-bottom: 12px;
}

.suggested-list {
  display: grid;
  gap: 6px;
  margin-top: 8px;
}

.suggested-card {
  display: grid;
  gap: 4px;
  width: 100%;
  padding: 9px 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  text-align: left;
  transition: border-color 0.12s ease, background-color 0.12s ease, color 0.12s ease;
}

.suggested-card:hover {
  border-color: var(--color-brand-border);
  background: var(--color-surface-muted);
  color: var(--color-ink);
}

.suggested-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.suggested-doc {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--color-ink);
}

.suggested-page {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--color-line);
  border-radius: 4px;
  background: var(--color-surface);
  color: var(--color-muted);
  font-size: 11px;
}

.suggested-inspect {
  flex: none;
  color: var(--color-brand);
  font-size: 11.5px;
  font-weight: 500;
}

.suggested-excerpt {
  margin: 0;
  color: var(--color-muted);
  font-size: 12px;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.claims,
.citations {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--color-line);
}

.section-label {
  display: block;
  color: var(--color-subtle);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.claims p {
  margin: 8px 0 0;
  padding: 7px 11px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  font-size: 13px;
  line-height: 1.65;
  color: var(--color-ink-secondary);
}

.citation-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.answer-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 14px;
  padding-top: 10px;
  border-top: 1px solid var(--color-line);
}

.retry-link {
  margin-inline-start: auto;
  min-height: 28px;
  padding: 0 11px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 500;
}

.retry-link:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

@keyframes answer-pulse {
  50% {
    opacity: 0.35;
  }
}

@keyframes stream-shimmer {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .progress-dot,
  .answer-card--pending::before {
    animation: none;
  }
}

@media (max-width: 540px) {
  .answer-card {
    padding: 13px 14px;
  }
}
</style>
