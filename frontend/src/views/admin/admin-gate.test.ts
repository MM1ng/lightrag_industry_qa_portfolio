import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useSessionStore } from '../../app/stores/session'
import AdminGateView from './AdminGateView.vue'

function makeRouter(redirect?: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/login', component: AdminGateView },
      { path: '/admin/knowledge-bases', component: { template: '<div>kb-home</div>' } },
      { path: '/admin/jobs', component: { template: '<div>jobs</div>' } },
    ],
  })
  return {
    router,
    ready: router.push(redirect ? `/admin/login?redirect=${encodeURIComponent(redirect)}` : '/admin/login').then(() => router.isReady()),
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.restoreAllMocks()
})

describe('AdminGateView', () => {
  it('requires a non-empty credential and focuses the input on blank submit', async () => {
    const { router, ready } = makeRouter()
    await ready
    const wrapper = mount(AdminGateView, {
      attachTo: document.body,
      global: { plugins: [router] },
    })
    try {
      await wrapper.get('form').trigger('submit')
      expect(wrapper.get('#admin-token-error').text()).toContain('请输入管理员 Bearer 凭据。')
      expect(document.activeElement).toBe(wrapper.get('#admin-token').element)
    } finally {
      wrapper.unmount()
    }
  })

  it('shows clear error copy on 401 and 403 responses', async () => {
    const { router, ready } = makeRouter()
    await ready
    const fetchMock = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify({ message: 'unauthorized' }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ message: 'forbidden' }), { status: 403 }))

    const wrapper = mount(AdminGateView, {
      attachTo: document.body,
      global: { plugins: [router] },
    })
    try {
      await wrapper.get('#admin-token').setValue('bad-token')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('#admin-token-error').text()).toContain('管理员凭据未通过验证')
      expect(wrapper.get('#admin-token').attributes('aria-invalid')).toBe('true')

      await wrapper.get('#admin-token').setValue('service-only-token')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('#admin-token-error').text()).toContain('此凭据没有管理员权限')
      expect(fetchMock).toHaveBeenCalledTimes(2)
    } finally {
      wrapper.unmount()
    }
  })

  it('enters admin mode and redirects to requested route after verification', async () => {
    const { router, ready } = makeRouter('/admin/jobs')
    await ready
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ status: 'ok' }), { status: 200 }))
    const session = useSessionStore()
    const wrapper = mount(AdminGateView, { global: { plugins: [router] } })
    try {
      await wrapper.get('#admin-token').setValue('real-admin-token')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(session.hasAdminAccess).toBe(true)
      expect(session.adminToken).toBe('real-admin-token')
      expect(router.currentRoute.value.path).toBe('/admin/jobs')
    } finally {
      wrapper.unmount()
    }
  })
})
