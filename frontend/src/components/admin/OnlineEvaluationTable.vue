<script setup lang="ts">
import { computed, reactive, shallowRef } from 'vue'
import { useI18n } from '../../i18n'
import type { FeedbackReviewInput, OnlineEvaluationRecord } from '../../types/api'
import type { OnlineEvaluationFilters } from '../../composables/useOnlineEvaluation'

const { t, isEnglish } = useI18n()

const props = defineProps<{
  records: OnlineEvaluationRecord[]
  total: number
  offset: number
  limit: number
  filters: OnlineEvaluationFilters
  loading: boolean
  judgeConfigured: boolean
  evaluatingIds: Record<string, boolean>
  reviewSavingIds: Record<string, boolean>
}>()

const emit = defineEmits<{
  updateFilters: [patch: Partial<OnlineEvaluationFilters>]
  evaluateOne: [recordId: string, force: boolean]
  saveReview: [recordId: string, input: FeedbackReviewInput]
  pageChange: [nextOffset: number]
}>()

const expandedId = shallowRef<string | null>(null)
const reviewDrafts = reactive<Record<string, FeedbackReviewInput>>({})

const answerStatusLabels = computed<Record<string, string>>(() => ({
  answered: t('onlineTable.statusAnswered'),
  insufficient_evidence: t('onlineTable.statusInsufficient'),
  refused: t('onlineTable.statusRefused'),
}))

const feedbackReasonLabels = computed<Record<string, string>>(() => ({
  answer_incorrect: t('onlineTable.fbIncorrect'),
  citation_unsupported: t('onlineTable.fbUnsupported'),
  answer_incomplete: t('onlineTable.fbIncomplete'),
  answer_not_found: t('onlineTable.fbNotFound'),
  false_refusal: t('onlineTable.fbFalseRefusal'),
  unsafe_or_unnecessary_answer: t('onlineTable.fbUnsafe'),
  response_too_slow: t('onlineTable.fbSlow'),
  other: t('onlineTable.fbOther'),
}))

const rootCauseOptions = computed(() => [
  { value: '', label: t('onlineTable.unlabeled') },
  { value: 'retrieval_failure', label: t('onlineTable.rcRetrieval') },
  { value: 'rerank_failure', label: t('onlineTable.rcRerank') },
  { value: 'answer_generation_failure', label: t('onlineTable.rcGeneration') },
  { value: 'citation_failure', label: t('onlineTable.rcCitation') },
  { value: 'refusal_failure', label: t('onlineTable.rcRefusal') },
  { value: 'knowledge_gap', label: t('onlineTable.rcGap') },
  { value: 'question_unclear', label: t('onlineTable.rcUnclear') },
  { value: 'unknown', label: t('onlineTable.rcUnknown') },
])

const reviewChoices = computed(() => [
  { value: '', label: t('onlineTable.unlabeled') },
  { value: 'true', label: t('onlineTable.choiceTrue') },
  { value: 'false', label: t('onlineTable.choiceFalse') },
  { value: 'not_applicable', label: t('onlineTable.choiceNA') },
  { value: 'unknown', label: t('onlineTable.choiceUnknown') },
])

function toggleExpand(record: OnlineEvaluationRecord) {
  if (expandedId.value === record.id) {
    expandedId.value = null
    return
  }
  expandedId.value = record.id
  if (!reviewDrafts[record.id]) {
    reviewDrafts[record.id] = {
      answer_correct: (record.review_result.answer_correct as FeedbackReviewInput['answer_correct']) ?? null,
      answer_complete: (record.review_result.answer_complete as FeedbackReviewInput['answer_complete']) ?? null,
      citation_supported: (record.review_result.citation_supported as FeedbackReviewInput['citation_supported']) ?? null,
      refusal_appropriate: (record.review_result.refusal_appropriate as FeedbackReviewInput['refusal_appropriate']) ?? null,
      root_cause: (record.review_result.root_cause as FeedbackReviewInput['root_cause']) ?? null,
      review_notes: record.review_result.review_notes ?? '',
    }
  }
}

function submitDraft(recordId: string) {
  const draft = reviewDrafts[recordId] ?? {}
  emit('saveReview', recordId, {
    answer_correct: draft.answer_correct || null,
    answer_complete: draft.answer_complete || null,
    citation_supported: draft.citation_supported || null,
    refusal_appropriate: draft.refusal_appropriate || null,
    root_cause: draft.root_cause || null,
    review_notes: draft.review_notes?.trim() ? draft.review_notes.trim() : null,
  })
}

