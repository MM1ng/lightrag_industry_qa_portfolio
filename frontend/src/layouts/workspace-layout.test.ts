import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { nextTick } from 'vue'
import WorkspaceLayout from './WorkspaceLayout.vue'
import { getFocusableElements } from '../utils/focus'

function createTestRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/chat', component: { template: '<div>chat</div>' } },
      { path: '/graph', component: { template: '<div>graph</div>' } },
      { path: '/admin/login', component: { template: '<div>login</div>' } },
    ],
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.restoreAllMocks()
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const url = String(input)
    if (url.endsWith('/health')) {
      return new Response(JSON.stringify({ status: 'ok', service: 'industrial-rag-qa' }), { status: 200 })
    }
    if (url.endsWith('/v1/knowledge-bases')) {
      return new Response(
        JSON.stringify({
          items: [{ id: 'kb-1', name: 'Demo Bootstrap KB 2', status: 'ready', document_count: 1, active_document_count: 1 }],
        }),
        { status: 200 },
      )
    }
    return new Response(JSON.stringify({}), { status: 200 })
  })
})

afterEach(() => {
  document.body.innerHTML = ''
})

// 每个用例结束后卸载布局，避免残留的全局 Ctrl+K 监听器串到后续用例
enableAutoUnmount(afterEach)

describe('WorkspaceLayout mobile drawer focus and picker label', () => {
  it('traps keyboard focus inside mobile nav drawer, sets inert on main, and restores focus to toggle button', async () => {
    const router = createTestRouter()
    await router.push('/chat')
    await router.isReady()

    const wrapper = mount(WorkspaceLayout, {
      global: { plugins: [router] },
      slots: { default: '<button type="button" id="bg-btn">背景按钮</button>' },
      attachTo: document.body,
    })

    await vi.waitFor(() => expect(wrapper.text()).toContain('API 就绪'))

    const menuButton = wrapper.get('button.mobile-menu').element as HTMLButtonElement
    const drawer = wrapper.get('#workspace-navigation').element as HTMLElement
    const main = wrapper.get('main.main-column').element as HTMLElement

    menuButton.focus()
    await wrapper.get('button.mobile-menu').trigger('click')
    await nextTick()

    expect(drawer.getAttribute('role')).toBe('dialog')
    expect(drawer.getAttribute('aria-modal')).toBe('true')
    expect(main.hasAttribute('inert')).toBe(true)
    expect(main.getAttribute('aria-hidden')).toBe('true')

    const drawerFocusables = getFocusableElements(drawer)
    expect(drawerFocusables.length).toBeGreaterThanOrEqual(4)
    expect(document.activeElement).toBe(drawerFocusables[0])

    // 在抽屉末尾按 Tab 必须回到抽屉首元素，不能逃逸到遮罩后的背景或手册选择器
    drawerFocusables[drawerFocusables.length - 1].focus()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(drawerFocusables[0])

    // 在抽屉首元素按 Shift+Tab 必须回到抽屉末元素
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(drawerFocusables[drawerFocusables.length - 1])

    // 按 Escape 关闭后移除 inert 并把焦点归还给菜单按钮
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    await vi.waitFor(() => {
      expect(drawer.classList.contains('rail--open')).toBe(false)
      expect(drawer.hasAttribute('role')).toBe(false)
      expect(main.hasAttribute('inert')).toBe(false)
      expect(document.activeElement).toBe(menuButton)
    })
  })

  it('keeps the knowledge base picker accessible name fixed to 当前知识库', async () => {
    const router = createTestRouter()
    await router.push('/chat')
    await router.isReady()

    const wrapper = mount(WorkspaceLayout, {
      global: { plugins: [router] },
      attachTo: document.body,
    })

    await vi.waitFor(() => expect(wrapper.text()).toContain('Demo Bootstrap KB 2'))

    const select = wrapper.get('#kb-picker-select').element as HTMLSelectElement
    const label = wrapper.get('#kb-picker-label').element as HTMLLabelElement
    const visualValue = wrapper.get('.picker-value').element as HTMLElement

    expect(select.getAttribute('aria-labelledby')).toBe('kb-picker-label')
    expect(select.closest('label')).toBeNull()
    expect(label.textContent?.trim()).toBe('当前知识库')
    expect(visualValue.getAttribute('aria-hidden')).toBe('true')
    expect(select.selectedOptions[0]?.textContent?.trim()).toBe('Demo Bootstrap KB 2')
  })

  it('renders top-right language switcher defaulting to 中文 and switches project labels to English', async () => {
    const router = createTestRouter()
    await router.push('/chat')
    await router.isReady()

    const wrapper = mount(WorkspaceLayout, {
      global: { plugins: [router] },
      attachTo: document.body,
    })

    await vi.waitFor(() => expect(wrapper.text()).toContain('API 就绪'))

    const langSelect = wrapper.get('#locale-picker-select').element as HTMLSelectElement
    const options = Array.from(langSelect.options).map((opt) => ({
      value: opt.value,
      text: opt.textContent?.trim(),
    }))

    expect(langSelect.value).toBe('zh')
    expect(options).toEqual([
      { value: 'zh', text: '中文' },
      { value: 'en', text: 'English' },
    ])
    expect(wrapper.text()).toContain('智能问答')
    expect(wrapper.text()).toContain('知识图谱')
    expect(wrapper.text()).toContain('当前知识库')

    await wrapper.get('#locale-picker-select').setValue('en')
    await nextTick()

    expect(langSelect.value).toBe('en')
    expect(document.documentElement.lang).toBe('en')
    expect(wrapper.text()).toContain('Document QA')
    expect(wrapper.text()).toContain('Knowledge Graph')
    expect(wrapper.text()).toContain('Knowledge Base')
    expect(wrapper.text()).toContain('API Ready')
    // 默认深色主题，因此侧栏按钮提示切换到浅色
    expect(wrapper.text()).toContain('Light Mode')
  })

  it('defaults to the dark theme and toggles the Ctrl+K command palette', async () => {
    globalThis.localStorage?.removeItem('ira-theme-v2')
    const router = createTestRouter()
    await router.push('/chat')
    await router.isReady()

    const wrapper = mount(WorkspaceLayout, {
      global: { plugins: [router] },
      attachTo: document.body,
    })

    await vi.waitFor(() => expect(wrapper.text()).toContain('API'))
    expect(document.documentElement.dataset.theme).toBe('dark')

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true, cancelable: true }))
    await nextTick()
    await nextTick()
    const palette = document.querySelector('.cmdk') as HTMLElement | null
    expect(palette).not.toBeNull()

    const input = document.querySelector('.cmdk-input') as HTMLInputElement
    input.value = 'graph'
    input.dispatchEvent(new Event('input'))
    await nextTick()
    const items = Array.from(document.querySelectorAll('.cmdk-item'))
    expect(items.length).toBeGreaterThan(0)
    expect(items.every((item) => /graph|图谱/i.test(item.textContent ?? ''))).toBe(true)

    palette!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    await nextTick()
    expect(document.querySelector('.cmdk')).toBeNull()
    wrapper.unmount()
  })
})
