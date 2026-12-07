<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useI18n } from '../../i18n'
import type { EvaluationComparison, EvaluationQuestion, EvaluationResult } from '../../types/api'

const props = defineProps<{ result: EvaluationResult | null; comparison: EvaluationComparison }>()
const { t } = useI18n()
const filter = shallowRef<'all' | 'positive' | 'negative' | 'changed'>('all')
const expanded = shallowRef<string | null>(null)

const rows = computed(() => {
  const current = props.result?.questions ?? []
  const compareById = new Map(props.comparison.questions.map((row) => [row.id, row]))
  return current
    .map((row) => ({ row, diff: compareById.get(String(row.id ?? row.question_id)) }))
    .filter(({ row, diff }) =>
      filter.value === 'all'
      || (filter.value === 'positive' && row.expects_evidence)
      || (filter.value === 'negative' && !row.expects_evidence)
      || (filter.value === 'changed' && diff?.changed),
    )
})

function questionId(row: EvaluationQuestion) {
  return String(row.id ?? row.question_id ?? '')
}

function toggle(id: string) {
  expanded.value = expanded.value === id ? null : id
}

function answerSummary(row: EvaluationQuestion): string {
  if (row.answer) return row.answer
  if (!row.expects_evidence && row.negative_case_passed) return t('evalQuestions.ansRefused')
  if (row.answer_sha256) return t('evalQuestions.ansDigest', { hash: String(row.answer_sha256).slice(0, 12) })
  return t('evalQuestions.ansEmpty')
}
</script>

<template>
  <section class="questions" aria-labelledby="questions-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">{{ t('evalQuestions.eyebrow', { count: Number(result?.metrics.question_count ?? 0) }) }}</span>
        <h2 id="questions-title">{{ t('evalQuestions.title') }}</h2>
      </div>
      <div class="filters" role="group" :aria-label="t('evalQuestions.filterAria')">
        <button
          v-for="item in [
            { key: 'all', label: t('evalQuestions.filterAll') },
            { key: 'positive', label: t('evalQuestions.filterPositive') },
            { key: 'negative', label: t('evalQuestions.filterNegative') },
            { key: 'changed', label: t('evalQuestions.filterChanged') },
          ]"
          :key="item.key"
          type="button"
          :class="{ active: filter === item.key }"
          @click="filter = item.key as typeof filter"
        >
          {{ item.label }}
        </button>
      </div>
    </div>

    <div v-if="!rows.length" class="empty-box">{{ t('evalQuestions.empty') }}</div>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('evalQuestions.colId') }}</th>
            <th scope="col">{{ t('evalQuestions.colQuery') }}</th>
            <th scope="col">{{ t('evalQuestions.colType') }}</th>
            <th scope="col">{{ t('evalQuestions.colResult') }}</th>
            <th scope="col">{{ t('evalQuestions.colCitation') }}</th>
            <th scope="col">{{ t('evalQuestions.colTrace') }}</th>
            <th scope="col"><span class="sr-only">{{ t('evalQuestions.colDetail') }}</span></th>
          </tr>
        </thead>
        <tbody>
          <template v-for="item in rows" :key="questionId(item.row)">
            <tr :class="{ changed: item.diff?.changed }">
              <td class="mono row-id">{{ questionId(item.row) }}</td>
              <td>{{ item.row.query ?? item.row.question }}</td>
              <td class="mono">{{ item.row.expects_evidence ? 'positive' : 'negative' }}</td>
              <td>
                <span class="pill">{{ item.row.answer_status ?? (item.row.negative_case_passed ? 'refused' : 'unknown') }}</span>
              </td>
              <td class="mono">{{ item.row.citation_trace?.length ?? 0 }}</td>
              <td>{{ item.row.trace_complete ? t('evalQuestions.traceComplete') : t('evalQuestions.traceMissing') }}</td>
              <td>
                <button
                  type="button"
                  class="detail"
                  :aria-expanded="expanded === questionId(item.row)"
                  @click="toggle(questionId(item.row))"
                >
                  {{ expanded === questionId(item.row) ? t('evalQuestions.collapse') : t('evalQuestions.expand') }}
                </button>
              </td>
            </tr>
            <tr v-if="expanded === questionId(item.row)" class="detail-row">
              <td colspan="7">
                <div class="detail-content">
                  <h3>{{ item.row.query ?? item.row.question }}</h3>
                  <p><strong>{{ t('evalQuestions.detailStatus') }}</strong>{{ item.row.answer_status ?? t('evalQuestions.unprovided') }}</p>
                  <p><strong>{{ t('evalQuestions.detailAnswer') }}</strong>{{ answerSummary(item.row) }}</p>
                  <p>
                    <strong>{{ t('evalQuestions.detailCitation') }}</strong>
                    {{ item.row.citation_trace?.map((c) => `${c.document_name ?? t('evalQuestions.unknownDoc')} · p.${c.page ?? '?'}`).join('；') || t('evalQuestions.noCitation') }}
                  </p>
                  <p>
                    <strong>{{ t('evalQuestions.detailTrace') }}</strong>
                    {{ item.row.trace_complete ? t('evalQuestions.traceReadable') : t('evalQuestions.traceIncomplete') }} · <span class="mono">{{ item.row.latency_ms ?? 0 }} ms</span>
                  </p>
                  <details>
                    <summary>{{ t('evalQuestions.rawTrace') }}</summary>
                    <pre class="mono">{{ JSON.stringify(item.row, null, 2) }}</pre>
                  </details>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.questions {
  padding: 20px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: flex-end;
}

