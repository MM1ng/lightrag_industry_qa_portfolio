<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import EvaluationComparison from '../../components/admin/EvaluationComparison.vue'
import EvaluationQuestionTable from '../../components/admin/EvaluationQuestionTable.vue'
import EvaluationSummary from '../../components/admin/EvaluationSummary.vue'
import OnlineEvaluationSummary from '../../components/admin/OnlineEvaluationSummary.vue'
import OnlineEvaluationTable from '../../components/admin/OnlineEvaluationTable.vue'
import { useEvaluation } from '../../composables/useEvaluation'
import { useOnlineEvaluation } from '../../composables/useOnlineEvaluation'
import { useI18n } from '../../i18n'

const { t } = useI18n()

const { dashboard, loading, error, kbId, load } = useEvaluation()
const online = useOnlineEvaluation()

const activeTab = shallowRef<'offline' | 'online'>('offline')
const selectedGeneration = shallowRef('')
const selectedComparison = shallowRef('')
const generations = computed(() => dashboard.value?.available_generations ?? [])

const isRefreshing = computed(() =>
  activeTab.value === 'offline' ? loading.value : online.loading.value,
)

async function refresh() {
  if (activeTab.value === 'online') {
    await online.load(false)
    return
  }
  await load(selectedGeneration.value || undefined, selectedComparison.value || undefined)
}

function switchTab(tab: 'offline' | 'online') {
  activeTab.value = tab
  if (tab === 'online' && !online.hasLoadedOnce.value && kbId.value) {
    void online.load(true)
  }
}

watch(kbId, (nextKb) => {
  if (activeTab.value === 'online' && nextKb) {
    void online.load(true)
  } else {
    online.hasLoadedOnce.value = false
  }
})
</script>

<template>
  <section class="evaluation-page">
    <header class="heading">
      <div>
        <span class="eyebrow">{{ t('adminEval.eyebrow') }}</span>
        <h1>{{ t('adminEval.title') }}</h1>
        <p v-if="activeTab === 'offline'">{{ t('adminEval.descOffline') }}</p>
        <p v-else>{{ t('adminEval.descOnline') }}</p>
      </div>
      <button type="button" class="refresh" :disabled="isRefreshing || !kbId" @click="refresh">
        {{ isRefreshing ? t('adminEval.loading') : t('adminEval.refresh') }}
      </button>
    </header>

    <div class="tab-bar" role="tablist" :aria-label="t('adminEval.tabsAria')">
      <button
        id="tab-offline"
        type="button"
        role="tab"
        class="tab-btn"
        :class="{ active: activeTab === 'offline' }"
        :aria-selected="activeTab === 'offline'"
        aria-controls="panel-offline"
        @click="switchTab('offline')"
      >
        {{ t('adminEval.tabOffline') }}
      </button>
      <button
        id="tab-online"
        type="button"
        role="tab"
        class="tab-btn"
        :class="{ active: activeTab === 'online' }"
        :aria-selected="activeTab === 'online'"
        aria-controls="panel-online"
        @click="switchTab('online')"
      >
        {{ t('adminEval.tabOnline') }}
      </button>
    </div>

    <div v-if="activeTab === 'offline'" id="panel-offline" role="tabpanel" aria-labelledby="tab-offline" class="panel-stack">
      <div v-if="error" class="state error" role="alert">
        <strong>{{ t('adminEval.offlineError') }}</strong>
        <p>{{ error }}</p>
        <button type="button" class="retry" @click="refresh">{{ t('topbar.retry') }}</button>
      </div>
      <div v-else-if="!kbId" class="state">{{ t('adminEval.selectKb') }}</div>
      <div v-else-if="loading && !dashboard" class="state">{{ t('adminEval.loadingOffline') }}</div>

      <template v-else-if="dashboard">
        <div class="toolbar">
          <label>
            <span>{{ t('adminEval.currentEval') }}</span>
            <select v-model="selectedGeneration" @change="refresh">
              <option value="">{{ t('adminEval.activeGen') }}</option>
              <option v-for="generation in generations" :key="generation.id" :value="generation.id">
                {{ generation.generation }} · {{ generation.status }}
              </option>
            </select>
          </label>
          <label>
            <span>{{ t('adminEval.compareGen') }}</span>
            <select v-model="selectedComparison" @change="refresh">
              <option value="">{{ t('adminEval.prevValidation') }}</option>
              <option v-for="generation in generations" :key="generation.id" :value="generation.id">
                {{ generation.generation }} · {{ generation.status }}
              </option>
            </select>
          </label>
          <span class="identity mono">KB · {{ dashboard.knowledge_base.name }}</span>
        </div>

        <EvaluationSummary :result="dashboard.current" />
        <EvaluationComparison
          :current="dashboard.current"
          :current-generation="dashboard.active_generation"
          :comparison-generation="dashboard.comparison_generation"
          :comparison="dashboard.comparison"
        />
        <EvaluationQuestionTable :result="dashboard.current" :comparison="dashboard.comparison" />
      </template>
    </div>

    <div v-else id="panel-online" role="tabpanel" aria-labelledby="tab-online" class="panel-stack">
      <div v-if="online.error.value" class="state error" role="alert">
        <strong>{{ t('adminEval.onlineError') }}</strong>
        <p>{{ online.error.value }}</p>
        <button type="button" class="retry" @click="refresh">{{ t('topbar.retry') }}</button>
      </div>
      <div v-else-if="!kbId" class="state">{{ t('adminEval.selectKb') }}</div>
      <template v-else>
        <p v-if="online.actionError.value" class="banner banner--error" role="alert">{{ online.actionError.value }}</p>
        <p v-else-if="online.actionNotice.value" class="banner banner--info" role="status">{{ online.actionNotice.value }}</p>

        <OnlineEvaluationSummary
          :summary="online.summary.value"
          :loading="online.loading.value"
          :batch-evaluating="online.batchEvaluating.value"
          @evaluate-batch="online.evaluateBatch"
        />
        <OnlineEvaluationTable
          :records="online.records.value"
          :total="online.total.value"
          :offset="online.offset.value"
          :limit="online.limit.value"
          :filters="online.filters.value"
          :loading="online.loading.value"
          :judge-configured="Boolean(online.summary.value?.judge_configured)"
          :evaluating-ids="online.evaluatingIds.value"
          :review-saving-ids="online.reviewSavingIds.value"
          @update-filters="online.updateFilters"
          @evaluate-one="online.evaluateOne"
          @save-review="online.saveReview"
          @page-change="online.changePage"
        />
      </template>
    </div>
  </section>
