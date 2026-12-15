<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from '../../i18n'
import type { GenerationSummary } from '../../types/api'

const props = defineProps<{ generation: GenerationSummary; busy?: boolean }>()
const emit = defineEmits<{ action: [kind: 'validate' | 'promote' | 'rollback' | 'diff', generationId: string] }>()
const { t } = useI18n()
const canValidate = computed(() => ['building', 'ready', 'validating'].includes(props.generation.status.toLowerCase()))
</script>

<template>
  <div class="actions">
    <button
      type="button"
      :disabled="busy || !canValidate"
      :title="canValidate ? t('genAction.validateTitle') : t('genAction.validateDisabled', { status: generation.status })"
      @click="emit('action', 'validate', generation.id)"
    >
      {{ t('genAction.validate') }}
    </button>
    <button type="button" :disabled="busy" @click="emit('action', 'diff', generation.id)">{{ t('genAction.diff') }}</button>
    <button type="button" class="danger" :disabled="busy" @click="emit('action', 'promote', generation.id)">{{ t('genAction.promote') }}</button>
    <button type="button" class="danger" :disabled="busy" @click="emit('action', 'rollback', generation.id)">{{ t('genAction.rollback') }}</button>
  </div>
</template>

<style scoped>
/* 工具栏式操作组：中性细边框，Promote/Rollback 用红色描边 */
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: flex-end;
  flex-shrink: 0;
}

.actions button {
  display: inline-flex;
  align-items: center;
  min-height: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  font-size: 12px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.actions button:enabled:hover {
  background: var(--color-surface-muted);
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.actions button.danger {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: transparent;
  box-shadow: none;
}

.actions button.danger:enabled:hover {
  background: var(--color-danger-soft);
  border-color: var(--color-danger);
  color: var(--color-danger);
}

.actions button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
</style>
