<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useI18n } from '../../i18n'

const { t } = useI18n()

const props = defineProps<{ src: string }>()
const frameState = shallowRef<'loading' | 'success' | 'empty' | 'error'>('loading')
const errorMessage = shallowRef('')
const attempt = shallowRef(0)

const userMessage = computed(() => {
  if (frameState.value === 'loading') return t('graph.stateLoadingMsg')
  if (frameState.value === 'empty') return t('graph.stateEmptyMsg')
  return errorMessage.value || t('graph.stateErrorDefault')
})

watch([() => props.src, attempt], async ([src], _previous, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  frameState.value = 'loading'
  errorMessage.value = ''

  try {
    const response = await fetch(src, {
      headers: { Accept: 'text/html' },
      signal: controller.signal,
    })
    if (controller.signal.aborted) return
    if (!response.ok) {
      if (response.status >= 500) errorMessage.value = t('graph.nativeNotReady')
      else if (response.status === 404) errorMessage.value = t('graph.nativeNotFound')
      else errorMessage.value = t('graph.nativeBadRequest')
      frameState.value = 'error'
      return
    }
    const html = (await response.text()).trim()
    if (controller.signal.aborted) return
    // The native endpoint returns a small HTML fragment when its subgraph is empty.
    frameState.value = !html || /^<div[^>]*>当前子图为空，没有可展示的节点。<\/div>$/u.test(html)
      ? 'empty'
      : 'success'
  } catch {
    if (controller.signal.aborted) return
    errorMessage.value = t('graph.nativeNetworkError')
    frameState.value = 'error'
  }
}, { immediate: true })

function fitNativeDocument(event: Event) {
  const frame = event.currentTarget as HTMLIFrameElement
  const doc = frame.contentDocument
  if (!doc?.getElementById('mynetwork') || doc.getElementById('ira-embedded-layout')) return

  // 同源 PyVis 页面保持浅色中性点阵画布（不跟随深色主题），保证后端固定节点配色与深色标签始终清晰可读。
  const style = doc.createElement('style')
  style.id = 'ira-embedded-layout'
  style.textContent = `
    html, body { height: 100%; margin: 0; }
    html > body { background: transparent; }
    html { background: radial-gradient(circle, rgba(15, 16, 18, 0.10) 1px, transparent 1.2px) 0 0 / 24px 24px, #FCFCFD; }
    body > center:has(> h1:empty) { display: none; }
    body > .card { height: 100%; border: 0; border-radius: 0; background: transparent; }
    body > .card > #mynetwork { height: 100%; padding: 0; border: 0; border-radius: 0; background: transparent; }
    div.vis-navigation .vis-button { filter: grayscale(1) brightness(.9); }
    div.vis-tooltip { max-width: min(380px, calc(100vw - 24px)) !important; }
  `
  doc.head.append(style)
}
</script>

<template>
  <div class="graph-frame">
    <div v-if="frameState !== 'success'" class="graph-state" :class="`graph-state--${frameState}`">
      <div class="state-message" role="status">
        <span class="state-icon">
          <svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
            <path d="m10 30 14-18 14 18M13 32h22m-11-17v21" />
            <circle cx="24" cy="10" r="4" />
            <circle cx="10" cy="32" r="4" />
            <circle cx="38" cy="32" r="4" />
            <circle cx="24" cy="39" r="3" />
          </svg>
        </span>
        <strong>{{ frameState === 'loading' ? t('graph.stateLoadingTitle') : frameState === 'empty' ? t('graph.stateEmptyTitle') : t('graph.stateErrorTitle') }}</strong>
        <p>{{ userMessage }}</p>
      </div>
      <button v-if="frameState !== 'loading'" type="button" @click="attempt++">{{ t('topbar.retry') }}</button>
    </div>
    <iframe v-else :src="src" :title="t('graph.nativeTitle')" @load="fitNativeDocument" />
  </div>
</template>

<style scoped>
/* PyVis iframe 容器：外框由 GraphView 统一提供（细边框 + 圆角） */
.graph-frame {
  --graph-height: clamp(460px, 64vh, 760px);
  --graph-height: clamp(460px, 64dvh, 760px);
  background: var(--color-canvas);
}

iframe {
  display: block;
  inline-size: 100%;
  block-size: var(--graph-height);
  border: 0;
  background: #FCFCFD;
}

.graph-state {
  display: grid;
  place-content: center;
  justify-items: center;
  gap: 14px;
  min-block-size: var(--graph-height);
  padding: 24px;
  text-align: center;
  background:
    radial-gradient(circle, var(--color-line-strong) 1px, transparent 1.2px) 0 0 / 24px 24px,
    var(--color-canvas);
}

.state-message {
  display: grid;
  justify-items: center;
  gap: 6px;
}

.state-icon {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  margin-block-end: 4px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-muted);
}

.state-icon svg {
  inline-size: 22px;
  block-size: 22px;
}

.graph-state--loading .state-icon svg {
  animation: frame-pulse 1.6s ease-in-out infinite;
}

.graph-state--error .state-icon {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.graph-state strong {
  color: var(--color-ink);
  font-size: 14px;
  font-weight: 600;
}

.graph-state p {
  max-inline-size: 400px;
  margin: 0;
  color: var(--color-muted);
  line-height: 1.55;
  font-size: 12.5px;
}

.graph-state button {
  min-height: 28px;
  padding-inline: 12px;
  border: 0;
  border-radius: var(--radius-control);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  color: var(--color-cta-ink);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.12s ease;
}

.graph-state button:hover {
  background: var(--color-cta-hover);
}

.graph-state button:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--color-focus);
}

@keyframes frame-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}

@media (prefers-reduced-motion: reduce) {
  .graph-state--loading .state-icon svg {
    animation: none;
  }
}
</style>
