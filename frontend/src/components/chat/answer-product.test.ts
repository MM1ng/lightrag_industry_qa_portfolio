import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AnswerMessage from './AnswerMessage.vue'
import type { AssistantMessage } from '../../app/stores/session'
import type { QueryResult } from '../../types/api'

function message(result: Partial<QueryResult>): AssistantMessage {
  return {
    id: 'm1',
    role: 'assistant',
    question: '2288H V7 和 1288H V7 的内存插槽分别是多少？',
    createdAt: '2026-12-15T00:00:00Z',
    result: { request_id: 'r1', status: 'success', answer: '', citations: [], claims: [], evidence: [], latency_ms: 1000, ...result } as QueryResult,
  }
}

const citations = [
  { citation_id: 'cite_1', evidence_id: 'E1', document_name: '2288H.pdf', document_id: 'd1', page: 3, chunk_id: 'c1' },
  { citation_id: 'cite_2', evidence_id: 'E2', document_name: '1288H.pdf', document_id: 'd2', page: 2, chunk_id: 'c2' },
]

describe('AnswerMessage product improvements', () => {
  it('renders a markdown comparison table with clickable citations in cells', async () => {
    const answer = '| 型号 | 内存插槽 |\n| --- | --- |\n| 2288H V7 | 32 [1] |\n| 1288H V7 | 32 [2] |'
    const wrapper = mount(AnswerMessage, { props: { message: message({ answer, citations }) } })
    expect(wrapper.findAll('.answer-body th').map((th) => th.text())).toEqual(['型号', '内存插槽'])
    expect(wrapper.findAll('.answer-body tbody tr')).toHaveLength(2)
    await wrapper.get('.answer-body td button[data-cite-index="2"]').trigger('click')
    expect(wrapper.emitted('selectCitation')).toEqual([['cite_2']])
  })

  it('shows live progress steps while an answer is pending', () => {
    const t0 = performance.now() - 3000
    const wrapper = mount(AnswerMessage, {
      props: {
        message: {
          id: 'p1', role: 'pending', stage: 'generating', text: '', thinkingText: '',
          startedAt: t0, stageMarks: { retrieving: t0, generating: t0 + 2000 },
        },
      },
    })
    const steps = wrapper.findAll('.answer-step')
    expect(steps.map((step) => step.classes().find((name) => name.startsWith('answer-step--')))).toEqual([
      'answer-step--done', 'answer-step--active', 'answer-step--pending',
    ])
    expect(steps[0].text()).toContain('2.0s')
    wrapper.unmount()
  })

  it('offers next steps after insufficient evidence and emits retry options', async () => {
    const wrapper = mount(AnswerMessage, {
      props: { message: message({ status: 'insufficient_evidence', answer: '手册中未检索到充分依据。' }) },
    })
    const actions = wrapper.findAll('.next-action')
    expect(actions).toHaveLength(3)
    await actions[0].trigger('click')
    await actions[1].trigger('click')
    await actions[2].trigger('click')
    expect(wrapper.emitted('retryWith')).toEqual([
      [{ question: '2288H V7 和 1288H V7 的内存插槽分别是多少？', mode: 'global' }],
      [{ question: '2288H V7 和 1288H V7 的内存插槽分别是多少？', thinking: true }],
    ])
    expect(wrapper.emitted('editQuestion')).toEqual([['2288H V7 和 1288H V7 的内存插槽分别是多少？']])
  })

  it('does not show next steps for a grounded answer', () => {
    const wrapper = mount(AnswerMessage, { props: { message: message({ answer: '支持 4 个双宽 GPU。[1]', citations }) } })
    expect(wrapper.find('.next-steps').exists()).toBe(false)
  })
})
