import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import EvaluationComparison from './EvaluationComparison.vue'
import EvaluationQuestionTable from './EvaluationQuestionTable.vue'
import EvaluationSummary from './EvaluationSummary.vue'
import GenerationActions from './GenerationActions.vue'
import type { EvaluationComparison as EvaluationComparisonData, EvaluationGeneration, EvaluationResult, GenerationSummary } from '../../types/api'

const emptyComparison: EvaluationComparisonData = {
  status: 'not_comparable',
  reason: '仅单侧结果',
  metrics: {},
  questions: [],
}

function makeEvalGen(overrides: Partial<EvaluationGeneration> = {}): EvaluationGeneration {
  return {
    id: 'g-1',
    generation: 'g907761ec7e5a5d2528c3c90b',
    status: 'active',
    backend: 'qdrant',
    ...overrides,
  }
}

function makeResult(overrides: Partial<EvaluationResult> = {}): EvaluationResult {
  return {
    status: 'passed',
    passed: true,
    validation_run_id: 'run-1',
    finished_at: '2026-11-04T03:00:04.001034',
    source: { artifact_name: 'run-1.jsonl', schema: 'g1-validation-v1', path_available: true },
    metrics: {
      question_count: 2,
      positive_match_count: 1,
      positive_question_count: 1,
      negative_passed_count: 1,
      negative_question_count: 1,
      citation_gate: true,
      trace_gate: true,
      latency_ms: 1200,
    },
    gates: { citation: true, trace: true, negative_unsupported: true },
    questions: [
      {
        id: 'S001',
        query: 'SUMMIT 2196 存放要求？',
        expects_evidence: true,
        answer_status: 'success',
        answer_sha256: '9d66c3a97eccd9367276e272cc7e580a',
        negative_case_passed: true,
        citation_trace: [{ document_name: '2196-ANSI-Manual-Chinese.pdf', page: 9 }],
        trace_complete: true,
        latency_ms: 1000,
      },
      {
        id: 'N001',
        query: 'Wi-Fi 密码怎么设？',
        expects_evidence: false,
        answer_status: 'insufficient_evidence',
        answer_sha256: 'f7f56536dd4ad5a25d0243871ece1058',
        negative_case_passed: true,
        citation_trace: [],
        trace_complete: true,
        latency_ms: 1400,
      },
    ],
    ...overrides,
  }
}

describe('EvaluationQuestionTable & EvaluationSummary & GenerationActions', () => {
  it('distinguishes hashed positive answers from valid negative refusals', async () => {
    const wrapper = mount(EvaluationQuestionTable, {
      props: { result: makeResult(), comparison: emptyComparison },
    })

    const detailButtons = wrapper.findAll('button.detail')
    await detailButtons[0].trigger('click')
    expect(wrapper.find('.detail-content').text()).toContain('未记录答案明文（摘要 9d66c3a97ecc）')
    expect(wrapper.find('.detail-content').text()).not.toContain('正确拒答')

    await detailButtons[1].trigger('click')
    expect(wrapper.find('.detail-content').text()).toContain('正确拒答')
  })

  it('displays em-dash instead of FAIL when gate values are null (BLOCKED)', () => {
    const blocked = makeResult({
      status: 'blocked',
      passed: false,
      metrics: {
        question_count: 0,
        positive_match_count: 0,
        positive_question_count: 0,
        negative_passed_count: 0,
        negative_question_count: 0,
        citation_gate: null,
        trace_gate: null,
        latency_ms: 0,
      },
    })
    const wrapper = mount(EvaluationSummary, { props: { result: blocked } })
    const metricTexts = wrapper.findAll('.metric strong').map((el) => el.text())
    expect(metricTexts[2]).toBe('—')
    expect(metricTexts[3]).toBe('—')
  })

  it('disables validate only when generation status is terminal/active while preserving 4-button order', () => {
    const makeGen = (status: string): GenerationSummary => ({
      id: 'g-1',
      knowledge_base_id: 'kb-1',
      generation: 'gen-001',
      status,
      backend: 'qdrant',
    })

    const activeWrapper = mount(GenerationActions, { props: { generation: makeGen('active') } })
    const buttons = activeWrapper.findAll('.actions button')
    expect(buttons.map((b) => b.text())).toEqual(['验证', 'Diff', 'Promote', 'Rollback'])
    expect(buttons[0].attributes('disabled')).toBeDefined()
    expect(buttons[1].attributes('disabled')).toBeUndefined()

    const archivedWrapper = mount(GenerationActions, { props: { generation: makeGen('archived') } })
    expect(archivedWrapper.findAll('.actions button')[0].attributes('disabled')).toBeDefined()

    const failedWrapper = mount(GenerationActions, { props: { generation: makeGen('failed') } })
    expect(failedWrapper.findAll('.actions button')[0].attributes('disabled')).toBeDefined()

    const readyWrapper = mount(GenerationActions, { props: { generation: makeGen('ready') } })
    expect(readyWrapper.findAll('.actions button')[0].attributes('disabled')).toBeUndefined()

    const buildingWrapper = mount(GenerationActions, { props: { generation: makeGen('building') } })
    expect(buildingWrapper.findAll('.actions button')[0].attributes('disabled')).toBeUndefined()
  })

  it('renders generation context and Chinese reason when comparison is not_comparable', () => {
    const reason = '对比版本为旧格式评估产物（legacy-canonical-jsonl），缺少题集指纹，无法与新版评估产物（g1-validation-v1）直接对比；后续新建 Generation 并完成新版验证后即可自动对比。'
    const wrapper = mount(EvaluationComparison, {
      props: {
        current: makeResult(),
        currentGeneration: makeEvalGen(),
        comparisonGeneration: makeEvalGen({ id: 'g-0', generation: 'g9b05e83c30b45eb7da1c5224', status: 'archived' }),
        comparison: {
          status: 'not_comparable',
          reason,
          metrics: {},
          questions: [],
        },
      },
    })

    const contextText = wrapper.find('.compare-context').text()
    expect(contextText).toContain('g907761ec7e5a5d2528c3c90b')
    expect(contextText).toContain('active')
    expect(contextText).toContain('g9b05e83c30b45eb7da1c5224')
    expect(contextText).toContain('archived')
    expect(wrapper.find('.notice').text()).toBe(reason)
    expect(wrapper.find('.compare-grid').exists()).toBe(false)

    const singleSide = mount(EvaluationComparison, {
      props: {
        current: makeResult(),
        currentGeneration: makeEvalGen(),
        comparisonGeneration: null,
        comparison: emptyComparison,
      },
    })
    expect(singleSide.find('.compare-context').text()).toContain('暂无可对比历史版本')
  })

  it('renders metric delta summary when comparison is comparable', () => {
    const wrapper = mount(EvaluationComparison, {
      props: {
        current: makeResult(),
        currentGeneration: makeEvalGen(),
        comparisonGeneration: makeEvalGen({ id: 'g-0', generation: 'g-prev', status: 'archived' }),
        comparison: {
          status: 'comparable',
          reason: null,
          metrics: { positive_match_count: 1, latency_ms: -200 },
          questions: [],
        },
      },
    })

    expect(wrapper.find('.compare-grid').exists()).toBe(true)
    expect(wrapper.find('.delta-box strong').text()).toBe('2 项')
    expect(wrapper.find('.notice').exists()).toBe(false)
  })
})
