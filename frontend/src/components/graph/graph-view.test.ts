import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import GraphView from '../../views/GraphView.vue'
import { useSessionStore } from '../../app/stores/session'

const kb = { id: 'kb-1', name: '超聚变 G8600', status: 'ready', document_count: 1, active_document_count: 1 }

const exploreFixture = {
  nodes: [
    {
      id: 'G8600',
      label: 'FusionServer G8600 V7',
      type: '设备(推断)',
      x: 0,
      y: 0,
      degree: 2,
      description: '旗舰 AI 服务器平台',
      color: '#1F77B4',
    },
    {
      id: 'GPU',
      label: 'GPU 加速模组',
      type: '部件(推断)',
      x: 40,
      y: 20,
      degree: 1,
      description: '支持 8 卡液冷加速卡',
      color: '#FF7F0E',
    },
  ],
  edges: [
    {
      id: 'e-1',
      source: 'G8600',
      target: 'GPU',
      label: 'supports',
      description: 'G8600 支持最高 8 张 GPU 模组',
      weight: 2.0,
    },
  ],
  stats: {
    node_count: 2,
    edge_count: 1,
    total_node_count: 120,
    total_edge_count: 340,
    mode: 'overview',
    query: null,
    center_node_id: null,
  },
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.restoreAllMocks()
  vi.stubGlobal('ResizeObserver', class {
    observe() {}
    unobserve() {}
    disconnect() {}
  })
})

function readyStore() {
  const store = useSessionStore()
  store.setReadiness({ apiReachability: 'available', knowledgeBaseListState: 'success', knowledgeBases: [kb] })
  store.selectKnowledgeBase('kb-1')
  return store
}

