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
.dialog-backdrop {
  position: fixed;
  inset: 0;
  z-index: 30;
  display: grid;
  place-items: center;
  padding: 20px;
  background: var(--color-backdrop);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
}

.dialog {
  width: min(440px, 100%);
  padding: 26px;
  border: 1px solid var(--color-line-strong);
  border-radius: 20px;
  background: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.dialog:focus {
  outline: none;
}

.dialog-kicker {
  margin: 0 0 8px;
  color: var(--color-amber);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

h2 {
  margin: 0 0 10px;
  font-size: 18px;
  font-weight: 700;
  color: var(--color-ink);
}

.dialog-description {
  margin: 0;
  color: var(--color-ink-secondary);
  font-size: 13.5px;
  line-height: 1.65;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 24px;
}

.button {
  min-height: 38px;
  padding: 0 18px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  font-size: 13px;
  font-weight: 600;
  transition: background-color 0.15s ease, border-color 0.15s ease, filter 0.15s ease;
}

.button--quiet {
  color: var(--color-ink-secondary);
  background: var(--color-surface);
}

.button--quiet:hover {
  background: var(--color-surface-subtle);
  border-color: var(--color-brand-border);
  color: var(--color-ink);
}

.button--primary {
  color: #ffffff;
  border: 0;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
}

.button--primary:hover {
  filter: brightness(1.06);
}
</style>