function hasReview(record: OnlineEvaluationRecord): boolean {
  const r = record.review_result
  return Boolean(r.answer_correct || r.answer_complete || r.citation_supported || r.refusal_appropriate || r.root_cause || r.review_notes)
}

function formatTime(iso?: string | null): string {
  if (!iso) return '—'
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(isEnglish.value ? 'en-US' : 'zh-CN')
}

function feedbackText(record: OnlineEvaluationRecord): string {
  if (record.feedback_type === 'helpful') return t('onlineTable.optHelpful')
  if (record.feedback_type === 'unhelpful') {
    const reason = record.feedback_reason ? (feedbackReasonLabels.value[record.feedback_reason] ?? record.feedback_reason) : ''
    return reason ? t('onlineTable.feedbackNeedImprove', { reason }) : t('onlineTable.feedbackNeedImproveBare')
  }
  return '—'
}

function scoreLabel(record: OnlineEvaluationRecord): string {
  const ev = record.online_evaluation
  if (!ev) return t('onlineTable.optUnscored')
  if (ev.status === 'failed') return t('onlineTable.optFailed')
  const score = ev.overall_score !== null && ev.overall_score !== undefined ? ev.overall_score.toFixed(2) : '—'
  return `${String(ev.verdict ?? 'done').toUpperCase()} ${score}`
}

function scoreBadgeClass(record: OnlineEvaluationRecord): string {
  const ev = record.online_evaluation
  if (!ev) return 'badge--neutral'
  if (ev.status === 'failed' || ev.verdict === 'fail') return 'badge--danger'
  if (ev.verdict === 'pass') return 'badge--pass'
  if (ev.verdict === 'warn') return 'badge--warn'
  return 'badge--neutral'
}

// 回答状态胶囊色调（仅影响小圆点颜色）
function answerBadgeClass(status: string): string {
  if (status === 'answered') return 'badge--pass'
  if (status === 'insufficient_evidence') return 'badge--warn'
  return 'badge--neutral'
}
</script>