describe('GraphView', () => {
  it('loads enriched explore graph, shows type legend and counts, and opens inspector on select', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(exploreFixture), { status: 200 }),
    )
    readyStore()
    const wrapper = mount(GraphView)

    await vi.waitFor(() => expect(wrapper.text()).toContain('FusionServer G8600 V7'))
    expect(wrapper.text()).toContain('展示 2/120 实体')
    expect(wrapper.text()).toContain('1/340 关系')
    expect(wrapper.text()).toContain('设备(推断)')
    expect(wrapper.text()).toContain('部件(推断)')
    expect(wrapper.text()).toContain('常用实体')
    expect(wrapper.text()).toContain('FusionServer')
    expect(wrapper.text()).toContain('只读视图')

    await wrapper.get('button[aria-pressed]').trigger('click')
    const nodeButton = wrapper.findAll('.fallback-node-list button').find((btn) => btn.text().includes('FusionServer G8600 V7'))
    expect(nodeButton).toBeTruthy()
    await nodeButton!.trigger('click')

    await vi.waitFor(() => expect(wrapper.text()).toContain('旗舰 AI 服务器平台'))
    expect(wrapper.text()).toContain('以它为中心查 1 跳')
    expect(wrapper.text()).toContain('关联实体（1）')
  })

  it('filters by entity type legend and supports switching to data tables and locating back', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () => new Response(JSON.stringify(exploreFixture), { status: 200 }),
    )
    readyStore()
    const wrapper = mount(GraphView)
    await vi.waitFor(() => expect(wrapper.text()).toContain('展示 2/120 实体'))

    const compLegend = wrapper.findAll('.legend-pill').find((btn) => btn.text().includes('部件(推断)'))
    expect(compLegend).toBeTruthy()
    await compLegend!.trigger('click')
    expect(wrapper.text()).toContain('展示 1/120 实体')

    const tableModeBtn = wrapper.findAll('.mode-btn').find((btn) => btn.text().includes('数据表'))
    await tableModeBtn!.trigger('click')
    await vi.waitFor(() => expect(wrapper.text()).toContain('实体表 (1)'))
    expect(wrapper.text()).toContain('支持 8 卡液冷加速卡')

    await wrapper.get('.locate-btn').trigger('click')
    await vi.waitFor(() => expect(wrapper.text()).toContain('实体详情'))
    expect(wrapper.text()).toContain('GPU 加速模组')
  })

  it('switches to classic PyVis mode embedding the native iframe scoped to active KB', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.includes('/graph/native')) {
        return new Response('<html><body>native pyvis</body></html>', { status: 200 })
      }
      return new Response(JSON.stringify(exploreFixture), { status: 200 })
    })
    readyStore()
    const wrapper = mount(GraphView)
    await vi.waitFor(() => expect(wrapper.text()).toContain('FusionServer G8600 V7'))

    const nativeBtn = wrapper.findAll('.mode-btn').find((btn) => btn.text().includes('经典 PyVis'))
    await nativeBtn!.trigger('click')

    await vi.waitFor(() => expect(wrapper.find('iframe').exists()).toBe(true))
    expect(wrapper.find('iframe').attributes('src')).toContain('/v1/knowledge-bases/kb-1/graph/native')
  })

  it('asks for a knowledge base instead of loading an unscoped graph', () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}', { status: 200 }))
    const wrapper = mount(GraphView)
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.text()).toContain('请先选择一个可用知识库')
  })

  it('shows a retryable graph failure when explore endpoint returns 503', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('service down', { status: 503 }))
    readyStore()
    const wrapper = mount(GraphView)
    await vi.waitFor(() => expect(wrapper.text()).toContain('图谱暂不可用'))
    expect(wrapper.text()).toContain('图谱服务暂不可用')
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.text()).toContain('重试')
  })

  it('shows empty graph state with retry when explore returns zero nodes', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          nodes: [],
          edges: [],
          stats: { node_count: 0, edge_count: 0, total_node_count: 0, total_edge_count: 0, mode: 'overview', query: null, center_node_id: null },
        }),
        { status: 200 },
      ),
    )
    readyStore()
    const wrapper = mount(GraphView)
    await vi.waitFor(() => expect(wrapper.text()).toContain('没有匹配的图谱'))
    expect(wrapper.text()).toContain('当前没有可展示的图谱数据')
    expect(wrapper.find('iframe').exists()).toBe(false)
  })

  it('supports limit=0 full graph mode, paginates large tables, and clamps PyVis limit to 150', async () => {
    const manyNodes = Array.from({ length: 65 }, (_, idx) => ({
      id: `N${idx}`,
      label: `Entity ${idx}`,
      type: '设备(推断)',
      x: idx,
      y: idx,
      degree: 65 - idx,
      description: `Node description ${idx}`,
      color: '#1F77B4',
    }))
    const fullFixture = {
      nodes: manyNodes,
      edges: [
        { id: 'e-0', source: 'N0', target: 'N1', label: 'connects', description: 'Main link', weight: 1 },
      ],
      stats: {
        node_count: 65,
        edge_count: 1,
        total_node_count: 65,
        total_edge_count: 1,
        mode: 'overview',
        query: null,
        center_node_id: null,
      },
    }

    const fetchedUrls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      fetchedUrls.push(url)
      if (url.includes('/graph/native')) {
        return new Response('<html><body>native pyvis</body></html>', { status: 200 })
      }
      return new Response(JSON.stringify(fullFixture), { status: 200 })
    })

    readyStore()
    const wrapper = mount(GraphView)
    await vi.waitFor(() => expect(wrapper.text()).toContain('Entity 0'))

    const limitSelect = wrapper.findAll('select').find((sel) =>
      sel.findAll('option').some((opt) => opt.element.value === '0'),
    )
    expect(limitSelect).toBeTruthy()
    await limitSelect!.setValue('0')

    await vi.waitFor(() => expect(fetchedUrls.some((u) => u.includes('limit=0'))).toBe(true))
    await vi.waitFor(() => expect(wrapper.text()).toContain('全量图谱 · 展示 65/65 实体 · 1/1 关系'))

    const tableModeBtn = wrapper.findAll('.mode-btn').find((btn) => btn.text().includes('数据表'))
    await tableModeBtn!.trigger('click')
    await vi.waitFor(() => expect(wrapper.text()).toContain('第 1 / 2 页 · 共 65 条'))
    expect(wrapper.findAll('tbody tr')).toHaveLength(50)

    const nextBtn = wrapper.findAll('.page-btn').find((btn) => btn.text().includes('下一页'))
    await nextBtn!.trigger('click')
    expect(wrapper.text()).toContain('第 2 / 2 页 · 共 65 条')
    expect(wrapper.findAll('tbody tr')).toHaveLength(15)

    const nativeBtn = wrapper.findAll('.mode-btn').find((btn) => btn.text().includes('经典 PyVis'))
    await nativeBtn!.trigger('click')
    await vi.waitFor(() => expect(wrapper.find('iframe').exists()).toBe(true))
    expect(wrapper.find('iframe').attributes('src')).toContain('limit=150')
  })
})
