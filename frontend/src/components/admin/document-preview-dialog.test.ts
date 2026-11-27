import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from '../../app/stores/session'
import DocumentPreviewDialog from './DocumentPreviewDialog.vue'

function pngResponse(pageCount = 3) {
  return new Response(new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }), {
    status: 200,
    headers: {
      'Content-Type': 'image/png',
      'X-PDF-Page-Count': String(pageCount),
    },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  useSessionStore().enterAdminMode('admin-secret')
  vi.restoreAllMocks()
  HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) {
    this.setAttribute('open', '')
  })
  HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) {
    this.removeAttribute('open')
  })
  Object.assign(URL, {
    createObjectURL: vi.fn(() => 'blob:mock-preview-page'),
    revokeObjectURL: vi.fn(),
  })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('DocumentPreviewDialog', () => {
  it('loads page 1 when opened and supports next-page navigation', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.includes('page=1')) return pngResponse(4)
      if (url.includes('page=2')) return pngResponse(4)
      return new Response(null, { status: 404 })
    })

    const wrapper = mount(DocumentPreviewDialog, {
      props: {
        kbId: 'kb-1',
        document: { id: 'doc-1', original_file_name: 't1739cn.pdf' },
      },
    })
    await flushPromises()
    expect(wrapper.find('img').attributes('src')).toBe('blob:mock-preview-page')
    expect(wrapper.text()).toContain('共 4 页')

    const nextButton = wrapper.findAll('button').find((b) => b.text().includes('下一页'))
    await nextButton?.trigger('click')
    await flushPromises()

    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('page=2'))).toBe(true)
    const headers = new Headers((fetchMock.mock.calls[0][1] as RequestInit).headers)
    expect(headers.get('Authorization')).toBe('Bearer admin-secret')
  })

  it('shows authorization guidance on 401 and supports retry', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify({ code: 'UNAUTHORIZED', message: 'denied' }), { status: 401 }))
      .mockResolvedValueOnce(pngResponse(2))

    const wrapper = mount(DocumentPreviewDialog, {
      props: {
        kbId: 'kb-1',
        document: { id: 'doc-1', original_file_name: 't1739cn.pdf' },
      },
    })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('请重新验证管理员凭据')

    const retryButton = wrapper.findAll('button').find((b) => b.text() === '重试')
    await retryButton?.trigger('click')
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(wrapper.find('img').exists()).toBe(true)
  })
})