<template>
  <section class="online-table" aria-labelledby="online-records-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">{{ t('onlineTable.eyebrow', { total }) }}</span>
        <h2 id="online-records-title">{{ t('onlineTable.title') }}</h2>
      </div>

      <div class="filter-bar">
        <label>
          <span>{{ t('onlineTable.filterFeedback') }}</span>
          <select
            :aria-label="t('onlineTable.filterFeedbackAria')"
            :value="filters.feedbackType"
            @change="emit('updateFilters', { feedbackType: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">{{ t('onlineTable.optAll') }}</option>
            <option value="unhelpful">{{ t('onlineTable.optUnhelpful') }}</option>
            <option value="helpful">{{ t('onlineTable.optHelpful') }}</option>
            <option value="none">{{ t('onlineTable.optNoFeedback') }}</option>
          </select>
        </label>
        <label>
          <span>{{ t('onlineTable.filterEval') }}</span>
          <select
            :aria-label="t('onlineTable.filterEvalAria')"
            :value="filters.evalStatus"
            @change="emit('updateFilters', { evalStatus: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">{{ t('onlineTable.optAll') }}</option>
            <option value="unscored">{{ t('onlineTable.optUnscored') }}</option>
            <option value="completed">{{ t('onlineTable.optCompleted') }}</option>
            <option value="failed">{{ t('onlineTable.optFailed') }}</option>
          </select>
        </label>
        <label>
          <span>{{ t('onlineTable.filterVerdict') }}</span>
          <select
            :aria-label="t('onlineTable.filterVerdictAria')"
            :value="filters.verdict"
            @change="emit('updateFilters', { verdict: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">{{ t('onlineTable.optAll') }}</option>
            <option value="pass">PASS</option>
            <option value="warn">WARN</option>
            <option value="fail">FAIL</option>
          </select>
        </label>
        <label>
          <span>{{ t('onlineTable.filterAnswer') }}</span>
          <select
            :aria-label="t('onlineTable.filterAnswerAria')"
            :value="filters.answerStatus"
            @change="emit('updateFilters', { answerStatus: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">{{ t('onlineTable.optAll') }}</option>
            <option value="answered">{{ t('onlineTable.statusAnswered') }}</option>
            <option value="insufficient_evidence">{{ t('onlineTable.statusInsufficient') }}</option>
            <option value="refused">{{ t('onlineTable.statusRefused') }}</option>
          </select>
        </label>
      </div>
    </div>

    <div v-if="loading && !records.length" class="empty-box">{{ t('onlineTable.loading') }}</div>
    <div v-else-if="!records.length" class="empty-box">{{ t('onlineTable.empty') }}</div>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('onlineTable.colTime') }}</th>
            <th scope="col">{{ t('onlineTable.colQuestion') }}</th>
            <th scope="col">{{ t('onlineTable.colStatus') }}</th>
            <th scope="col">{{ t('onlineTable.colFeedback') }}</th>
            <th scope="col" class="num">{{ t('onlineTable.colCitations') }}</th>
            <th scope="col">{{ t('onlineTable.colScore') }}</th>
            <th scope="col">{{ t('onlineTable.colReview') }}</th>
            <th scope="col"><span class="sr-only">{{ t('onlineTable.colActions') }}</span></th>
          </tr>
        </thead>
        <tbody>
          <template v-for="record in records" :key="record.id">
            <tr>
              <td class="mono time-cell">{{ formatTime(record.created_at) }}</td>
              <td class="question-cell">
                <span class="question-text">{{ record.question }}</span>
              </td>
              <td>
                <span class="pill" :class="answerBadgeClass(record.answer_status)">{{ answerStatusLabels[record.answer_status] ?? record.answer_status }}</span>
              </td>
              <td>
                <span class="pill" :class="record.feedback_type === 'unhelpful' ? 'badge--warn' : record.feedback_type === 'helpful' ? 'badge--pass' : 'badge--empty'">
                  {{ feedbackText(record) }}
                </span>
              </td>
              <td class="mono num">{{ record.citations.length }}</td>
              <td>
                <span class="pill mono" :class="scoreBadgeClass(record)">
                  {{ scoreLabel(record) }}
                </span>
              </td>
              <td>
                <span class="pill" :class="hasReview(record) ? 'badge--pass' : 'badge--neutral'">
                  {{ hasReview(record) ? t('onlineTable.reviewed') : t('onlineTable.pendingReview') }}
                </span>
              </td>
              <td class="actions-cell">
                <button
                  type="button"
                  class="action-btn"
                  :disabled="!judgeConfigured || Boolean(evaluatingIds[record.id])"
                  @click="emit('evaluateOne', record.id, Boolean(record.online_evaluation))"
                >
                  {{ evaluatingIds[record.id] ? t('onlineTable.scoring') : record.online_evaluation ? t('onlineTable.rescore') : t('onlineTable.aiEval') }}
                </button>
                <button
                  type="button"
                  class="detail-btn"
                  :aria-expanded="expandedId === record.id"
                  @click="toggleExpand(record)"
                >
                  {{ expandedId === record.id ? t('onlineTable.collapse') : t('onlineTable.detail') }}
                </button>
              </td>
            </tr>

            <tr v-if="expandedId === record.id" class="detail-row">
              <td colspan="8">
                <div class="detail-grid">
                  <div class="detail-block">
                    <h3>{{ t('onlineTable.snapshotHeading') }}</h3>
                    <p><strong>{{ t('onlineTable.fullQuestion') }}</strong>{{ record.question }}</p>
                    <p><strong>{{ t('onlineTable.systemAnswer') }}</strong>{{ record.answer }}</p>
                    <p class="meta-line mono">
                      request_id={{ record.request_id }}
                      <template v-if="record.latency_ms !== null && record.latency_ms !== undefined">
                        · latency={{ Math.round(record.latency_ms) }} ms
                      </template>
                    </p>
                    <div v-if="record.citations.length" class="chips">
                      <span v-for="(c, idx) in record.citations" :key="idx" class="chip mono">
                        {{ c.document_name ?? c.source_file ?? 'doc' }} p.{{ c.page ?? c.page_number ?? '?' }}
                      </span>
                    </div>
                    <div v-if="record.retrieved_chunks.length" class="chunks">
                      <p v-for="(chunk, idx) in record.retrieved_chunks.slice(0, 3)" :key="idx" class="chunk-item">
                        <span class="mono">[{{ idx + 1 }}] {{ chunk.document_name }} p.{{ chunk.page }}</span>
                        {{ chunk.content_excerpt }}
                      </p>
                    </div>
                  </div>

                  <div class="detail-block">
                    <h3>{{ t('onlineTable.aiHeading') }}</h3>
                    <template v-if="record.online_evaluation?.status === 'completed'">
                      <div class="ai-scores">
                        <div class="ai-score-item">
                          <span>{{ t('onlineTable.aiFaithfulness') }}</span>
                          <strong class="mono">{{ record.online_evaluation.faithfulness_score?.toFixed(2) ?? '—' }}</strong>
                        </div>
                        <div class="ai-score-item">
                          <span>{{ t('onlineTable.aiRelevance') }}</span>
                          <strong class="mono">{{ record.online_evaluation.answer_relevance_score?.toFixed(2) ?? '—' }}</strong>
                        </div>
                        <div class="ai-score-item">
                          <span>{{ t('onlineTable.aiCitation') }}</span>
                          <strong class="mono">{{ record.online_evaluation.citation_support_score?.toFixed(2) ?? '—' }}</strong>
                        </div>
                        <div class="ai-score-item">
                          <span>{{ t('onlineTable.aiOverall') }}</span>
                          <strong class="mono">
                            {{ record.online_evaluation.overall_score?.toFixed(2) ?? '—' }} · {{ record.online_evaluation.trigger_mode }}
                          </strong>
                        </div>
                      </div>
                      <p class="rationale">{{ record.online_evaluation.rationale }}</p>
                      <p class="meta-line mono">
                        {{ record.online_evaluation.judge_model }} · {{ formatTime(record.online_evaluation.evaluated_at) }}
                      </p>
                    </template>
                    <p v-else-if="record.online_evaluation?.status === 'failed'" class="error-note">
                      {{ t('onlineTable.aiFailed', { msg: record.online_evaluation.error_message || '' }) }}
                    </p>
                    <p v-else class="muted-note">{{ t('onlineTable.aiPending') }}</p>

                    <form v-if="reviewDrafts[record.id]" class="review-form" @submit.prevent="submitDraft(record.id)">
                      <h3>{{ t('onlineTable.reviewHeading') }}</h3>
                      <div class="review-fields">
                        <label>
                          <span>{{ t('onlineTable.revCorrect') }}</span>
                          <select v-model="reviewDrafts[record.id].answer_correct">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>{{ t('onlineTable.revComplete') }}</span>
                          <select v-model="reviewDrafts[record.id].answer_complete">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>{{ t('onlineTable.revCitation') }}</span>
                          <select v-model="reviewDrafts[record.id].citation_supported">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>{{ t('onlineTable.revRefusal') }}</span>
                          <select v-model="reviewDrafts[record.id].refusal_appropriate">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>{{ t('onlineTable.revRootCause') }}</span>
                          <select v-model="reviewDrafts[record.id].root_cause">
                            <option v-for="opt in rootCauseOptions" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                      </div>
                      <label class="notes-field">
                        <span>{{ t('onlineTable.revNotes') }}</span>
                        <input
                          v-model="reviewDrafts[record.id].review_notes"
                          type="text"
                          maxlength="2000"
                          :placeholder="t('onlineTable.revNotesPlaceholder')"
                        >
                      </label>
                      <div class="review-actions">
                        <button type="submit" class="save-btn" :disabled="Boolean(reviewSavingIds[record.id])">
                          {{ reviewSavingIds[record.id] ? t('onlineTable.saving') : t('onlineTable.saveReview') }}
                        </button>
                      </div>
                    </form>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <div v-if="total > limit" class="pager">
      <span class="mono">{{ t('onlineTable.pagerRange', { from: offset + 1, to: Math.min(offset + records.length, total), total }) }}</span>
      <div class="pager-btns">
        <button type="button" :disabled="offset <= 0 || loading" @click="emit('pageChange', offset - limit)">{{ t('onlineTable.prevPage') }}</button>
        <button type="button" :disabled="offset + limit >= total || loading" @click="emit('pageChange', offset + limit)">{{ t('onlineTable.nextPage') }}</button>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* 在线对话记录：紧凑 Issues 表格 */
