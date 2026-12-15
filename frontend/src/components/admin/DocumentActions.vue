<script setup lang="ts">
import { useI18n } from '../../i18n'
import type { DocumentSummary } from '../../types/api'

defineProps<{ document: DocumentSummary }>()
const emit = defineEmits<{ replace: [documentId: string]; delete: [documentId: string] }>()
const { t } = useI18n()
</script>

<template>
  <div class="actions">
    <button type="button" class="btn-replace" @click="emit('replace', document.id)">{{ t('docAction.replace') }}</button>
    <button type="button" class="btn-delete" @click="emit('delete', document.id)">{{ t('docAction.delete') }}</button>
  </div>
</template>

<style scoped>
/* 行内操作：中性细边框按钮 + 红色描边危险按钮 */
.actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

button {
  display: inline-flex;
  align-items: center;
  min-height: 28px;
  padding: 0 10px;
  border-radius: var(--radius-control);
  font-size: 12px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.btn-replace {
  border: 1px solid var(--color-line-strong);
  color: var(--color-ink-secondary);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
}

.btn-replace:hover {
  background: var(--color-surface-muted);
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.btn-delete {
  border: 1px solid var(--color-danger-border);
  color: var(--color-danger);
  background: transparent;
}

.btn-delete:hover {
  background: var(--color-danger-soft);
  border-color: var(--color-danger);
}
</style>
