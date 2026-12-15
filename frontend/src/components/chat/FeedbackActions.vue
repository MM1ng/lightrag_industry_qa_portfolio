<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from '../../i18n'

const { t } = useI18n()

const props = defineProps<{ submitted?: boolean }>()
const emit = defineEmits<{ submit: [payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }] }>()
const expanded = ref(false)
const reason = ref('answer_incomplete')
const comment = ref('')

function send(type: 'helpful' | 'unhelpful') {
  if (type === 'helpful') emit('submit', { type })
  else expanded.value = true
}

function submitNegative() {
  emit('submit', { type: 'unhelpful', reason: reason.value, comment: comment.value.trim() || undefined })
  expanded.value = false
}
</script>

<template>
  <div v-if="!props.submitted" class="feedback">
    <span>{{ t('feedback.prompt') }}</span>
    <button type="button" @click="send('helpful')">{{ t('feedback.helpful') }}</button>
    <button type="button" @click="send('unhelpful')">{{ t('feedback.unhelpful') }}</button>

    <div v-if="expanded" class="feedback-form">
      <label>
        {{ t('feedback.reasonLabel') }}
        <select v-model="reason">
          <option value="answer_incorrect">{{ t('feedback.reasonIncorrect') }}</option>
          <option value="citation_unsupported">{{ t('feedback.reasonUnsupported') }}</option>
          <option value="answer_incomplete">{{ t('feedback.reasonIncomplete') }}</option>
          <option value="answer_not_found">{{ t('feedback.reasonNotFound') }}</option>
          <option value="unsafe_or_unnecessary_answer">{{ t('feedback.reasonUnsafe') }}</option>
          <option value="other">{{ t('feedback.reasonOther') }}</option>
        </select>
      </label>
      <label>
        {{ t('feedback.commentLabel') }}
        <textarea v-model="comment" rows="2" :placeholder="t('feedback.commentPlaceholder')" />
      </label>
      <button type="button" class="feedback-submit" @click="submitNegative">{{ t('feedback.submit') }}</button>
    </div>
  </div>
  <span v-else class="feedback-done">{{ t('feedback.done') }}</span>
</template>

<style scoped>
.feedback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  color: var(--color-subtle);
  font-size: 12px;
}

.feedback > button {
  min-height: 26px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: 6px;
  color: var(--color-muted);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 500;
  transition: border-color 0.12s ease, color 0.12s ease;
}

.feedback > button:hover {
  color: var(--color-ink);
  border-color: var(--color-line-hover);
}

.feedback-form {
  display: grid;
  gap: 10px;
  width: 100%;
  margin-top: 8px;
  padding: 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface-subtle);
}

.feedback-form label {
  display: grid;
  gap: 5px;
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 500;
}

select,
textarea {
  padding: 6px 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 12.5px;
}

select:focus,
textarea:focus {
  outline: none;
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 3px var(--color-focus);
}

select {
  min-height: 32px;
}

.feedback-submit {
  justify-self: start;
  min-height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-control);
  color: var(--color-cta-ink);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  font-size: 12px;
  font-weight: 600;
}

.feedback-submit:hover {
  background: var(--color-cta-hover);
}

.feedback-done {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--color-muted);
  font-size: 12px;
}

.feedback-done::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-success);
}
</style>
