<script setup lang="ts">
import { reactive, shallowRef } from 'vue'
import type { FeedbackReviewInput, OnlineEvaluationRecord } from '../../types/api'
import type { OnlineEvaluationFilters } from '../../composables/useOnlineEvaluation'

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

const answerStatusLabels: Record<string, string> = {
  answered: '已回答',
  insufficient_evidence: '证据不足',
  refused: '安全拒答',
}

const feedbackReasonLabels: Record<string, string> = {
  answer_incorrect: '回答不准确',
  citation_unsupported: '引用不支撑',
  answer_incomplete: '回答不完整',
  answer_not_found: '未找到答案',
  false_refusal: '误拒答',
  unsafe_or_unnecessary_answer: '越界回答',
  response_too_slow: '响应过慢',
  other: '其他',
}

const rootCauseOptions = [
  { value: '', label: '未标注' },
  { value: 'retrieval_failure', label: '召回失败 (retrieval_failure)' },
  { value: 'rerank_failure', label: '重排失败 (rerank_failure)' },
  { value: 'answer_generation_failure', label: '生成错误 (answer_generation_failure)' },
  { value: 'citation_failure', label: '引用绑定问题 (citation_failure)' },
  { value: 'refusal_failure', label: '拒答策略失误 (refusal_failure)' },
  { value: 'knowledge_gap', label: '手册未覆盖 (knowledge_gap)' },
  { value: 'question_unclear', label: '提问表述不清 (question_unclear)' },
  { value: 'unknown', label: '其他原因 (unknown)' },
]

const reviewChoices = [
  { value: '', label: '未标注' },
  { value: 'true', label: '符合 (true)' },
  { value: 'false', label: '不符合 (false)' },
  { value: 'not_applicable', label: '不适用 (N/A)' },
  { value: 'unknown', label: '待确认 (unknown)' },
]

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
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString('zh-CN')
}

function feedbackText(record: OnlineEvaluationRecord): string {
  if (record.feedback_type === 'helpful') return '有帮助'
  if (record.feedback_type === 'unhelpful') {
    const reason = record.feedback_reason ? (feedbackReasonLabels[record.feedback_reason] ?? record.feedback_reason) : ''
    return reason ? `需改进 · ${reason}` : '需改进'
  }
  return '—'
}

