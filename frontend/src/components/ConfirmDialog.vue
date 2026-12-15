<script setup lang="ts">
import { nextTick, onBeforeUnmount, useTemplateRef, watch } from 'vue'
import { useI18n } from '../i18n'
import { getFocusableElements, trapTabKey } from '../utils/focus'

const { t } = useI18n()

const props = defineProps<{ open: boolean; title: string; description: string; confirmLabel?: string }>()
const emit = defineEmits<{ confirm: []; cancel: [] }>()

const dialogRef = useTemplateRef<HTMLElement>('dialogRef')
const cancelButton = useTemplateRef<HTMLButtonElement>('cancelButton')
let previousActiveElement: HTMLElement | null = null

function handleKeydown(event: KeyboardEvent) {
  if (!props.open) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    emit('cancel')
    return
  }
  if (event.key === 'Tab' && dialogRef.value) {
    trapTabKey(event, dialogRef.value)
  }
}

function restoreFocus() {
  if (previousActiveElement?.isConnected) {
    previousActiveElement.focus()
  }
  previousActiveElement = null
}

watch(
  () => props.open,
  async (open, prevOpen) => {
    if (open) {
      const active = document.activeElement
      if (active instanceof HTMLElement && !dialogRef.value?.contains(active)) {
        previousActiveElement = active
      }
      window.removeEventListener('keydown', handleKeydown)
      window.addEventListener('keydown', handleKeydown)
      await nextTick()
      if (!props.open) return
      const fallback = dialogRef.value ? getFocusableElements(dialogRef.value)[0] : undefined
      ;(cancelButton.value ?? fallback ?? dialogRef.value)?.focus()
      return
    }
    if (prevOpen) {
      window.removeEventListener('keydown', handleKeydown)
      await nextTick()
      restoreFocus()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (props.open) restoreFocus()
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="dialog-backdrop" role="presentation" @click.self="emit('cancel')">
      <section ref="dialogRef" tabindex="-1" class="dialog" role="dialog" aria-modal="true" :aria-label="title">
        <p class="dialog-kicker mono">{{ t('dialog.kicker') }}</p>
        <h2>{{ title }}</h2>
        <p class="dialog-description">{{ description }}</p>
        <div class="dialog-actions">
          <button ref="cancelButton" type="button" class="button button--quiet" @click="emit('cancel')">{{ t('dialog.cancel') }}</button>
          <button type="button" class="button button--primary" @click="emit('confirm')">{{ confirmLabel ?? t('dialog.confirm') }}</button>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
/* Linear 弹窗：遮罩轻模糊 + 提升表面 + 发丝线 */
.dialog-backdrop {
  position: fixed;
  inset: 0;
  z-index: 30;
  display: grid;
  place-items: center;
  padding: 20px;
  background: var(--color-backdrop);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
  animation: backdrop-in 0.14s ease-out;
}

.dialog {
  width: min(420px, 100%);
  padding: 20px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-card);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight), var(--shadow-overlay);
  animation: dialog-in 0.16s cubic-bezier(0.2, 0.8, 0.2, 1);
}

.dialog:focus {
  outline: none;
}

/* 眉标：琥珀小圆点 + 等宽灰字 */
.dialog-kicker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 10px;
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.dialog-kicker::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-amber);
}

h2 {
  margin: 0 0 6px;
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

.dialog-description {
  margin: 0;
  color: var(--color-muted);
  font-size: 13px;
  line-height: 1.6;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin: 20px -20px -20px;
  padding: 12px 20px;
  border-top: 1px solid var(--color-line);
  border-radius: 0 0 var(--radius-card) var(--radius-card);
  background: var(--color-surface-subtle);
}

.button {
  min-height: 30px;
  padding: 0 13px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  font-size: 12.5px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.button--quiet {
  color: var(--color-ink-secondary);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
}

.button--quiet:hover {
  background: var(--color-surface-muted);
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

/* 高对比反色主按钮 */
.button--primary {
  color: var(--color-cta-ink);
  border-color: transparent;
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
}

.button--primary:hover {
  background: var(--color-cta-hover);
}

@keyframes backdrop-in {
  from {
    opacity: 0;
  }
}

@keyframes dialog-in {
  from {
    opacity: 0;
    transform: translateY(4px) scale(0.985);
  }
}
</style>
