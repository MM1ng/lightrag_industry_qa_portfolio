<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '../app/stores/session'
import { useI18n, type MessageKey } from '../i18n'
import type { RetrievalMode } from '../types/api'

/**
 * Linear 风格全局命令面板（Ctrl/⌘ + K）。
 * 只调用已有的路由、会话状态与布局回调，不引入新的业务逻辑。
 */
const props = defineProps<{ open: boolean; theme: 'light' | 'dark' }>()
const emit = defineEmits<{ close: []; toggleTheme: []; clearChat: [] }>()

const { t, locale, setLocale } = useI18n()
const router = useRouter()
const session = useSessionStore()

interface Command {
  id: string
  group: 'nav' | 'mode' | 'actions'
  label: string
  hint?: string
  keywords: string
  active?: boolean
  run: () => void
}

const query = ref('')
const activeIndex = ref(0)
const inputRef = useTemplateRef<HTMLInputElement>('inputRef')
const listRef = useTemplateRef<HTMLElement>('listRef')

function go(path: string) {
  void router.push(path)
}

const modeKeys: Array<{ value: RetrievalMode; label: MessageKey }> = [
  { value: 'mix', label: 'composer.modeMixLabel' },
  { value: 'hybrid', label: 'composer.modeHybridLabel' },
  { value: 'local', label: 'composer.modeLocalLabel' },
  { value: 'global', label: 'composer.modeGlobalLabel' },
  { value: 'naive', label: 'composer.modeNaiveLabel' },
]

const commands = computed<Command[]>(() => {
  const list: Command[] = [
    { id: 'nav-chat', group: 'nav', label: t('nav.chat'), hint: '/chat', keywords: 'chat qa 问答 对话', run: () => go('/chat') },
    { id: 'nav-graph', group: 'nav', label: t('nav.graph'), hint: '/graph', keywords: 'graph 图谱 knowledge', run: () => go('/graph') },
  ]
  if (session.hasAdminAccess) {
    list.push(
      { id: 'nav-kbs', group: 'nav', label: t('nav.kbs'), hint: '/admin', keywords: 'kb knowledge 知识库', run: () => go('/admin/knowledge-bases') },
      { id: 'nav-docs', group: 'nav', label: t('nav.documents'), hint: '/admin', keywords: 'documents 文档', run: () => go('/admin/documents') },
      { id: 'nav-jobs', group: 'nav', label: t('nav.jobs'), hint: '/admin', keywords: 'jobs 任务', run: () => go('/admin/jobs') },
      { id: 'nav-gens', group: 'nav', label: t('nav.generations'), hint: '/admin', keywords: 'generations 代际 版本', run: () => go('/admin/generations') },
      { id: 'nav-eval', group: 'nav', label: t('nav.evaluation'), hint: '/admin', keywords: 'evaluation 评估 评测', run: () => go('/admin/evaluation') },
    )
  } else {
    list.push({ id: 'nav-admin', group: 'nav', label: t('cmd.adminLogin'), hint: '/admin', keywords: 'admin login 管理员 登录', run: () => go('/admin/login') })
  }
  for (const mode of modeKeys) {
    list.push({
      id: `mode-${mode.value}`,
      group: 'mode',
      label: t(mode.label),
      hint: mode.value,
      keywords: `mode 检索 ${mode.value}`,
      active: session.retrievalMode === mode.value,
      run: () => { session.retrievalMode = mode.value },
    })
  }
  list.push(
    { id: 'act-theme', group: 'actions', label: t('cmd.toggleTheme'), hint: props.theme === 'dark' ? t('theme.light') : t('theme.dark'), keywords: 'theme dark light 主题 深色 浅色', run: () => emit('toggleTheme') },
    { id: 'act-locale', group: 'actions', label: t('cmd.toggleLocale'), hint: locale.value === 'en' ? '中文' : 'English', keywords: 'language locale 语言 english 中文', run: () => setLocale(locale.value === 'en' ? 'zh' : 'en') },
    { id: 'act-thinking', group: 'actions', label: t('cmd.toggleThinking'), keywords: 'thinking 思考', active: session.enableThinking, run: () => { session.enableThinking = !session.enableThinking } },
  )
  if (session.messages.length) {
    list.push({ id: 'act-clear', group: 'actions', label: t('cmd.clearChat'), keywords: 'clear 清空 会话', run: () => emit('clearChat') })
  }
  return list
})

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return commands.value
  return commands.value.filter((cmd) => `${cmd.label} ${cmd.hint ?? ''} ${cmd.keywords}`.toLowerCase().includes(q))
})

const groups = computed(() => {
  const order: Array<{ key: Command['group']; title: string }> = [
    { key: 'nav', title: t('cmd.groupNav') },
    { key: 'mode', title: t('cmd.groupMode') },
    { key: 'actions', title: t('cmd.groupActions') },
  ]
  return order
    .map((group) => ({ ...group, items: filtered.value.filter((cmd) => cmd.group === group.key) }))
    .filter((group) => group.items.length)
})

function indexOf(cmd: Command) {
  return filtered.value.indexOf(cmd)
}

watch(query, () => { activeIndex.value = 0 })

watch(() => props.open, async (open) => {
  if (!open) return
  query.value = ''
  activeIndex.value = 0
  await nextTick()
  inputRef.value?.focus()
})