.online-table {
  padding: 16px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
  flex-wrap: wrap;
}

.eyebrow {
  color: var(--color-subtle);
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

h2 {
  margin: 3px 0 0;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.filter-bar label {
  display: grid;
  gap: 4px;
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 500;
}

.filter-bar select,
.review-fields select,
.notes-field input {
  min-height: 28px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
  font-size: 12px;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}

.filter-bar select {
  min-width: 116px;
}

.filter-bar select:hover,
.review-fields select:hover,
.notes-field input:hover {
  border-color: var(--color-line-hover);
}

.filter-bar select:focus,
.review-fields select:focus,
.notes-field input:focus {
  outline: none;
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.empty-box {
  margin-top: 14px;
  padding: 16px;
  border: 1px dashed var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  font-size: 13px;
}

.table-wrap {
  margin-top: 14px;
  overflow-x: auto;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  box-shadow: none;
}

table {
  width: 100%;
  border-collapse: collapse;
}

th {
  padding: 7px 10px;
  border-bottom: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-align: left;
  text-transform: uppercase;
  white-space: nowrap;
}

td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--color-line);
  font-size: 12.5px;
  vertical-align: middle;
  color: var(--color-ink-secondary);
}

tbody tr:not(.detail-row):hover td {
  background: var(--color-hover-row);
}

.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

td.num {
  font-size: 12px;
}

.time-cell {
  font-size: 11px;
  color: var(--color-subtle);
  white-space: nowrap;
}

.question-cell {
  min-width: 200px;
  max-width: 340px;
}

.question-text {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  color: var(--color-ink);
  font-weight: 500;
}

/* 状态胶囊：小圆点 + 文字 */
.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.pill::before {
  content: '';
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.pill.mono {
  font-size: 11px;
  letter-spacing: 0.02em;
}

.badge--pass::before {
  background: var(--color-success);
}

.badge--warn::before {
  background: var(--color-amber);
}

.badge--danger {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.badge--danger::before {
  background: var(--color-danger);
}

.badge--neutral {
  color: var(--color-muted);
}

/* 无反馈：去掉圆点，弱化显示 */
.badge--empty {
  border-color: transparent;
  color: var(--color-subtle);
  padding-inline: 0;
}

.badge--empty::before {
  display: none;
}

.actions-cell {
  text-align: right;
  white-space: nowrap;
}

.actions-cell button + button {
  margin-left: 6px;
}

.action-btn,
.detail-btn,
.pager-btns button {
  min-height: 26px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.action-btn:enabled:hover,
.detail-btn:hover,
.pager-btns button:enabled:hover {
  background: var(--color-surface-muted);
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.action-btn:disabled,
.save-btn:disabled,
.pager-btns button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.detail-row td {
  padding: 14px 16px;
  background: var(--color-surface-subtle);
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
}

.detail-block {
  display: grid;
  gap: 8px;
  align-content: start;
}

.detail-block h3 {
  margin: 0;
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.detail-block p {
  margin: 0;
  color: var(--color-ink-secondary);
  font-size: 12.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.detail-block p strong {
  color: var(--color-muted);
  font-weight: 500;
}

.meta-line {
  color: var(--color-subtle);
  font-size: 11px;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: var(--color-surface);
  color: var(--color-ink-secondary);
  font-size: 11px;
}

.chunks {
  display: grid;
  gap: 6px;
}

.chunk-item {
  padding: 8px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  font-size: 12px;
}

.chunk-item span {
  display: block;
  margin-bottom: 3px;
  color: var(--color-muted);
  font-size: 11px;
}

.ai-scores {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}

.ai-score-item {
  padding: 8px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight);
}

.ai-score-item span {
  display: block;
  color: var(--color-muted);
  font-size: 11px;
}

/* 评分数字：等宽 */
.ai-score-item strong {
  display: block;
  margin-top: 3px;
  color: var(--color-ink);
  font-size: 15px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
}

.rationale {
  padding: 8px 10px;
  border: 1px solid var(--color-line);
  border-left: 2px solid var(--color-brand);
  border-radius: var(--radius-control);
  background: var(--color-surface);
}

.error-note {
  color: var(--color-danger) !important;
}

.muted-note {
  color: var(--color-muted) !important;
}

.review-form {
  display: grid;
  gap: 10px;
  margin-top: 6px;
  padding-top: 12px;
  border-top: 1px solid var(--color-line);
}

.review-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.review-fields label,
.notes-field {
  display: grid;
  gap: 4px;
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 500;
}

.review-actions {
  display: flex;
  justify-content: flex-end;
}

/* 保存：高对比反色主按钮 */
.save-btn {
  min-height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-control);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  color: var(--color-cta-ink);
  font-size: 12px;
  font-weight: 500;
  transition: background-color 0.14s ease;
}

.save-btn:enabled:hover {
  background: var(--color-cta-hover);
}

.pager {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  color: var(--color-subtle);
  font-size: 11.5px;
}

.pager-btns {
  display: flex;
  gap: 6px;
}

@media (max-width: 900px) {
  .detail-grid,
  .review-fields,
  .ai-scores {
    grid-template-columns: 1fr;
  }
}
</style>
