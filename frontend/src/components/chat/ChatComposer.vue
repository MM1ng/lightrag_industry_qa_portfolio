<script setup lang="ts">
import { nextTick, ref, useTemplateRef, watch } from 'vue'

const props = defineProps<{
  disabled?: boolean
  generating?: boolean
  error?: string
  prefill?: string
  recording?: boolean
  voiceNotice?: string
}>()
const emit = defineEmits<{ submit: [question: string]; toggleRecording: []; stop: [] }>()

const question = ref('')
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

function submit() {
  const value = question.value.trim()
  if (!value || props.disabled || props.generating) return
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
    <label for="question" class="sr-only">向当前手册提问</label>
    <textarea
      id="question"
      ref="input"
      v-model="question"
      rows="2"
      :disabled="disabled || generating"
      placeholder="描述设备现象，或直接输入想核验的参数与操作步骤…"
      @keydown.enter.exact="onEnter"
    />

    <div class="composer-bar">
      <div class="composer-hints">
        <p v-if="voiceNotice" class="composer-voice" role="status">{{ voiceNotice }}</p>
        <p v-if="error" class="composer-error">{{ error }}</p>
        <small v-if="!voiceNotice && !error">回答会附上原手册片段；涉及安全的操作请以现场规程和授权为准。</small>
      </div>

      <div class="composer-actions">
        <button
          type="button"
          class="mic"
          :class="{ 'mic--recording': recording }"
          :disabled="disabled || generating"
          :aria-label="recording ? '停止录音' : '语音输入'"
          @click="emit('toggleRecording')"
        >
          <svg v-if="!recording" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <rect x="9" y="2" width="6" height="12" rx="3" />
            <path d="M5 10a7 7 0 0 0 14 0M12 19v3m-4 0h8" />
          </svg>
          <span v-else aria-hidden="true">■</span>
          <span>{{ recording ? '停止录音' : '语音输入' }}</span>
        </button>

        <button v-if="generating" ref="stopButton" type="button" class="send send--stop" @click="emit('stop')">
          <span aria-hidden="true">■</span> 停止生成
        </button>
        <button
          v-else
          type="submit"
          class="send"
          :disabled="disabled || !question.trim()"
          aria-label="发送问题"
        >
          <span>发送问题</span>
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

.mic {
  border: 1px solid var(--color-line-strong);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
}

.mic svg {
  width: 14px;
  height: 14px;
}

.mic:enabled:hover {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.mic--recording {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.mic:disabled {
  opacity: 0.5;
  cursor: not-allowed;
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
    justify-content: flex-end;
  }
}
</style>