function scrollActiveIntoView() {
  void nextTick(() => {
    listRef.value?.querySelector<HTMLElement>('[data-active="true"]')?.scrollIntoView?.({ block: 'nearest' })
  })
}

function run(cmd: Command | undefined) {
  if (!cmd) return
  emit('close')
  cmd.run()
}

function onKeydown(event: KeyboardEvent) {
  const total = filtered.value.length
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    emit('close')
  } else if (event.key === 'ArrowDown') {
    event.preventDefault()
    if (total) activeIndex.value = (activeIndex.value + 1) % total
    scrollActiveIntoView()
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    if (total) activeIndex.value = (activeIndex.value - 1 + total) % total
    scrollActiveIntoView()
  } else if (event.key === 'Enter') {
    if (event.isComposing) return
    event.preventDefault()
    run(filtered.value[activeIndex.value])
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="cmdk-layer" role="presentation" @click.self="emit('close')">
      <section class="cmdk" role="dialog" aria-modal="true" :aria-label="t('cmd.aria')" @keydown="onKeydown">
        <div class="cmdk-search">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
            <circle cx="11" cy="11" r="7" />
            <path d="m20 20-3.5-3.5" />
          </svg>
          <input
            ref="inputRef"
            v-model="query"
            class="cmdk-input"
            type="text"
            :placeholder="t('cmd.placeholder')"
            :aria-label="t('cmd.placeholder')"
            autocomplete="off"
            spellcheck="false"
          />
          <kbd>{{ t('drawer.escHint') }}</kbd>
        </div>

        <div ref="listRef" class="cmdk-list" role="listbox" :aria-label="t('cmd.aria')">
          <template v-if="groups.length">
            <div v-for="group in groups" :key="group.key" class="cmdk-group">
              <p class="cmdk-group-title">{{ group.title }}</p>
              <button
                v-for="cmd in group.items"
                :key="cmd.id"
                type="button"
                role="option"
                class="cmdk-item"
                :data-active="indexOf(cmd) === activeIndex"
                :aria-selected="indexOf(cmd) === activeIndex"
                @mousemove="activeIndex = indexOf(cmd)"
                @click="run(cmd)"
              >
                <span class="cmdk-item-label">{{ cmd.label }}</span>
                <span class="cmdk-item-meta">
                  <span v-if="cmd.active" class="cmdk-check" aria-hidden="true">✓</span>
                  <code v-if="cmd.hint" class="mono">{{ cmd.hint }}</code>
                </span>
              </button>
            </div>
          </template>
          <p v-else class="cmdk-empty">{{ t('cmd.empty') }}</p>
        </div>

        <footer class="cmdk-footer">
          <span>{{ t('cmd.footerHint') }}</span>
          <span class="cmdk-brand mono">LIGHTRAG STUDIO</span>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.cmdk-layer {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding: min(16vh, 140px) 16px 16px;
  background: var(--color-backdrop);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
  animation: cmdk-fade 0.12s ease-out;
}

.cmdk {
  width: min(560px, 100%);
  overflow: hidden;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-card);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight), var(--shadow-overlay);
  animation: cmdk-rise 0.14s ease-out;
}

.cmdk-search {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 14px;
  border-bottom: 1px solid var(--color-line);
}

.cmdk-search svg {
  flex: none;
  width: 16px;
  height: 16px;
  color: var(--color-muted);
}

.cmdk-input {
  flex: 1;
  min-width: 0;
  height: 50px;
  border: 0;
  outline: none;
  color: var(--color-ink);
  background: transparent;
  font-size: 14.5px;
}

.cmdk-input::placeholder {
  color: var(--color-subtle);
}

kbd {
  padding: 2px 6px;
  border: 1px solid var(--color-line-strong);
  border-radius: 5px;
  color: var(--color-muted);
  background: var(--color-surface-subtle);
  font-family: var(--font-mono);
  font-size: 10.5px;
}

.cmdk-list {
  max-height: min(380px, 56vh);
  overflow-y: auto;
  padding: 6px;
}

.cmdk-group + .cmdk-group {
  margin-top: 4px;
}

.cmdk-group-title {
  margin: 6px 10px 4px;
  color: var(--color-subtle);
  font-size: 11px;
  font-weight: 500;
}

.cmdk-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  min-height: 36px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: transparent;
  text-align: left;
  font-size: 13px;
}

.cmdk-item[data-active='true'] {
  color: var(--color-ink);
  background: var(--color-rail-active-bg);
}

.cmdk-item-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cmdk-item-meta {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.cmdk-item-meta code {
  color: var(--color-subtle);
  font-size: 11px;
}

.cmdk-check {
  color: var(--color-brand);
  font-size: 12px;
  font-weight: 700;
}

.cmdk-empty {
  margin: 0;
  padding: 26px 12px;
  color: var(--color-muted);
  font-size: 13px;
  text-align: center;
}

.cmdk-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 9px 14px;
  border-top: 1px solid var(--color-line);
  color: var(--color-subtle);
  font-size: 11px;
}

.cmdk-brand {
  font-size: 10px;
  letter-spacing: 0.1em;
}

@keyframes cmdk-fade {
  from { opacity: 0; }
}

@keyframes cmdk-rise {
  from { opacity: 0; transform: translateY(-6px) scale(0.985); }
}
</style>