function scoreLabel(record: OnlineEvaluationRecord): string {
  const ev = record.online_evaluation
  if (!ev) return '未评测'
  if (ev.status === 'failed') return '评测失败'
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
</script>

<template>
  <section class="online-table" aria-labelledby="online-records-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">REAL CONVERSATION SAMPLES · {{ total }}</span>
        <h2 id="online-records-title">真实对话样本与复核明细</h2>
      </div>

      <div class="filter-bar">
        <label>
          <span>用户反馈</span>
          <select
            aria-label="筛选用户反馈"
            :value="filters.feedbackType"
            @change="emit('updateFilters', { feedbackType: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">全部</option>
            <option value="unhelpful">仅需改进</option>
            <option value="helpful">有帮助</option>
            <option value="none">无反馈</option>
          </select>
        </label>
        <label>
          <span>AI 评测状态</span>
          <select
            aria-label="筛选 AI 评测状态"
            :value="filters.evalStatus"
            @change="emit('updateFilters', { evalStatus: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">全部</option>
            <option value="unscored">未评测</option>
            <option value="completed">已完成</option>
            <option value="failed">评测失败</option>
          </select>
        </label>
        <label>
          <span>AI 判定</span>
          <select
            aria-label="筛选 AI 判定"
            :value="filters.verdict"
            @change="emit('updateFilters', { verdict: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">全部</option>
            <option value="pass">PASS</option>
            <option value="warn">WARN</option>
            <option value="fail">FAIL</option>
          </select>
        </label>
        <label>
          <span>回答状态</span>
          <select
            aria-label="筛选回答状态"
            :value="filters.answerStatus"
            @change="emit('updateFilters', { answerStatus: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">全部</option>
            <option value="answered">已回答</option>
            <option value="insufficient_evidence">证据不足</option>
            <option value="refused">安全拒答</option>
          </select>
        </label>
      </div>
    </div>

    <div v-if="loading && !records.length" class="empty-box">正在加载真实对话记录…</div>
    <div v-else-if="!records.length" class="empty-box">当前筛选条件下暂无对话记录。</div>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th scope="col">时间</th>
            <th scope="col">用户问题</th>
            <th scope="col">状态</th>
            <th scope="col">用户反馈</th>
            <th scope="col">引用</th>
            <th scope="col">AI 评分</th>
            <th scope="col">人工复核</th>
            <th scope="col"><span class="sr-only">操作</span></th>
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
                <span class="pill">{{ answerStatusLabels[record.answer_status] ?? record.answer_status }}</span>
              </td>
              <td>
                <span class="pill" :class="record.feedback_type === 'unhelpful' ? 'badge--warn' : ''">
                  {{ feedbackText(record) }}
                </span>
              </td>
              <td class="mono">{{ record.citations.length }}</td>
              <td>
                <span class="pill mono" :class="scoreBadgeClass(record)">
                  {{ scoreLabel(record) }}
                </span>
              </td>
              <td>
                <span class="pill" :class="hasReview(record) ? 'badge--pass' : 'badge--neutral'">
                  {{ hasReview(record) ? '已复核' : '待复核' }}
                </span>
              </td>
              <td class="actions-cell">
                <button
                  type="button"
                  class="action-btn"
                  :disabled="!judgeConfigured || Boolean(evaluatingIds[record.id])"
                  @click="emit('evaluateOne', record.id, Boolean(record.online_evaluation))"
                >
                  {{ evaluatingIds[record.id] ? '评分中…' : record.online_evaluation ? '重评' : 'AI 评测' }}
                </button>
                <button
                  type="button"
                  class="detail-btn"
                  :aria-expanded="expandedId === record.id"
                  @click="toggleExpand(record)"
                >
                  {{ expandedId === record.id ? '收起' : '详情' }}
                </button>
              </td>
            </tr>

            <tr v-if="expandedId === record.id" class="detail-row">
              <td colspan="8">
                <div class="detail-grid">
                  <div class="detail-block">
                    <h3>问答快照与检索依据</h3>
                    <p><strong>完整问题：</strong>{{ record.question }}</p>
                    <p><strong>系统回答：</strong>{{ record.answer }}</p>
                    <p class="meta-line mono">
                      request_id={{ record.request_id }}
                      <template v-if="record.latency_ms !== null && record.latency_ms !== undefined">
                        · latency={{ Math.round(record.latency_ms) }} ms
                      </template>
                    </p>
                    <div v-if="record.citations.length" class="chips">
                      <span v-for="(c, idx) in record.citations" :key="idx" class="chip mono">
                        {{ c.document_name ?? c.source_file ?? '手册' }} p.{{ c.page ?? c.page_number ?? '?' }}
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
                    <h3>AI 裁判评分结果</h3>
                    <template v-if="record.online_evaluation?.status === 'completed'">
                      <div class="ai-scores">
                        <div class="ai-score-item">
                          <span>忠实度 Faithfulness</span>
                          <strong class="mono">{{ record.online_evaluation.faithfulness_score?.toFixed(2) ?? '—' }}</strong>
                        </div>
                        <div class="ai-score-item">
                          <span>相关性 Relevance</span>
                          <strong class="mono">{{ record.online_evaluation.answer_relevance_score?.toFixed(2) ?? '—' }}</strong>
                        </div>
                        <div class="ai-score-item">
                          <span>引用支撑 CitationSupport</span>
                          <strong class="mono">{{ record.online_evaluation.citation_support_score?.toFixed(2) ?? '—' }}</strong>
                        </div>
                        <div class="ai-score-item">
                          <span>综合得分 / 触发方式</span>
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
                      上次 AI 评测失败：{{ record.online_evaluation.error_message }}
                    </p>
                    <p v-else class="muted-note">尚未触发 AI 评测，可点击右侧「AI 评测」按钮按需打分。</p>

                    <form v-if="reviewDrafts[record.id]" class="review-form" @submit.prevent="submitDraft(record.id)">
                      <h3>人工复核标注</h3>
                      <div class="review-fields">
                        <label>
                          <span>答案正确</span>
                          <select v-model="reviewDrafts[record.id].answer_correct">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>内容完整</span>
                          <select v-model="reviewDrafts[record.id].answer_complete">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>引用支撑</span>
                          <select v-model="reviewDrafts[record.id].citation_supported">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>拒答恰当</span>
                          <select v-model="reviewDrafts[record.id].refusal_appropriate">
                            <option v-for="opt in reviewChoices" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                        <label>
                          <span>根因归类</span>
                          <select v-model="reviewDrafts[record.id].root_cause">
                            <option v-for="opt in rootCauseOptions" :key="opt.value" :value="opt.value || null">{{ opt.label }}</option>
                          </select>
                        </label>
                      </div>
                      <label class="notes-field">
                        <span>复核备注</span>
                        <input
                          v-model="reviewDrafts[record.id].review_notes"
                          type="text"
                          maxlength="2000"
                          placeholder="填写人工复核结论或改写建议"
                        >
                      </label>
                      <div class="review-actions">
                        <button type="submit" class="save-btn" :disabled="Boolean(reviewSavingIds[record.id])">
                          {{ reviewSavingIds[record.id] ? '保存中…' : '保存复核' }}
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
      <span class="mono">显示 {{ offset + 1 }}–{{ Math.min(offset + records.length, total) }} / {{ total }} 条</span>
      <div class="pager-btns">
        <button type="button" :disabled="offset <= 0 || loading" @click="emit('pageChange', offset - limit)">上一页</button>
        <button type="button" :disabled="offset + limit >= total || loading" @click="emit('pageChange', offset + limit)">下一页</button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.online-table {
  padding: 20px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
  flex-wrap: wrap;
}

.eyebrow {
  color: var(--color-cobalt);
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

h2 {
  margin: 4px 0 0;
  font-size: 18px;
  color: var(--color-ink);
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.filter-bar label {
  display: grid;
  gap: 4px;
  color: var(--color-muted);
  font-size: 11.5px;
}

.filter-bar select {
  min-height: 34px;
  min-width: 120px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-ink);
  font-size: 12.5px;
}

.empty-box {
  margin-top: 16px;
  padding: 18px;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface-subtle);
  font-size: 13.5px;
}

.table-wrap {
  margin-top: 16px;
  overflow-x: auto;
}

table {
  width: 100%;
  border-collapse: collapse;
}

th {
  padding: 10px 10px;
  border-bottom: 1px solid var(--color-line-strong);
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 700;
  text-align: left;
  text-transform: uppercase;
  white-space: nowrap;
}

td {
  padding: 11px 10px;
  border-bottom: 1px solid var(--color-line);
  font-size: 13px;
  vertical-align: top;
}

.time-cell {
  font-size: 11.5px;
  color: var(--color-muted);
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
}

.pill {
  display: inline-block;
  padding: 3px 8px;
  border: 1px solid var(--color-line);
  border-radius: 999px;
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  white-space: nowrap;
}

.badge--pass {
  border-color: var(--color-success-border);
  background: var(--color-success-soft);
  color: var(--color-success);
}

.badge--warn {
  border-color: var(--color-amber-border);
  background: var(--color-amber-soft);
  color: var(--color-amber);
}

.badge--danger {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.badge--neutral {
  border-color: var(--color-line);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
}

.actions-cell {
  display: flex;
  gap: 6px;
  white-space: nowrap;
}

.action-btn,
.detail-btn,
.save-btn,
.pager-btns button {
  min-height: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 12px;
}

.action-btn {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-weight: 600;
}

.action-btn:disabled,
.save-btn:disabled,
.pager-btns button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.detail-row td {
  background: var(--color-surface-subtle);
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  padding: 6px 4px;
}

.detail-block {
  display: grid;
  gap: 8px;
  align-content: start;
}

.detail-block h3 {
  margin: 0;
  font-size: 13px;
  color: var(--color-ink);
}

.detail-block p {
  margin: 0;
  color: var(--color-ink-secondary);
  font-size: 12.5px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.meta-line {
  color: var(--color-muted);
  font-size: 11px;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  padding: 3px 8px;
  border: 1px solid var(--color-brand-border);
  border-radius: 999px;
  background: var(--color-surface);
  color: var(--color-brand);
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
  color: var(--color-brand);
  font-size: 11px;
}

.ai-scores {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.ai-score-item {
  padding: 8px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface);
}

.ai-score-item span {
  display: block;
  color: var(--color-muted);
  font-size: 11px;
}

.ai-score-item strong {
  display: block;
  margin-top: 4px;
  color: var(--color-ink);
  font-size: 13px;
}

.rationale {
  padding: 10px;
  border-left: 3px solid var(--color-brand);
  border-radius: var(--radius-control);
  background: var(--color-surface);
}

.error-note {
  color: var(--color-danger);
}

.muted-note {
  color: var(--color-muted);
}

.review-form {
  display: grid;
  gap: 10px;
  margin-top: 6px;
  padding-top: 10px;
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
  font-size: 11.5px;
}

.review-fields select,
.notes-field input {
  min-height: 32px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 12.5px;
}

.review-actions {
  display: flex;
  justify-content: flex-end;
}

.save-btn {
  background: var(--color-brand-gradient);
  border: 0;
  color: #ffffff;
  font-weight: 600;
}

.pager {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 14px;
  color: var(--color-muted);
  font-size: 12px;
}

.pager-btns {
  display: flex;
  gap: 8px;
}

@media (max-width: 900px) {
  .detail-grid,
  .review-fields,
  .ai-scores {
    grid-template-columns: 1fr;
  }
}
</style>
