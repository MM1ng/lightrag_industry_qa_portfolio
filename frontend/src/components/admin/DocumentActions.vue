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
.actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

button {
  min-height: 32px;
  padding: 0 10px;
  border-radius: var(--radius-control);
  font-size: 12px;
  font-weight: 600;
}

.btn-replace {
  border: 1px solid var(--color-line-strong);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
}

.btn-replace:hover {
  background: var(--color-brand-soft);
  border-color: var(--color-brand-border);
  color: var(--color-brand);
}

.btn-delete {
  border: 1px solid var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.btn-delete:hover {
  background: var(--color-danger-soft-hover);
  border-color: var(--color-danger);
}
</style>
