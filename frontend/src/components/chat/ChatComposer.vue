<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { useI18n } from '../../i18n'
import type { RetrievalMode } from '../../types/api'

const { t } = useI18n()

interface RetrievalModeOption {
  value: RetrievalMode
  label: string
  shortLabel: string
  badge?: string
  tip: string
}

const retrievalModeOptions = computed<readonly RetrievalModeOption[]>(() => [
  {
    value: 'mix',
    label: t('composer.modeMixLabel'),
    shortLabel: t('composer.modeMixShort'),
    badge: t('composer.modeMixBadge'),
    tip: t('composer.modeMixTip'),
  },
  {
    value: 'hybrid',
    label: t('composer.modeHybridLabel'),
    shortLabel: t('composer.modeHybridShort'),
    tip: t('composer.modeHybridTip'),
  },
  {
    value: 'local',
    label: t('composer.modeLocalLabel'),
    shortLabel: t('composer.modeLocalShort'),
    tip: t('composer.modeLocalTip'),
  },
  {
    value: 'global',
    label: t('composer.modeGlobalLabel'),
    shortLabel: t('composer.modeGlobalShort'),
    tip: t('composer.modeGlobalTip'),
  },
  {
    value: 'naive',
    label: t('composer.modeNaiveLabel'),
    shortLabel: t('composer.modeNaiveShort'),
    tip: t('composer.modeNaiveTip'),
  },
])

const props = defineProps<{
  disabled?: boolean
  generating?: boolean
  error?: string
  prefill?: string
  recording?: boolean
  voiceNotice?: string
  enableThinking?: boolean
  retrievalMode?: RetrievalMode
}>()
const emit = defineEmits<{
  submit: [question: string]
  toggleRecording: []
  toggleThinking: []
  'update:retrievalMode': [mode: RetrievalMode]
  stop: []
}>()

const question = ref('')
const modeMenuOpen = ref(false)
const modePopoverDown = ref(false)
const modeHovered = ref(false)
const modeFocused = ref(false)
const pickerRef = useTemplateRef<HTMLElement>('pickerRef')
const currentMode = computed<RetrievalMode>(() => props.retrievalMode ?? 'mix')
const currentModeOption = computed(
  () => retrievalModeOptions.value.find((item) => item.value === currentMode.value) ?? retrievalModeOptions.value[0],
)
const showModeTooltip = computed(() => !modeMenuOpen.value && (modeHovered.value || modeFocused.value))

// Speech input lands here rather than being submitted directly: misheard
// industrial terms must be reviewed by the user before they reach the pipeline.
watch(() => props.prefill, (value) => { if (value) question.value = value })

const input = useTemplateRef<HTMLTextAreaElement>('input')
const stopButton = useTemplateRef<HTMLButtonElement>('stopButton')

watch(() => props.generating, (generating) => {
  if (!generating && document.activeElement === stopButton.value) {
    void nextTick(() => input.value?.focus({ preventScroll: true }))
  }
})

watch(() => props.disabled, (disabled) => {
  if (disabled) modeMenuOpen.value = false
})

function updatePopoverDirection() {
  const rect = pickerRef.value?.getBoundingClientRect()
  if (!rect || typeof window === 'undefined') {
    modePopoverDown.value = false
    return
  }
  const spaceAbove = rect.top
  const spaceBelow = window.innerHeight - rect.bottom
  modePopoverDown.value = spaceAbove < 380 && spaceBelow >= spaceAbove
}

function toggleModeMenu() {
  if (props.disabled || props.generating) return
  if (!modeMenuOpen.value) {
    updatePopoverDirection()
  }
  modeMenuOpen.value = !modeMenuOpen.value
}

function selectMode(mode: RetrievalMode) {
  emit('update:retrievalMode', mode)
  modeMenuOpen.value = false
  modeFocused.value = false
}

function onDocumentClick(event: MouseEvent) {
  if (!modeMenuOpen.value) return
  const target = event.target as Node | null
  if (target && !pickerRef.value?.contains(target)) {
    modeMenuOpen.value = false
  }
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    modeMenuOpen.value = false
    modeFocused.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onDocumentKeydown)
})

function submit() {
  const value = question.value.trim()
  if (!value || props.disabled || props.generating) return
  modeMenuOpen.value = false
  emit('submit', value)
  question.value = ''
}

function onEnter(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  submit()
}
</script>

