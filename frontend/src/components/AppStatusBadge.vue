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
  min-height: 30px;
  padding: 0 11px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.status-badge i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.status-badge--success {
  color: var(--color-success);
  background: var(--color-success-soft);
  border-color: var(--color-success-border);
}

.status-badge--success i {
  box-shadow: 0 0 0 3px rgba(5, 150, 105, 0.18);
  animation: badge-pulse 2.4s ease-in-out infinite;
}

.status-badge--warning {
  color: var(--color-amber);
  background: var(--color-amber-soft);
  border-color: var(--color-amber-border);
}

.status-badge--danger {
  color: var(--color-danger);
  background: var(--color-danger-soft);
  border-color: var(--color-danger-border);
}

@keyframes badge-pulse {
  50% {
    box-shadow: 0 0 0 5px rgba(5, 150, 105, 0.08);
  }
}

@media (prefers-reduced-motion: reduce) {
  .status-badge--success i {
    animation: none;
  }
}
</style>