</template>

<style scoped>
.evaluation-page,
.panel-stack {
  display: grid;
  gap: 14px;
}

/* Segmented control：外框 + 选中项微亮底色 */
.tab-bar {
  display: inline-flex;
  gap: 2px;
  padding: 2px;
  width: fit-content;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.tab-btn {
  min-height: 26px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--color-muted);
  font-size: 12.5px;
  font-weight: 500;
  transition: background-color 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}

.tab-btn:hover:not(.active) {
  color: var(--color-ink-secondary);
  background: var(--color-hover-row);
}

.tab-btn.active {
  border-color: var(--color-line-strong);
  background: var(--color-surface-muted);
  color: var(--color-ink);
  box-shadow: var(--color-inner-highlight);
}

/* 提示横幅：细边框 + 状态圆点 */
.banner {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  padding: 9px 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  font-size: 12.5px;
}

.banner::before {
  content: '';
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.banner--info {
  background: var(--color-surface);
  color: var(--color-ink-secondary);
}

.banner--info::before {
  background: var(--color-brand);
}

.banner--error {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.banner--error::before {
  background: var(--color-danger);
}

/* 过滤工具栏 */
.toolbar {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border: 1px solid var(--color-line-strong);
}

.toolbar label {
  display: grid;
  gap: 4px;
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.02em;
}

.toolbar select {
  min-height: 30px;
  min-width: 220px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
  font-family: var(--font-mono);
  font-size: 12px;
}

.toolbar select:hover {
  border-color: var(--color-line-hover);
}

.toolbar select:focus {
  outline: none;
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.identity {
  margin-left: auto;
  align-self: center;
  padding: 0 8px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  color: var(--color-muted);
  font-size: 11px;
}

.error strong {
  font-size: 13px;
  font-weight: 600;
}

.error p {
  margin: 6px 0 12px;
}

@media (max-width: 720px) {
  .identity {
    margin-left: 0;
  }

  .toolbar select {
    min-width: 180px;
    width: 100%;
  }
}
</style>