<template>
  <form class="composer" @submit.prevent="submit">
    <label for="question" class="sr-only">{{ t('composer.inputLabel') }}</label>
    <textarea
      id="question"
      ref="input"
      v-model="question"
      rows="2"
      :disabled="disabled || generating"
      :placeholder="t('composer.placeholder')"
      @keydown.enter.exact="onEnter"
    />

    <div class="composer-bar">
      <div class="composer-hints">
        <p v-if="voiceNotice" class="composer-voice" role="status">{{ voiceNotice }}</p>
        <p v-if="error" class="composer-error">{{ error }}</p>
        <small v-if="!voiceNotice && !error">{{ t('composer.footerHint') }}</small>
      </div>

      <div class="composer-actions">
        <div
          ref="pickerRef"
          class="mode-picker"
          @mouseenter="modeHovered = true"
          @mouseleave="modeHovered = false"
        >
          <button
            type="button"
            class="mode-toggle"
            :class="{ 'mode-toggle--active': modeMenuOpen || currentMode !== 'mix' }"
            :disabled="disabled || generating"
            :aria-label="t('composer.modeToggleAria')"
            aria-haspopup="listbox"
            :aria-expanded="modeMenuOpen"
            :title="`${currentModeOption.label} (${currentModeOption.value})：${currentModeOption.tip}`"
            @focus="modeFocused = true"
            @blur="modeFocused = false"
            @click="toggleModeMenu"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
            <span>{{ currentModeOption.shortLabel }} · {{ currentModeOption.value }}</span>
            <span class="mode-caret" aria-hidden="true">▾</span>
          </button>

          <div v-if="showModeTooltip" class="mode-tooltip" role="tooltip">
            <div class="mode-tooltip-title">
              <strong>{{ currentModeOption.label }}</strong>
              <span class="mono">{{ currentModeOption.value }}</span>
            </div>
            <p>{{ currentModeOption.tip }}</p>
            <span class="mode-tooltip-hint">{{ t('composer.modeTooltipHint') }}</span>
          </div>

          <div
            v-if="modeMenuOpen"
            class="mode-popover"
            :class="{ 'mode-popover--down': modePopoverDown }"
            role="listbox"
            :aria-label="t('composer.modeMenuAria')"
          >
            <div class="mode-popover-head">
              <strong>{{ t('composer.modeMenuTitle') }}</strong>
              <span>{{ t('composer.modeMenuSub') }}</span>
            </div>
            <button
              v-for="option in retrievalModeOptions"
              :key="option.value"
              type="button"
              role="option"
              class="mode-option"
              :class="{ 'mode-option--selected': option.value === currentMode }"
              :aria-selected="option.value === currentMode"
              @click="selectMode(option.value)"
            >
              <div class="mode-option-top">
                <span class="mode-option-title">
                  <strong>{{ option.label }}</strong>
                  <code class="mode-code">{{ option.value }}</code>
                  <span v-if="option.badge" class="mode-badge">{{ option.badge }}</span>
                </span>
                <span v-if="option.value === currentMode" class="mode-check" aria-hidden="true">✓</span>
              </div>
              <p class="mode-option-tip">{{ option.tip }}</p>
            </button>
          </div>
        </div>

        <button
          type="button"
          class="thinking-toggle"
          :class="{ 'thinking-toggle--active': enableThinking }"
          :disabled="disabled || generating"
          :aria-pressed="Boolean(enableThinking)"
          :aria-label="t('composer.thinkingAria')"
          @click="emit('toggleThinking')"
        >
          <span aria-hidden="true">✦</span>
          <span>{{ t('composer.thinkingLabel') }}</span>
        </button>

        <button
          type="button"
          class="mic"
          :class="{ 'mic--recording': recording }"
          :disabled="disabled || generating"
          :aria-label="recording ? t('composer.micStop') : t('composer.micStart')"
          @click="emit('toggleRecording')"
        >
          <svg v-if="!recording" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <rect x="9" y="2" width="6" height="12" rx="3" />
            <path d="M5 10a7 7 0 0 0 14 0M12 19v3m-4 0h8" />
          </svg>
          <span v-else aria-hidden="true">■</span>
          <span>{{ recording ? t('composer.micStop') : t('composer.micStart') }}</span>
        </button>

        <button v-if="generating" ref="stopButton" type="button" class="send send--stop" @click="emit('stop')">
          <span aria-hidden="true">■</span> {{ t('composer.stopGenerate') }}
        </button>
        <button
          v-else
          type="submit"
          class="send"
          :disabled="disabled || !question.trim()"
          :aria-label="t('composer.send')"
        >
          <span>{{ t('composer.send') }}</span>
          <span aria-hidden="true">↗</span>
        </button>
      </div>
    </div>
  </form>
</template>

