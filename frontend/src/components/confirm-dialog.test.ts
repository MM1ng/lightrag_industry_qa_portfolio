import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ConfirmDialog from './ConfirmDialog.vue'

afterEach(() => {
  document.body.innerHTML = ''
})

describe('ConfirmDialog keyboard focus management', () => {
  it('moves focus into the dialog, traps Tab navigation, handles Escape, and restores focus on close', async () => {
    const opener = document.createElement('button')
    opener.type = 'button'
    opener.textContent = '触发确认'
    document.body.appendChild(opener)
    opener.focus()
    expect(document.activeElement).toBe(opener)

    const wrapper = mount(ConfirmDialog, {
      props: {
        open: false,
        title: '清空当前对话？',
        description: '仅清除本地记录。',
        confirmLabel: '清空会话',
      },
      attachTo: document.body,
    })

    await wrapper.setProps({ open: true })
    await nextTick()

    const cancelBtn = document.body.querySelector<HTMLButtonElement>('.dialog-actions button:first-child')!
    const confirmBtn = document.body.querySelector<HTMLButtonElement>('.dialog-actions button:last-child')!
    expect(cancelBtn).toBeTruthy()
    expect(confirmBtn).toBeTruthy()
    expect(document.activeElement).toBe(cancelBtn)

    // 从最后一个按钮按 Tab 应循环回到首个按钮
    confirmBtn.focus()
    const forwardTab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    window.dispatchEvent(forwardTab)
    expect(forwardTab.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(cancelBtn)

    // 从首个按钮按 Shift+Tab 应循环到最后一个按钮
    const backwardTab = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true })
    window.dispatchEvent(backwardTab)
    expect(backwardTab.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(confirmBtn)

    // 按 Escape 发出 cancel 事件，并在外部关闭弹窗后将焦点归还触发按钮
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    window.dispatchEvent(esc)
    expect(wrapper.emitted('cancel')).toHaveLength(1)

    await wrapper.setProps({ open: false })
    await nextTick()
    expect(document.activeElement).toBe(opener)
  })
})
