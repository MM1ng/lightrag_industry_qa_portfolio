<script setup lang="ts">
const emit = defineEmits<{ submit: [question: string] }>()
const groups = [
  { title: '启动与停机', code: 'START / STOP', questions: ['离心泵启动前需要检查哪些项目？', '离心泵正常停机的操作步骤是什么？'] },
  { title: '故障排查', code: 'FAULT FINDING', questions: ['离心泵运行中振动突然增大怎么排查？', '离心泵不上液或流量不足有哪些原因？'] },
  { title: '维修安全', code: 'MAINTENANCE SAFETY', questions: ['离心泵检修前如何执行断电和泄压？', '拆卸泵体前有哪些安全注意事项？'] },
]
</script>

<template>
  <div class="prompt-groups">
    <section v-for="group in groups" :key="group.title" class="prompt-group">
      <div class="group-heading">
        <span class="group-badge" aria-hidden="true" />
        <div>
          <span class="group-code mono">{{ group.code }}</span>
          <h3>{{ group.title }}</h3>
        </div>
      </div>
      <div class="group-list">
        <button
          v-for="question in group.questions"
          :key="question"
          type="button"
          class="prompt"
          @click="emit('submit', question)"
        >
          <span>{{ question }}</span>
          <b aria-hidden="true">↗</b>
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.prompt-groups {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  align-items: stretch;
  gap: 12px;
}

.prompt-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  min-width: 0;
  padding: 15px;
  border: 1px solid var(--color-line);
  border-radius: 14px;
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.group-heading {
  display: flex;
  align-items: center;
  gap: 9px;
}

.group-badge {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-brand-soft);
}

.prompt-group:nth-child(2) .group-badge {
  background: var(--color-amber);
  box-shadow: 0 0 0 3px var(--color-amber-soft);
}

.prompt-group:nth-child(3) .group-badge {
  background: var(--color-success);
  box-shadow: 0 0 0 3px var(--color-success-soft);
}

.group-code {
  display: block;
  color: var(--color-muted);
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

h3 {
  margin: 1px 0 0;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--color-ink);
}

.group-list {
  display: grid;
  flex: 1;
  grid-auto-rows: 1fr;
  gap: 7px;
}

.prompt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 38px;
  padding: 7px 10px;
  border: 1px solid var(--color-line);
  border-radius: 10px;
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  text-align: left;
  font-size: 12.5px;
  line-height: 1.45;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.prompt:hover {
  border-color: var(--color-brand-border);
  color: var(--color-brand);
  background: var(--color-brand-soft);
}

.prompt b {
  flex: none;
  color: var(--color-muted);
  font-size: 13.5px;
  font-weight: 500;
  transition: transform 0.15s ease, color 0.15s ease;
}

.prompt:hover b {
  color: var(--color-brand);
  transform: translate(2px, -2px);
}

@media (max-width: 820px) {
  .prompt-groups {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
