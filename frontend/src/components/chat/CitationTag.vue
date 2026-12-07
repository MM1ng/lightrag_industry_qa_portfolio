<script setup lang="ts">
import { useI18n } from '../../i18n'
import type { Citation } from '../../types/api'

defineProps<{ citation: Citation; index: number }>()
const emit = defineEmits<{ select: [citationId: string] }>()
const { t } = useI18n()
</script>

<template>
  <button
    type="button"
    class="citation-tag"
    :aria-label="t('citation.aria', { doc: citation.document_name, page: citation.page })"
    @click="emit('select', citation.citation_id)"
  >
    <b class="mono">[{{ index + 1 }}]</b>
    <span>{{ citation.document_name }} · p.{{ citation.page }}</span>
  </button>
</template>

<style scoped>
.citation-tag {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 34px;
  padding: 0 11px 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: 10px;
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  text-align: left;
  font-size: 12px;
  font-weight: 500;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, transform 0.15s ease;
}

.citation-tag b {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 11px;
  font-weight: 700;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.citation-tag:hover {
  border-color: var(--color-brand-border);
  background: var(--color-surface);
  color: var(--color-ink);
  transform: translateY(-1px);
}

.citation-tag:hover b {
  background: var(--color-brand);
  color: #ffffff;
}
</style>
