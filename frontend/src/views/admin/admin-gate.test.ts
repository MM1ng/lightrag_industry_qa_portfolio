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
  globalThis.sessionStorage?.clear()
})

describe('AdminGateView', () => {
  it('renders first-time password setup when not configured, validates fields, and saves session', async () => {
    const { router, ready } = makeRouter('/admin/jobs')
    await ready
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/admin/auth/status')) {
        return new Response(JSON.stringify({ password_configured: false, min_password_length: 6 }), { status: 200 })
      }
      if (url.endsWith('/v1/admin/auth/setup')) {
        return new Response(JSON.stringify({ token: 'adm_s1.setup-token', expires_in: 86400, password_configured: true }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 404 })
    })

    const session = useSessionStore()
    const wrapper = mount(AdminGateView, {
      attachTo: document.body,
      global: { plugins: [router] },
    })
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('首次设置管理员密码')

      // 空密码提交应提示并聚焦密码框
      await wrapper.get('form').trigger('submit')
      expect(wrapper.get('#admin-gate-error').text()).toContain('请设置管理员密码。')
      expect(document.activeElement).toBe(wrapper.get('#admin-password').element)

      // 少于 6 位应提示长度不足
      await wrapper.get('#admin-password').setValue('123')
      await wrapper.get('#admin-password-confirm').setValue('123')
      await wrapper.get('form').trigger('submit')
      expect(wrapper.get('#admin-gate-error').text()).toContain('至少需要 6 位')

      // 两次不一致应提示核对
      await wrapper.get('#admin-password').setValue('Admin@2026')
      await wrapper.get('#admin-password-confirm').setValue('Mismatch@2026')
      await wrapper.get('form').trigger('submit')
      expect(wrapper.get('#admin-gate-error').text()).toContain('两次输入的密码不一致')

      // 正确设置密码并提交
      await wrapper.get('#admin-password-confirm').setValue('Admin@2026')
      await wrapper.get('form').trigger('submit')
      await flushPromises()

      expect(fetchMock).toHaveBeenCalledWith(
        '/v1/admin/auth/setup',
        expect.objectContaining({ method: 'POST' }),
      )
      expect(session.hasAdminAccess).toBe(true)
      expect(session.adminToken).toBe('adm_s1.setup-token')
      expect(router.currentRoute.value.path).toBe('/admin/jobs')
    } finally {
      wrapper.unmount()
    }
  })

  it('renders password login when configured, handles 401, and logs in on valid password', async () => {
    const { router, ready } = makeRouter()
    await ready
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/admin/auth/status')) {
        return new Response(JSON.stringify({ password_configured: true, min_password_length: 6 }), { status: 200 })
      }
      if (url.endsWith('/v1/admin/auth/login')) {
        const body = JSON.parse(String(init?.body ?? '{}')) as { password?: string }
        if (body.password === 'Admin@2026') {
          return new Response(JSON.stringify({ token: 'adm_s1.login-token', expires_in: 86400 }), { status: 200 })
        }
        return new Response(JSON.stringify({ code: 'ADMIN_PASSWORD_INVALID', message: 'bad password' }), { status: 401 })
      }
      return new Response(JSON.stringify({}), { status: 404 })
    })

    const session = useSessionStore()
    const wrapper = mount(AdminGateView, {
      attachTo: document.body,
      global: { plugins: [router] },
    })
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('管理员密码登录')

      await wrapper.get('#admin-password').setValue('wrong-pass')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('#admin-gate-error').text()).toContain('管理员密码错误')

      await wrapper.get('#admin-password').setValue('Admin@2026')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(session.hasAdminAccess).toBe(true)
      expect(session.adminToken).toBe('adm_s1.login-token')
      expect(router.currentRoute.value.path).toBe('/admin/knowledge-bases')
    } finally {
      wrapper.unmount()
    }
  })

  it('allows switching to API key fallback and reports 401/403', async () => {
    const { router, ready } = makeRouter()
    await ready
    vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify({ password_configured: true, min_password_length: 6 }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ message: 'unauthorized' }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ message: 'forbidden' }), { status: 403 }))

    const wrapper = mount(AdminGateView, {
      attachTo: document.body,
      global: { plugins: [router] },
    })
    try {
      await flushPromises()
      await wrapper.get('.mode-switch').trigger('click')
      await flushPromises()

      await wrapper.get('#admin-token').setValue('bad-token')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('#admin-token-error').text()).toContain('管理员凭据未通过验证')
      expect(wrapper.get('#admin-token').attributes('aria-invalid')).toBe('true')

      await wrapper.get('#admin-token').setValue('service-only-token')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('#admin-token-error').text()).toContain('此凭据没有管理员权限')
    } finally {
      wrapper.unmount()
    }
  })
})
