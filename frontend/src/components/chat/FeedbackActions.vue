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
  gap: 8px;
  color: var(--color-muted);
  font-size: 12px;
}

.feedback > button {
  min-height: 28px;
  padding: 0 11px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font-size: 12px;
  font-weight: 600;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.feedback > button:hover {
  color: var(--color-brand);
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
}

.feedback-form {
  display: grid;
  gap: 10px;
  width: 100%;
  margin-top: 8px;
  padding: 13px;
  border: 1px solid var(--color-amber-border);
  border-radius: 12px;
  background: var(--color-amber-soft);
}

.feedback-form label {
  display: grid;
  gap: 5px;
  color: var(--color-ink);
  font-size: 12px;
  font-weight: 600;
}

select,
textarea {
  padding: 7px 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: 8px;
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 12.5px;
}

select {
  min-height: 34px;
}

.feedback-submit {
  justify-self: start;
  min-height: 32px;
  padding: 0 14px;
  border: 0;
  border-radius: var(--radius-pill);
  color: #ffffff;
  background: var(--color-amber);
  font-size: 12px;
  font-weight: 600;
}

.feedback-done {
  display: inline-block;
  color: var(--color-success);
  font-size: 12px;
  font-weight: 600;
}
</style>
