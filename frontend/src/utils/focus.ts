const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

/** 返回容器内当前可用于键盘 Tab 导航的可见元素列表。 */
export function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((element) => {
    if (element.closest('[hidden], [inert]')) return false
    const style = globalThis.getComputedStyle?.(element)
    return !style || (style.display !== 'none' && style.visibility !== 'hidden')
  })
}

/** 将模态容器内的 Tab / Shift+Tab 键盘焦点限制在可交互子元素闭环中。 */
export function trapTabKey(event: KeyboardEvent, container: HTMLElement): void {
  if (event.key !== 'Tab') return
  const focusable = getFocusableElements(container)
  if (!focusable.length) {
    event.preventDefault()
    container.focus()
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  const inside = active instanceof Node && container.contains(active)

  if (event.shiftKey) {
    if (!inside || active === first || active === container) {
      event.preventDefault()
      last.focus()
    }
    return
  }

  if (!inside || active === last) {
    event.preventDefault()
    first.focus()
  }
}
