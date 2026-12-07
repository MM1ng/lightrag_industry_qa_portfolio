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
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: flex-end;
  flex-shrink: 0;
}

.actions button {
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 600;
}

.actions button:enabled:hover {
  background: var(--color-cobalt-soft);
  border-color: var(--color-cobalt-border);
  color: var(--color-cobalt);
}

.actions button.danger {
  border-color: var(--color-amber-border);
  color: var(--color-amber);
  background: var(--color-amber-soft);
}

.actions button.danger:enabled:hover {
  background: var(--color-amber-soft-hover);
  border-color: var(--color-amber);
}

.actions button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
