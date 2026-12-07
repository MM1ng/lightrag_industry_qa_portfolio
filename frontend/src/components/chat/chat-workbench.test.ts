import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ChatView from '../../views/ChatView.vue'
import HighFrequencyPrompts from './HighFrequencyPrompts.vue'
import { useSessionStore } from '../../app/stores/session'

const result = { request_id: 'request-1', status: 'success', answer: '结论\n\n请先停机。', citations: [], claims: [], evidence: [], latency_ms: 19 }
const kb = { id: 'kb-1', name: 'KB', status: 'ready', document_count: 1, active_document_count: 1 }


function sseResponse(frames: unknown[]): Response {
  const body = frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join('')
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}

function sseFinal(payload: unknown): Response {
  return sseResponse([
    { type: 'stage', stage: 'retrieving' },
    { type: 'stage', stage: 'generating' },
    { type: 'delta', text: '结论' },
    { type: 'final', payload },
  ])
}

beforeEach(() => { setActivePinia(createPinia()); vi.restoreAllMocks() })

function readyStore() {
  const store = useSessionStore()
  store.setReadiness({ apiReachability: 'available', knowledgeBaseListState: 'success', knowledgeBases: [kb] })
  store.selectKnowledgeBase('kb-1')
  return store
}

describe('chat workbench', () => {
  it('emits one question from the high-frequency prompt groups', async () => {
    const wrapper = mount(HighFrequencyPrompts)
    expect(wrapper.text()).toContain('启动与停机')
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('submit')).toHaveLength(1)
    expect(wrapper.emitted('submit')?.[0]).toEqual(['离心泵启动前需要检查哪些项目？'])
  })

  it('locks the composer while loading and renders the returned answer', async () => {
    let push!: (chunk: string) => void
    let close!: () => void
    const body = new ReadableStream({
      start(controller) {
        push = (chunk) => controller.enqueue(new TextEncoder().encode(chunk))
        close = () => controller.close()
      },
    })
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }))
    readyStore()
    const wrapper = mount(ChatView)
    await wrapper.get('textarea').setValue('泵为什么振动？')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.get('textarea').attributes('disabled')).toBeDefined()

    const card = wrapper.get('.answer-card').element
    push(`data: ${JSON.stringify({ type: 'stage', stage: 'generating' })}\n\n`)
    push(`data: ${JSON.stringify({ type: 'delta', text: '{"answer_points":[{"text":"结论：' })}\n\n`)
    await vi.waitFor(() => expect(wrapper.get('.answer-body').text()).toBe('结论：'))
    expect(wrapper.text()).toContain('正在生成 · 引用待核验')
    push(`data: ${JSON.stringify({ type: 'final', payload: result })}\n\n`)

    await vi.waitFor(() => expect(wrapper.text()).toContain('请先停机。'))
    expect(wrapper.text()).toContain('可执行回答')
    expect(wrapper.get('.answer-card').element).toBe(card)
    expect(wrapper.text()).not.toContain('正在生成 · 引用待核验')
    wrapper.unmount()
  })

  it('aborts generation and removes unverified text when the reader stops it', async () => {
    let controller!: ReadableStreamDefaultController<Uint8Array>
    const body = new ReadableStream<Uint8Array>({ start(value) { controller = value } })
    const request = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(body))
    const store = readyStore()
    const wrapper = mount(ChatView)
    await wrapper.get('textarea').setValue('泵为什么振动？')
    await wrapper.get('form').trigger('submit')
    controller.enqueue(new TextEncoder().encode('data: {"type":"delta","text":"过程片段"}\n\n'))
    await vi.waitFor(() => expect(wrapper.get('.answer-body').text()).toBe('过程片段'))
    await wrapper.get('.send--stop').trigger('click')
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true)
    expect(wrapper.text()).toContain('已停止生成')
    expect(wrapper.text()).not.toContain('过程片段')
    expect(wrapper.get('textarea').attributes('disabled')).toBeUndefined()
    expect(store.historyForQuery()).toEqual([{ role: 'user', content: '泵为什么振动？' }])
    controller.close()
    wrapper.unmount()
  })

  it('clears the composer after submitting a high-frequency prompt', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(sseFinal(result))
    readyStore()
    const wrapper = mount(ChatView)
    await wrapper.findComponent(HighFrequencyPrompts).get('button').trigger('click')
    await vi.waitFor(() => expect(wrapper.text()).toContain('请先停机。'))
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('preserves an unsent draft when a suggested question is submitted', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(sseFinal(result))
    readyStore()
    const wrapper = mount(ChatView)
    await wrapper.get('textarea').setValue('尚未发送的草稿')
    await wrapper.findComponent(HighFrequencyPrompts).get('button').trigger('click')
    await vi.waitFor(() => expect(wrapper.text()).toContain('请先停机。'))
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('尚未发送的草稿')
  })

  it('clears the typed question after submitting', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(sseFinal(result))
    readyStore()
    const wrapper = mount(ChatView)
    await wrapper.get('textarea').setValue('泵为什么振动？')
    await wrapper.get('form').trigger('submit')
    await vi.waitFor(() => expect(wrapper.text()).toContain('请先停机。'))
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('renders insufficient evidence and preserves the retry question', async () => {
    const insufficient = { ...result, status: 'insufficient_evidence', answer: '当前手册没有足够证据。' }
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(sseFinal(insufficient))
    const store = readyStore()
    const wrapper = mount(ChatView)
    await wrapper.get('textarea').setValue('特殊问题')
    await wrapper.get('form').trigger('submit')
    await vi.waitFor(() => expect(wrapper.text()).toContain('证据不足'))
    expect(wrapper.text()).toContain('重新查询')
    expect(store.messages.find((message) => message.role === 'assistant')?.question).toBe('特殊问题')
  })

  it('disables questions when the service is unavailable', () => {
    const store = useSessionStore()
    store.setReadiness({ apiReachability: 'unavailable', knowledgeBaseListState: 'error', knowledgeBaseError: '服务暂不可用，请确认 FastAPI 已启动后重试。' })
    const wrapper = mount(ChatView)
    expect(wrapper.text()).toContain('FastAPI 服务暂不可用')
    expect(wrapper.get('textarea').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).not.toContain('API 就绪')
  })

  it('shows an empty manual state for ordinary users', () => {
    const store = useSessionStore()
    store.setReadiness({ apiReachability: 'available', knowledgeBaseListState: 'empty', knowledgeBases: [] })
    const wrapper = mount(ChatView)
    expect(wrapper.text()).toContain('当前没有可用知识库，请联系管理员上传技术文档。')
    expect(wrapper.get('textarea').attributes('disabled')).toBeDefined()
  })

  it('switches high-frequency prompts when active knowledge base is xFusion', async () => {
    const store = useSessionStore()
    const xfusionKb = { id: 'kb-xf', name: '超聚变产品知识库', status: 'ready', document_count: 10, active_document_count: 10 }
    store.setReadiness({ apiReachability: 'available', knowledgeBaseListState: 'success', knowledgeBases: [xfusionKb] })
    store.selectKnowledgeBase('kb-xf')
    const wrapper = mount(HighFrequencyPrompts)
    expect(wrapper.text()).toContain('规格与选型')
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('submit')?.[0]?.[0]).toContain('FusionServer 2288H V7')
  })

  it('allows manually toggling enable_thinking before submitting a question', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(sseFinal(result)))
    readyStore()
    const wrapper = mount(ChatView)
    const toggle = wrapper.get('button[aria-label="切换深度思考模式"]')
    expect(toggle.attributes('aria-pressed')).toBe('false')

    await wrapper.get('textarea').setValue('问题一')
    await wrapper.get('form').trigger('submit')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    expect(JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body))).toMatchObject({
      query: '问题一',
      enable_thinking: false,
    })

    await toggle.trigger('click')
    expect(toggle.attributes('aria-pressed')).toBe('true')
    await wrapper.get('textarea').setValue('问题二')
    await wrapper.get('form').trigger('submit')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(JSON.parse(String((fetchMock.mock.calls[1]?.[1] as RequestInit).body))).toMatchObject({
      query: '问题二',
      enable_thinking: true,
    })
  })

  it('shows retrieval mode tips and sends selected retrieval_mode', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(sseFinal(result)))
    readyStore()
    const wrapper = mount(ChatView)
    const modeButton = wrapper.get('button[aria-label="选择检索模式"]')
    expect(modeButton.text()).toContain('mix')

    // 悬停展示当前模式 Tips 提示
    await wrapper.get('.mode-picker').trigger('mouseenter')
    const tooltip = wrapper.get('[role="tooltip"]')
    expect(tooltip.text()).toContain('混合检索')
    expect(tooltip.text()).toContain('点击切换检索模式')

    // 初始默认提交携带 retrieval_mode: 'mix'
    await wrapper.get('textarea').setValue('默认模式问题')
    await wrapper.get('form').trigger('submit')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    expect(JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body))).toMatchObject({
      query: '默认模式问题',
      retrieval_mode: 'mix',
    })

    // 点击展开 5 种模式区别列表并切换为纯向量 (naive)
    await modeButton.trigger('click')
    const options = wrapper.findAll('[role="option"]')
    expect(options).toHaveLength(5)
    expect(wrapper.get('[role="listbox"]').text()).toContain('跳过知识图谱')
    const naiveOption = options.find((opt) => opt.text().includes('naive'))
    expect(naiveOption).toBeDefined()
    await naiveOption!.trigger('click')

    expect(wrapper.find('[role="listbox"]').exists()).toBe(false)
    expect(modeButton.text()).toContain('naive')

    await wrapper.get('textarea').setValue('纯向量问题')
    await wrapper.get('form').trigger('submit')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(JSON.parse(String((fetchMock.mock.calls[1]?.[1] as RequestInit).body))).toMatchObject({
      query: '纯向量问题',
      retrieval_mode: 'naive',
    })
  })
})
