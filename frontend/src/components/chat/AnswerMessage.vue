<script setup lang="ts">
import { computed } from 'vue'
import type { PendingAnswer } from '../../composables/useChatAnswerStream'
import type { AssistantMessage } from '../../app/stores/session'
import { useI18n } from '../../i18n'
import FeedbackActions from './FeedbackActions.vue'
import CitationTag from './CitationTag.vue'

const { t } = useI18n()

const props = defineProps<{ message: AssistantMessage | PendingAnswer }>()
const emit = defineEmits<{
  selectCitation: [citationId: string]
  retry: [question: string]
  feedback: [payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }]
}>()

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

  for (const raw of lines) {
    const line = escapeHtml(raw.trim())
    if (!line) {
      closeList()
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
        {{ preview.stage === 'retrieving' ? t('answer.retrieving') : t('answer.generating') }}
      </strong>
      <strong v-else class="status-pill">
        <span class="status-dot" aria-hidden="true" />
        {{ finalized?.stopped ? t('answer.stopped') : statusCopy[result?.status ?? ''] || t('answer.statusDefault') }}
      </strong>
      <span v-if="result?.latency_ms" class="answer-latency mono">{{ result.latency_ms }} ms</span>
    </header>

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
  padding: 18px 20px;
  border: 1px solid var(--color-line);
  border-radius: 18px;
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.answer-card--pending {
  min-height: 72px;
  border-color: var(--color-brand-border);
}

/* 流式生成顶部电光紫流光条 */
.answer-card--pending::before {
  content: '';
  position: absolute;
  inset: 0 0 auto 0;
  height: 2px;
  background: linear-gradient(90deg, transparent, var(--color-brand), var(--color-brand-2), transparent);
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
  padding-bottom: 12px;
  border-bottom: 1px solid var(--color-line);
}

.status-pill,
.answer-progress {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 3px 11px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  font-weight: 600;
  border: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
}

.answer-card--success .status-pill {
  color: var(--color-success);
  background: var(--color-success-soft);
  border-color: var(--color-success-border);
}

.answer-card--warning .status-pill {
  color: var(--color-amber);
  background: var(--color-amber-soft);
  border-color: var(--color-amber-border);
}

.answer-card--danger .status-pill {
  color: var(--color-danger);
  background: var(--color-danger-soft);
  border-color: var(--color-danger-border);
}

.answer-progress {
  color: var(--color-brand);
  background: var(--color-brand-soft);
  border-color: var(--color-brand-border);
}

.status-dot,
.progress-dot {
  width: 6px;
  height: 6px;
  flex: 0 0 6px;
  border-radius: 50%;
  background: currentColor;
}

.progress-dot {
  animation: answer-pulse 1.5s ease-in-out infinite;
}

.answer-latency {
  padding: 2px 8px;
  border-radius: var(--radius-pill);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11px;
}

.state-note {
  margin-top: 12px;
  padding: 10px 13px;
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

.answer-body {
  margin-top: 14px;
  color: var(--color-ink);
  font-size: 15px;
  line-height: 1.85;
  overflow-wrap: anywhere;
}

.answer-body :deep(p) {
  margin: 0 0 10px;
}

.answer-body > :deep(:last-child) {
  margin-bottom: 0;
}

.answer-body :deep(h3) {
  margin: 16px 0 6px;
  color: var(--color-ink);
  font-size: 15px;
}

.answer-body :deep(ol),
.answer-body :deep(ul) {
  margin: 0 0 12px;
  padding-left: 20px;
}

.answer-body :deep(li) {
  margin: 4px 0;
}

.answer-body :deep(code) {
  padding: 2px 6px;
  border-radius: 6px;
  color: var(--color-brand);
  background: var(--color-brand-soft);
  font-family: var(--font-mono);
  font-size: 0.88em;
}

.answer-body :deep(.inline-citation),
.inline-citation {
  display: inline-flex;
  align-items: center;
  min-height: 0;
  padding: 0 5px;
  margin: 0 2px;
  border: 1px solid var(--color-brand-border);
  border-radius: 6px;
  color: var(--color-brand);
  background: var(--color-brand-soft);
  font: inherit;
  font-size: 0.82em;
  font-weight: 700;
  vertical-align: baseline;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.answer-body :deep(.inline-citation:hover),
.inline-citation:hover {
  border-color: var(--color-brand);
  background: var(--color-brand);
  color: #ffffff;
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

.claims,
.citations {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--color-line);
}

.section-label {
  display: block;
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.claims p {
  margin: 8px 0 0;
  padding: 8px 12px;
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--color-ink-secondary);
}

.citation-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 9px;
}

.answer-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--color-line);
}

.retry-link {
  margin-inline-start: auto;
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  color: var(--color-brand);
  background: var(--color-brand-soft);
  font-size: 12px;
  font-weight: 600;
}

.retry-link:hover {
  background: var(--color-brand-soft-hover);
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
    padding: 14px 15px;
    border-radius: 14px;
  }
}
</style>
