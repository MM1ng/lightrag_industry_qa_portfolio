import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import { RouterView } from 'vue-router'
import router from '../../app/router'
import { useSessionStore } from '../../app/stores/session'

describe('knowledge-base contents', () => {
  it('requires an administrator for deep links', async () => {
    setActivePinia(createPinia())
    const target = '/admin/knowledge-bases/kb-b/contents'
    await router.push(target)
    expect(router.currentRoute.value.path).toBe('/admin/login')
    expect(router.currentRoute.value.query.redirect).toBe(target)
  })

  it('shows only the opened library and leaves the current handbook selected', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.enterAdminMode('test-admin')
    session.selectKnowledgeBase('kb-a')
    const libraries = [
      { id: 'kb-a', name: '当前手册', status: 'ready', document_count: 1 },
      { id: 'kb-b', name: '另一份手册', status: 'ready', document_count: 1 },
    ]
    const document = {
      id: 'doc-b', knowledge_base_id: 'kb-b', original_file_name: 'other-manual.pdf',
      version: 1, status: 'indexed', index_status: 'done', page_count: 12, child_chunk_count: 30,
    }
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = String(input)
      if (path === '/v1/knowledge-bases') return Response.json({ items: libraries })
      if (path === '/v1/knowledge-bases/kb-a') return Response.json(libraries[0])
      if (path === '/v1/knowledge-bases/kb-b') return Response.json(libraries[1])
      if (path.startsWith('/v1/knowledge-bases/kb-b/documents?')) {
        return Response.json({ items: [document], total: 1, offset: 0 })
      }
      return new Response(null, { status: 404 })
    })
    await router.push('/admin/knowledge-bases')
    const wrapper = mount(RouterView, { global: { plugins: [pinia, router] } })
    try {
      await flushPromises()
      await wrapper.get('a[aria-label="查看内容：另一份手册"]').trigger('click')
      await vi.waitFor(() => expect(wrapper.text()).toContain('other-manual.pdf'))
      expect(wrapper.get('h1').text()).toBe('另一份手册')
      expect(session.activeKnowledgeBaseId).toBe('kb-a')
      const listCalls = fetchMock.mock.calls.filter(([url]) => String(url).includes('/documents?'))
      expect(listCalls.map(([url]) => url)).toEqual(['/v1/knowledge-bases/kb-b/documents?offset=0&limit=25'])
      expect(new Headers(listCalls[0][1]?.headers).get('Authorization')).toBe('Bearer test-admin')
    } finally {
      wrapper.unmount()
      fetchMock.mockRestore()
    }
  })
})