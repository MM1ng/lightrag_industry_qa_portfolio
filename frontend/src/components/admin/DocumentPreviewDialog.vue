<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, useId, useTemplateRef, watch } from 'vue'
import { ApiClientError } from '../../api/client'
import { getDocumentPreview } from '../../api/documentPreview'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'

const { t } = useI18n()

const props = defineProps<{
  kbId: string
  document: { id: string; original_file_name: string } | null
}>()
const emit = defineEmits<{ closed: [] }>()
const session = useSessionStore()
const dialog = useTemplateRef<HTMLDialogElement>('dialog')
const viewport = useTemplateRef<HTMLElement>('viewport')
const titleId = useId()
const imageUrl = ref('')
const loading = ref(false)
const error = ref('')
const page = ref(1)
const pageCount = ref(0)
const jumpPage = ref<number | string>(1)
let inFlight: AbortController | undefined

function clearImage() {
  if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
  imageUrl.value = ''
}

function cancelPreview() {
  inFlight?.abort()
  inFlight = undefined
  clearImage()
  loading.value = false
}

async function showPage(target: number) {
  const doc = props.document
  if (!doc || !Number.isInteger(target) || target < 1 || (pageCount.value && target > pageCount.value)) return
  cancelPreview()
  const controller = new AbortController()
  inFlight = controller
  page.value = target
  jumpPage.value = target
  loading.value = true
  error.value = ''

  try {
    const result = await getDocumentPreview(props.kbId, doc.id, target, session.adminToken, controller.signal)
    if (controller.signal.aborted) return
    pageCount.value = result.pageCount
    imageUrl.value = URL.createObjectURL(result.image)
    await nextTick()
    if (!controller.signal.aborted && viewport.value) viewport.value.scrollTop = 0
  } catch (cause) {
    if (controller.signal.aborted) return
    if (cause instanceof ApiClientError && (cause.status === 401 || cause.status === 403)) {
      error.value = t('adminPreview.errAuth')
    } else if (cause instanceof ApiClientError && cause.status === 404) {
      error.value = cause.message
    } else {
      error.value = t('adminPreview.errLoad')
    }
  } finally {
    if (inFlight === controller) loading.value = false
  }
}

function syncPreview() {
  if (!props.document) {
    cancelPreview()
    if (dialog.value?.open) dialog.value.close()
    return
  }
  pageCount.value = 0
  if (dialog.value && !dialog.value.open) dialog.value.showModal()
  void showPage(1)
}

watch(() => [props.kbId, props.document?.id], syncPreview, { flush: 'post' })
onMounted(syncPreview)

function onClose() {
  cancelPreview()
  emit('closed')
}

onBeforeUnmount(cancelPreview)
</script>

<template>
  <dialog ref="dialog" class="preview-dialog" :aria-labelledby="titleId" @close="onClose">
    <header class="preview-heading">
      <div>
        <span class="mono">{{ t('adminPreview.eyebrow') }}</span>
        <h2 :id="titleId">{{ document?.original_file_name ?? t('adminPreview.fallbackTitle') }}</h2>
      </div>
      <form method="dialog">
        <button type="submit" autofocus>{{ t('adminPreview.close') }}</button>
      </form>
    </header>

    <div v-if="pageCount" class="preview-toolbar">
      <button type="button" :disabled="page <= 1" @click="showPage(page - 1)">{{ t('adminPreview.prevPage') }}</button>
      <form class="jump" @submit.prevent="showPage(Number(jumpPage))">
        <label>
          {{ t('adminPreview.pageInput') }}
          <input v-model.number="jumpPage" type="number" min="1" :max="pageCount" step="1" required />
        </label>
        <span class="mono">{{ t('adminPreview.totalPages', { count: pageCount }) }}</span>
        <button type="submit">{{ t('adminPreview.jump') }}</button>
      </form>
      <button type="button" :disabled="page >= pageCount" @click="showPage(page + 1)">{{ t('adminPreview.nextPage') }}</button>
    </div>

    <div ref="viewport" class="preview-viewport" tabindex="0" role="region" :aria-label="t('adminPreview.regionAria')">
      <p v-if="loading" class="preview-state" role="status">{{ t('adminPreview.loadingPage', { page }) }}</p>
      <div v-else-if="error" class="preview-state preview-state--error">
        <p role="alert">{{ error }}</p>
        <button type="button" @click="showPage(page)">{{ t('topbar.retry') }}</button>
      </div>
      <img v-else-if="imageUrl" :src="imageUrl" :alt="t('adminPreview.alt', { name: document?.original_file_name ?? 'PDF', page })" />
    </div>
  </dialog>
</template>

<style scoped>
/* Linear 预览弹窗：提升表面 + 发丝线 + 遮罩轻模糊 */
.preview-dialog {
  inline-size: min(940px, calc(100% - 28px));
  block-size: min(850px, calc(100vh - 28px));
  block-size: min(850px, calc(100dvh - 28px));
  max-inline-size: none;
  max-block-size: none;
  padding: 0;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-card);
  background: var(--color-surface-elevated);
  color: var(--color-ink);
  box-shadow: var(--color-inner-highlight), var(--shadow-overlay);
  overflow: hidden;
}

.preview-dialog[open] {
  display: flex;
  flex-direction: column;
}

.preview-dialog:modal {
  overscroll-behavior: contain;
}

.preview-dialog::backdrop {
  background: var(--color-backdrop);
  backdrop-filter: blur(4px);
  overflow: hidden;
  overscroll-behavior: contain;
}

.preview-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface-elevated);
}

.preview-heading > div {
  min-inline-size: 0;
}

.preview-heading span {
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.preview-heading h2 {
  margin: 2px 0 0;
  overflow-wrap: anywhere;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.preview-toolbar,
.jump,
.jump label {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: center;
  gap: 6px 8px;
}

.preview-toolbar {
  padding: 8px 14px;
  color: var(--color-muted);
  font-size: 12px;
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
}

button,
input {
  min-height: 28px;
  padding-inline: 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink);
  background: var(--color-surface-elevated);
}

button {
  color: var(--color-ink-secondary);
  box-shadow: var(--color-inner-highlight);
  font-size: 12px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

button:enabled:hover {
  background: var(--color-surface-muted);
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

input {
  inline-size: 4.2rem;
  text-align: center;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

input:focus {
  outline: none;
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.preview-viewport {
  flex: 1;
  min-block-size: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 16px;
  background: var(--color-preview-stage);
}

.preview-viewport:focus-visible {
  outline-offset: -3px;
}

img {
  display: block;
  inline-size: min(100%, 780px);
  block-size: auto;
  margin-inline: auto;
  border: 1px solid var(--color-line);
  border-radius: 4px;
  box-shadow: var(--shadow-floating);
}

.preview-state {
  margin: 28px auto;
  max-width: 360px;
  padding: 16px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  text-align: center;
  color: var(--color-muted);
  font-size: 13px;
}

.preview-state--error p {
  margin: 0 0 12px;
  color: var(--color-danger);
  font-weight: 500;
}
</style>
