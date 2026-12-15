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
  gap: 7px;
  max-width: 100%;
  min-height: 28px;
  padding: 0 9px 0 5px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  text-align: left;
  font-size: 12px;
  font-weight: 400;
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.citation-tag span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.citation-tag b {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0 5px;
  border: 1px solid var(--color-line);
  border-radius: 4px;
  background: var(--color-surface);
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 500;
  transition: color 0.12s ease, border-color 0.12s ease;
}

.citation-tag:hover {
  border-color: var(--color-line-hover);
  background: var(--color-surface-muted);
  color: var(--color-ink);
}

.citation-tag:hover b {
  border-color: var(--color-brand-border);
  color: var(--color-brand);
}
</style>
