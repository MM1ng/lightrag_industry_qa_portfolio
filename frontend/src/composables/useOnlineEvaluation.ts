import { computed, shallowRef } from 'vue'
import { ApiClient, ApiClientError } from '../api/client'
import { useSessionStore } from '../app/stores/session'
import { t } from '../i18n'
import type {
  FeedbackReviewInput,
  OnlineEvaluationRecord,
  OnlineEvaluationSummary,
} from '../types/api'

export interface OnlineEvaluationFilters {
  days: number
  feedbackType: string
  evalStatus: string
  verdict: string
  answerStatus: string
}

export function useOnlineEvaluation() {
  const session = useSessionStore()
  const client = new ApiClient('', () => session.adminToken)

  const summary = shallowRef<OnlineEvaluationSummary | null>(null)
  const records = shallowRef<OnlineEvaluationRecord[]>([])
  const total = shallowRef(0)
  const offset = shallowRef(0)
  const limit = shallowRef(15)
  const loading = shallowRef(false)
  const error = shallowRef('')
  const actionNotice = shallowRef('')
  const actionError = shallowRef('')
  const batchEvaluating = shallowRef(false)
  const evaluatingIds = shallowRef<Record<string, boolean>>({})
  const reviewSavingIds = shallowRef<Record<string, boolean>>({})
  const hasLoadedOnce = shallowRef(false)

  const filters = shallowRef<OnlineEvaluationFilters>({
    days: 30,
    feedbackType: '',
    evalStatus: '',
    verdict: '',
    answerStatus: '',
  })

  const kbId = computed(() => session.activeKnowledgeBaseId)

  async function load(resetOffset = false) {
    if (!kbId.value) return
    if (resetOffset) offset.value = 0
    loading.value = true
    error.value = ''
    try {
      const f = filters.value
      const [summaryRes, listRes] = await Promise.all([
        client.getOnlineEvaluationSummary(kbId.value, undefined, f.days),
        client.listOnlineEvaluationRecords({
          knowledgeBaseId: kbId.value,
          answerStatus: f.answerStatus || undefined,
          feedbackType: f.feedbackType || undefined,
          evalStatus: f.evalStatus || undefined,
          verdict: f.verdict || undefined,
          days: f.days,
          offset: offset.value,
          limit: limit.value,
        }),
      ])
      summary.value = summaryRes
      records.value = listRes.items
      total.value = listRes.total
      hasLoadedOnce.value = true
    } catch (cause) {
      error.value = cause instanceof ApiClientError ? cause.message : t('adminEval.onlineErrLoad')
    } finally {
      loading.value = false
    }
  }

  function updateFilters(patch: Partial<OnlineEvaluationFilters>) {
    filters.value = { ...filters.value, ...patch }
    void load(true)
  }

  function changePage(nextOffset: number) {
    offset.value = Math.max(0, nextOffset)
    void load(false)
  }

  async function evaluateOne(recordId: string, force = false) {
    actionError.value = ''
    actionNotice.value = ''
    evaluatingIds.value = { ...evaluatingIds.value, [recordId]: true }
    try {
      const updated = await client.evaluateOnlineRecord(recordId, force)
      records.value = records.value.map((row) => (row.id === recordId ? updated : row))
      if (kbId.value) {
        summary.value = await client.getOnlineEvaluationSummary(kbId.value, undefined, filters.value.days)
      }
      actionNotice.value = updated.online_evaluation?.status === 'completed'
        ? t('adminEval.singlePass', { score: (updated.online_evaluation.overall_score ?? 0).toFixed(2) })
        : t('adminEval.singleFail', { msg: updated.online_evaluation?.error_message || t('adminEval.singleFailFallback') })
    } catch (cause) {
      actionError.value = cause instanceof ApiClientError ? cause.message : t('adminEval.singleTriggerFail')
    } finally {
      const next = { ...evaluatingIds.value }
      delete next[recordId]
      evaluatingIds.value = next
    }
  }

  async function evaluateBatch(batchLimit = 5) {
    if (!kbId.value) return
    actionError.value = ''
    actionNotice.value = ''
    batchEvaluating.value = true
    try {
      const res = await client.evaluateOnlineBatch({
        knowledge_base_id: kbId.value,
        feedback_type: filters.value.feedbackType || null,
        limit: batchLimit,
        only_unscored: true,
      })
      actionNotice.value = res.requested === 0
        ? t('adminEval.batchEmpty')
        : t('adminEval.batchDone', { requested: res.requested, evaluated: res.evaluated, failed: res.failed })
      await load(false)
    } catch (cause) {
      actionError.value = cause instanceof ApiClientError ? cause.message : t('adminEval.batchFail')
    } finally {
      batchEvaluating.value = false
    }
  }

  async function saveReview(recordId: string, input: FeedbackReviewInput) {
    actionError.value = ''
    actionNotice.value = ''
    reviewSavingIds.value = { ...reviewSavingIds.value, [recordId]: true }
    try {
      const updated = await client.submitFeedbackReview(recordId, input)
      records.value = records.value.map((row) =>
        row.id === recordId ? { ...row, review_result: updated.review_result } : row,
      )
      actionNotice.value = t('adminEval.reviewSaved')
    } catch (cause) {
      actionError.value = cause instanceof ApiClientError ? cause.message : t('adminEval.reviewFail')
    } finally {
      const next = { ...reviewSavingIds.value }
      delete next[recordId]
      reviewSavingIds.value = next
    }
  }

  return {
    summary,
    records,
    total,
    offset,
    limit,
    filters,
    loading,
    error,
    actionNotice,
    actionError,
    batchEvaluating,
    evaluatingIds,
    reviewSavingIds,
    hasLoadedOnce,
    kbId,
    load,
    updateFilters,
    changePage,
    evaluateOne,
    evaluateBatch,
    saveReview,
  }
}