.eyebrow {
  color: var(--color-cobalt);
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

h2 {
  margin: 4px 0 0;
  font-size: 18px;
  color: var(--color-ink);
}

.filters {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.filters button,
.detail {
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 600;
}

.filters button.active {
  color: #ffffff;
  border-color: var(--color-cobalt);
  background: var(--color-cobalt);
}

.filters button:not(.active):hover,
.detail:hover {
  color: var(--color-cobalt);
  border-color: var(--color-cobalt-border);
  background: var(--color-cobalt-soft);
}

.table-wrap {
  overflow: auto;
  margin-top: 16px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
}

table {
  width: 100%;
  border-collapse: collapse;
  min-width: 720px;
}

th,
td {
  padding: 11px 12px;
  border-bottom: 1px solid var(--color-line);
  text-align: left;
  vertical-align: top;
  font-size: 12.5px;
}

th {
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.row-id {
  font-weight: 700;
  color: var(--color-ink);
}

.pill {
  display: inline-block;
  padding: 2px 8px;
  border: 1px solid var(--color-line);
  border-radius: 999px;
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 600;
}

.changed {
  background: var(--color-amber-soft);
}

.detail-row td {
  padding: 0;
}

.detail-content {
  padding: 16px;
  background: var(--color-surface-subtle);
  border-top: 1px solid var(--color-line);
}

.detail-content h3 {
  margin: 0 0 10px;
  font-size: 14px;
  color: var(--color-ink);
}

.detail-content p {
  margin: 6px 0;
  line-height: 1.6;
  color: var(--color-ink-secondary);
}

.detail-content details {
  margin-top: 10px;
}

.detail-content summary {
  cursor: pointer;
  color: var(--color-cobalt);
  font-weight: 600;
}

.detail-content pre {
  overflow: auto;
  max-height: 300px;
  margin: 8px 0 0;
  padding: 12px;
  border: 1px solid var(--color-code-border);
  border-radius: var(--radius-control);
  background: var(--color-code-bg);
  color: var(--color-code-ink);
  font-size: 11.5px;
}

.empty-box {
  margin-top: 16px;
  padding: 18px;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface-subtle);
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 800px) {
  .section-head {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
