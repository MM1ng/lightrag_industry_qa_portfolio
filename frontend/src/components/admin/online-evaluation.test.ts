import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { useSessionStore } from '../../app/stores/session'
import OnlineEvaluationSummary from './OnlineEvaluationSummary.vue'
import OnlineEvaluationTable from './OnlineEvaluationTable.vue'
import EvaluationView from '../../views/admin/EvaluationView.vue'
import type { OnlineEvaluationFilters } from '../../composables/useOnlineEvaluation'
import type {
  EvaluationDashboard,
  OnlineEvaluationListResponse,
  OnlineEvaluationRecord,
  OnlineEvaluationSummary as OnlineSummaryData,
} from '../../types/api'

function makeSummary(overrides: Partial<OnlineSummaryData> = {}): OnlineSummaryData {
  return {
    window_days: 30,
    total_queries: 12,
    answered_count: 10,
    insufficient_evidence_count: 2,
    refused_count: 0,
    citation_presence_rate: { numerator: 9, denominator: 10, value: 0.9 },
    empty_evidence_rate: { numerator: 1, denominator: 10, value: 0.1 },
    refusal_rate: { numerator: 2, denominator: 12, value: 2 / 12 },
    feedback_count: 4,
    helpful_count: 3,
    unhelpful_count: 1,
    feedback_coverage_rate: { numerator: 4, denominator: 12, value: 4 / 12 },
    negative_feedback_rate: { numerator: 1, denominator: 4, value: 0.25 },
    latency_sample_count: 12,
    latency_avg_ms: 1450,
    latency_p50_ms: 1200,
    latency_p95_ms: 2800,
    ai_evaluated_count: 3,
    ai_failed_count: 0,
    ai_pass_count: 2,
    ai_warn_count: 1,
    ai_fail_count: 0,
    avg_faithfulness: 0.89,
    avg_answer_relevance: 0.91,
    avg_citation_support: 0.86,
    avg_overall_score: 0.89,
    sample_rate: 0,
    judge_model: 'qwen-plus',
    judge_configured: true,
    ...overrides,
  }
}

function makeRecord(overrides: Partial<OnlineEvaluationRecord> = {}): OnlineEvaluationRecord {
  return {
    id: 'rec-1',
    request_id: 'req-1',
    trace_id: 'trace-1',
    knowledge_base_id: 'kb-1',
    generation_id: 'gen-1',
    question: '离心泵停机前应先关闭哪个阀门？',
    answer: '应先关闭出口隔离阀再停电机。[1]',
    answer_status: 'answered',
    feedback_type: 'unhelpful',
    feedback_reason: 'answer_incomplete',
    feedback_comment: null,
    citations: [{ document_name: 'manual.pdf', page: 12, chunk_id: 'c-1' }],
    retrieved_chunks: [{ chunk_id: 'c-1', document_name: 'manual.pdf', page: 12, content_excerpt: '停机前先关闭出口阀。' }],
    latency_ms: 1240,
    created_at: '2026-11-24T05:00:00Z',
    updated_at: '2026-11-24T05:00:00Z',
    review_result: {},
    online_evaluation: {
      id: 'ev-1',
      status: 'completed',
      trigger_mode: 'manual',
      judge_model: 'qwen-plus',
      faithfulness_score: 0.92,
      answer_relevance_score: 0.88,
      citation_support_score: 0.9,
      overall_score: 0.9,
      verdict: 'pass',
      rationale: '忠实于手册第 12 页步骤，建议补充盘车说明。',
      evaluated_at: '2026-11-24T05:01:00Z',
    },
    ...overrides,
  }
}

const defaultFilters: OnlineEvaluationFilters = {
  days: 30,
  feedbackType: '',
  evalStatus: '',
  verdict: '',
  answerStatus: '',
}

describe('Online Evaluation UI', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
    const store = useSessionStore()
    store.selectKnowledgeBase('kb-1')
    store.enterAdminMode('admin-token')
  })

  it('renders telemetry & AI scores and confirms before triggering batch evaluation', async () => {
    const wrapper = mount(OnlineEvaluationSummary, {
      attachTo: document.body,
      props: {
        summary: makeSummary(),
        loading: false,
        batchEvaluating: false,
      },
    })

    expect(wrapper.text()).toContain('90.0%')
    expect(wrapper.text()).toContain('1200 ms')
    expect(wrapper.text()).toContain('0.89')
    expect(wrapper.text()).toContain('按需手动触发 · 自动采样 0%')

    await wrapper.find('.batch-btn').trigger('click')
    expect(wrapper.emitted('evaluateBatch')).toBeUndefined()
    expect(document.body.textContent).toContain('批量运行在线 AI 评测')

    const confirmBtn = [...document.body.querySelectorAll('button')].find((b) => b.textContent?.includes('确认评测'))
    confirmBtn?.click()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('evaluateBatch')).toEqual([[5]])
    wrapper.unmount()
  })

  it('expands record details, triggers single AI eval, and saves manual review', async () => {
    const wrapper = mount(OnlineEvaluationTable, {
      props: {
        records: [makeRecord({ online_evaluation: null })],
        total: 1,
        offset: 0,
        limit: 15,
        filters: defaultFilters,
        loading: false,
        judgeConfigured: true,
        evaluatingIds: {},
        reviewSavingIds: {},
      },
    })

    await wrapper.find('.action-btn').trigger('click')
    expect(wrapper.emitted('evaluateOne')).toEqual([['rec-1', false]])

    await wrapper.find('.detail-btn').trigger('click')
    expect(wrapper.find('.detail-row').exists()).toBe(true)
    expect(wrapper.text()).toContain('manual.pdf p.12')

    const selects = wrapper.findAll('.review-fields select')
    await selects[0].setValue('false')
    await wrapper.find('.notes-field input').setValue('缺少停机后盘车步骤')
    await wrapper.find('.review-form').trigger('submit')

    const emittedReview = wrapper.emitted('saveReview')
    expect(emittedReview?.[0]?.[0]).toBe('rec-1')
    expect(emittedReview?.[0]?.[1]).toMatchObject({
      answer_correct: 'false',
      review_notes: '缺少停机后盘车步骤',
    })
  })

  it('switches EvaluationView between offline gate and online evaluation tabs on demand', async () => {
    const offlineDash: EvaluationDashboard = {
      knowledge_base: { id: 'kb-1', name: 'Demo KB', active_generation_id: 'g-1' },
      active_generation: { id: 'g-1', generation: 'g-001', status: 'active', backend: 'qdrant' },
      comparison_generation: null,
      current: null,
      comparison: { status: 'not_comparable', reason: '暂无可对比产物', metrics: {}, questions: [] },
      available_generations: [],
    }
    const onlineList: OnlineEvaluationListResponse = {
      items: [makeRecord()],
      total: 1,
      offset: 0,
      limit: 15,
    }

    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.includes('/online/summary')) return new Response(JSON.stringify(makeSummary()), { status: 200 })
      if (url.includes('/online/records')) return new Response(JSON.stringify(onlineList), { status: 200 })
      return new Response(JSON.stringify(offlineDash), { status: 200 })
    })

    const wrapper = mount(EvaluationView)
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    expect(wrapper.find('#tab-offline').attributes('aria-selected')).toBe('true')

    await wrapper.find('#tab-online').trigger('click')
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('在线对话评测总览')
      expect(wrapper.text()).toContain('离心泵停机前应先关闭哪个阀门？')
    })
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/online/summary'))).toBe(true)
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/online/records'))).toBe(true)
  })
})
