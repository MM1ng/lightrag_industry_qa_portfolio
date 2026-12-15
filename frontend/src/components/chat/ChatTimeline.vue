<script setup lang="ts">
import { computed } from 'vue'
import type { PendingAnswer } from '../../composables/useChatAnswerStream'
import type { ChatMessage } from '../../app/stores/session'
import type { RetrievalMode } from '../../types/api'
import AnswerMessage from './AnswerMessage.vue'

const props = defineProps<{ messages: ChatMessage[]; pending?: PendingAnswer | null }>()
const rows = computed(() => (props.pending ? [...props.messages, props.pending] : props.messages))
const emit = defineEmits<{
  selectCitation: [messageId: string, citationId: string]
  selectSuggestedSource: [messageId: string, index: number]
  retry: [question: string]
  feedback: [messageId: string, payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }]
  retryWith: [payload: { question: string; mode?: RetrievalMode; thinking?: boolean }]
  editQuestion: [question: string]
}>()
</script>

<template>
  <div class="timeline">
    <div
      v-for="message in rows"
      :key="message.id"
      class="timeline-item"
      :class="message.role === 'user' ? 'timeline-item--user' : 'timeline-item--assistant'"
    >
      <template v-if="message.role === 'user'">
        <div class="user-row">
          <div class="question-bubble">{{ message.content }}</div>
        </div>
      </template>

      <template v-else>
        <div class="avatar avatar--assistant" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M12 3 4.5 7.5v9L12 21l7.5-4.5v-9L12 3Z" />
            <path d="M4.5 7.5 12 12l7.5-4.5M12 12v9" />
          </svg>
        </div>
        <div class="message-content">
          <AnswerMessage
            :message="message"
            @select-citation="emit('selectCitation', message.id, $event)"
            @select-suggested-source="emit('selectSuggestedSource', message.id, $event)"
            @retry="emit('retry', $event)"
            @feedback="emit('feedback', message.id, $event)"
            @retry-with="emit('retryWith', $event)"
            @edit-question="emit('editQuestion', $event)"
          />
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.timeline {
  display: grid;
  gap: 24px;
}

.user-row {
  display: flex;
  justify-content: flex-end;
}

.question-bubble {
  max-width: min(78%, 620px);
  padding: 9px 14px;
  border: 1px solid var(--color-line-strong);
  border-radius: 12px 12px 4px 12px;
  color: var(--color-ink);
  background: var(--color-surface-subtle);
  box-shadow: var(--color-inner-highlight);
  font-size: 14px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.timeline-item--assistant {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}

.avatar--assistant {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  margin-top: 2px;
  border: 1px solid var(--color-line-strong);
  border-radius: 7px;
  color: var(--color-ink);
  background: linear-gradient(180deg, var(--color-surface-muted), var(--color-surface));
  box-shadow: var(--color-inner-highlight);
}

.avatar--assistant svg {
  width: 15px;
  height: 15px;
}

.message-content {
  min-width: 0;
}

@media (max-width: 640px) {
  .question-bubble {
    max-width: 90%;
  }

  .timeline-item--assistant {
    grid-template-columns: minmax(0, 1fr);
    gap: 8px;
  }

  .avatar--assistant {
    display: none;
  }
}
</style>
