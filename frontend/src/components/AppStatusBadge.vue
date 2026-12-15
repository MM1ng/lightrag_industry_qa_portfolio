<script setup lang="ts">
defineProps<{ label: string; tone?: 'success' | 'warning' | 'danger' | 'neutral' }>()
</script>

<template>
  <span class="status-badge" :class="`status-badge--${tone ?? 'neutral'}`">
    <i aria-hidden="true" />
    {{ label }}
  </span>
</template>

<style scoped>
.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 26px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: 6px;
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.status-badge i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-muted);
}

.status-badge--success i {
  background: var(--color-success);
  box-shadow: 0 0 0 3px var(--color-success-soft);
  animation: badge-pulse 2.6s ease-in-out infinite;
}

.status-badge--warning i {
  background: var(--color-amber);
  box-shadow: 0 0 0 3px var(--color-amber-soft);
}

.status-badge--danger {
  color: var(--color-danger);
  border-color: var(--color-danger-border);
}

.status-badge--danger i {
  background: var(--color-danger);
  box-shadow: 0 0 0 3px var(--color-danger-soft);
}

@keyframes badge-pulse {
  50% {
    box-shadow: 0 0 0 5px transparent;
  }
}

@media (prefers-reduced-motion: reduce) {
  .status-badge--success i {
    animation: none;
  }
}
</style>