<style scoped>
.composer {
  padding: 14px 16px 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: 20px;
  background: var(--color-surface);
  box-shadow: var(--shadow-floating);
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.composer:focus-within {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 4px var(--color-focus), var(--shadow-floating);
}

textarea {
  display: block;
  width: 100%;
  min-height: 60px;
  max-height: 200px;
  resize: none;
  padding: 2px 4px 10px;
  border: 0;
  border-radius: 0;
  color: var(--color-ink);
  background: transparent;
  font-size: 14.5px;
  line-height: 1.65;
}

textarea:focus {
  outline: none;
}

textarea::placeholder {
  color: var(--color-muted);
}

textarea:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.composer-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding-top: 10px;
  border-top: 1px solid var(--color-line);
}

.composer-hints {
  flex: 1 1 220px;
  min-width: 0;
}

.composer-hints small {
  display: block;
  color: var(--color-muted);
  font-size: 11.5px;
  line-height: 1.45;
}

.composer-voice {
  margin: 0;
  color: var(--color-brand);
  font-size: 12px;
  font-weight: 600;
}

.composer-error {
  margin: 0;
  color: var(--color-danger);
  font-size: 12px;
  font-weight: 600;
}

.composer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-inline-start: auto;
}

.mode-picker {
  position: relative;
}

.mode-toggle,
.thinking-toggle,
.mic,
.send {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 36px;
  padding: 0 14px;
  border-radius: var(--radius-pill);
  font-size: 12.5px;
  font-weight: 600;
  transition: background-color 0.16s ease, border-color 0.16s ease, filter 0.16s ease, transform 0.16s ease;
}

.mode-toggle,
.thinking-toggle,
.mic {
  border: 1px solid var(--color-line-strong);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
}

.mode-toggle svg,
.mic svg {
  width: 14px;
  height: 14px;
}

.mode-caret {
  font-size: 10px;
  line-height: 1;
  opacity: 0.75;
}

.mode-toggle:enabled:hover,
.thinking-toggle:enabled:hover,
.mic:enabled:hover {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.mode-toggle--active,
.thinking-toggle--active {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.mode-toggle:disabled,
.thinking-toggle:disabled,
.mic:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.mode-tooltip,
.mode-popover {
  position: absolute;
  bottom: calc(100% + 10px);
  right: 0;
  z-index: 40;
  border: 1px solid var(--color-line-strong);
  border-radius: 14px;
  background: var(--color-surface);
  box-shadow: var(--shadow-floating);
}

.mode-tooltip {
  width: min(290px, calc(100vw - 48px));
  padding: 10px 12px;
  pointer-events: none;
}

.mode-tooltip-title {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
  font-size: 12.5px;
  color: var(--color-ink);
}

.mode-tooltip-title span {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 11px;
  font-weight: 600;
}

.mode-tooltip p {
  margin: 0 0 6px;
  color: var(--color-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.mode-tooltip-hint {
  display: block;
  color: var(--color-muted);
  font-size: 11px;
}

.mode-popover {
  width: min(370px, calc(100vw - 40px));
  max-height: min(368px, calc(100vh - 96px));
  overflow-y: auto;
  padding: 6px;
}

.mode-popover--down {
  top: calc(100% + 10px);
  bottom: auto;
}

.mode-popover-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px 7px;
  border-bottom: 1px solid var(--color-line);
  margin-bottom: 4px;
}

.mode-popover-head strong {
  color: var(--color-ink);
  font-size: 12.5px;
}

.mode-popover-head span {
  color: var(--color-muted);
  font-size: 11px;
}

.mode-option {
  display: block;
  width: 100%;
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.mode-option + .mode-option {
  margin-top: 2px;
}

.mode-option:hover {
  background: var(--color-surface-subtle);
  border-color: var(--color-line);
}

.mode-option--selected {
  background: var(--color-brand-soft);
  border-color: var(--color-brand-border);
}

.mode-option-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 3px;
}

.mode-option-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--color-ink);
}

.mode-code {
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 11px;
}

.mode-option--selected .mode-code {
  background: var(--color-surface);
  color: var(--color-brand);
}

.mode-badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 10.5px;
  font-weight: 700;
}

.mode-check {
  color: var(--color-brand);
  font-size: 13px;
  font-weight: 700;
}

.mode-option-tip {
  margin: 0;
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  line-height: 1.45;
}

.mic--recording {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.send {
  border: 0;
  padding: 0 18px;
  color: #ffffff;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
}

.send:enabled:hover {
  filter: brightness(1.06);
  transform: translateY(-1px);
}

.send:disabled {
  opacity: 0.45;
  box-shadow: none;
  cursor: not-allowed;
}

.send--stop {
  border: 1px solid var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
  box-shadow: none;
}

.send--stop:hover {
  filter: none;
  transform: none;
  background: var(--color-danger-soft-hover);
}

@media (max-width: 540px) {
  .composer-actions {
    width: 100%;
    flex-wrap: wrap;
    justify-content: flex-end;
  }

  .mode-tooltip,
  .mode-popover {
    left: 0;
    right: auto;
  }
}
</style>
