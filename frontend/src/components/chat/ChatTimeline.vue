<script setup lang="ts">
import { computed } from 'vue'
import type { PendingAnswer } from '../../composables/useChatAnswerStream'
import type { ChatMessage } from '../../app/stores/session'
import AnswerMessage from './AnswerMessage.vue'

const props = defineProps<{ messages: ChatMessage[]; pending?: PendingAnswer | null }>()
const rows = computed(() => (props.pending ? [...props.messages, props.pending] : props.messages))
const emit = defineEmits<{
  selectCitation: [messageId: string, citationId: string]
  retry: [question: string]
  feedback: [messageId: string, payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }]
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
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">
            <path d="M12 3 4.5 7.5v9L12 21l7.5-4.5v-9L12 3Z" />
            <circle cx="12" cy="12" r="2.4" />
          </svg>
        </div>
        <div class="message-content">
          <AnswerMessage
            :message="message"
            @select-citation="emit('selectCitation', message.id, $event)"
            @retry="emit('retry', $event)"
            @feedback="emit('feedback', message.id, $event)"
          />
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.timeline {
  display: grid;
  gap: 22px;
}

.user-row {
  display: flex;
  justify-content: flex-end;
}

.question-bubble {
  max-width: min(78%, 640px);
  padding: 11px 16px;
  border: 1px solid var(--color-brand-border);
  border-radius: 18px 18px 6px 18px;
  color: var(--color-ink);
  background: var(--color-brand-soft);
  font-size: 14.5px;
  font-weight: 500;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.timeline-item--assistant {
  display: grid;
  grid-template-columns: 32px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}

.avatar--assistant {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  color: #ffffff;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
}

.avatar--assistant svg {
  width: 17px;
  height: 17px;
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
