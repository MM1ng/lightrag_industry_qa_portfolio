<script setup lang="ts">
import { computed } from 'vue'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'

const emit = defineEmits<{ submit: [question: string] }>()
const session = useSessionStore()
const { isEnglish } = useI18n()

const activeKbName = computed(() => {
  const matched = session.knowledgeBases.find((kb) => kb.id === session.activeKnowledgeBaseId)
  return matched?.name ?? ''
})

const pumpGroups = {
  zh: [
    { title: '启动与停机', code: 'START / STOP', questions: ['离心泵启动前需要检查哪些项目？', '离心泵正常停机的操作步骤是什么？'] },
    { title: '故障排查', code: 'FAULT FINDING', questions: ['离心泵运行中振动突然增大怎么排查？', '离心泵不上液或流量不足有哪些原因？'] },
    { title: '维修安全', code: 'MAINTENANCE SAFETY', questions: ['离心泵检修前如何执行断电和泄压？', '拆卸泵体前有哪些安全注意事项？'] },
  ],
  en: [
    { title: 'Start & Stop', code: 'START / STOP', questions: ['What items must be inspected before starting the centrifugal pump?', 'What are the normal shutdown steps for the centrifugal pump?'] },
    { title: 'Troubleshooting', code: 'FAULT FINDING', questions: ['How to troubleshoot sudden high vibration during pump operation?', 'What causes a centrifugal pump to fail to prime or deliver low flow?'] },
    { title: 'Maintenance Safety', code: 'MAINTENANCE SAFETY', questions: ['How to lock out power and depressurize before pump maintenance?', 'What safety precautions apply before disassembling the pump casing?'] },
  ],
}

const xfusionGroups = {
  zh: [
    {
      title: '规格与选型',
      code: 'SPEC & CONFIG',
      questions: [
        'FusionServer 2288H V7 与 5288 V7 在存储扩展和定位上有什么区别？',
        'FusionServer G8600 V7 支持哪些 GPU 型号与供电规格？',
      ],
    },
    {
      title: '液冷与融合',
      code: 'LIQUID & HCI',
      questions: [
        '液冷方案对数据中心散热和可靠性有哪些设计要求？',
        'FusionOne HCI 超融合架构包含哪些核心组件？',
      ],
    },
    {
      title: '管理与运维',
      code: 'MANAGEMENT',
      questions: [
        'iBMC 智能管理系统提供哪些带外管理与故障诊断功能？',
        'FusionDirector 如何实现集群级服务器智能运维？',
      ],
    },
  ],
  en: [
    {
      title: 'Specs & Sizing',
      code: 'SPEC & CONFIG',
      questions: [
        'What are the storage expansion and positioning differences between FusionServer 2288H V7 and 5288 V7?',
        'Which GPU models and power supply specs does FusionServer G8600 V7 support?',
      ],
    },
    {
      title: 'Liquid Cooling & HCI',
      code: 'LIQUID & HCI',
      questions: [
        'What thermal and reliability design requirements apply to cold-plate liquid cooling servers?',
        'What core components make up the FusionOne HCI architecture?',
      ],
    },
    {
      title: 'Management & Ops',
      code: 'MANAGEMENT',
      questions: [
        'What out-of-band management and fault diagnosis capabilities does iBMC provide?',
        'How does FusionDirector enable intelligent cluster-level server operations?',
      ],
    },
  ],
}

const genericGroups = {
  zh: [
    { title: '核心规格', code: 'SPECIFICATIONS', questions: ['当前知识库涵盖的主要产品型号与关键规格参数有哪些？', '不同型号在供电、散热和适用环境上有什么差异？'] },
    { title: '架构与部署', code: 'ARCHITECTURE', questions: ['产品的系统架构包含哪些核心模块与组件？', '部署或安装时有哪些前置条件与操作注意事项？'] },
    { title: '运维与安全', code: 'OPERATIONS', questions: ['日常巡检与故障排查支持哪些监控或诊断能力？', '系统在安全防护、冗余或可靠性方面有哪些设计？'] },
  ],
  en: [
    { title: 'Core Specs', code: 'SPECIFICATIONS', questions: ['Which product models and key specs are covered in this knowledge base?', 'How do models compare in power, cooling, and operating environment?'] },
    { title: 'Architecture & Setup', code: 'ARCHITECTURE', questions: ['What core modules and components make up the product architecture?', 'What prerequisites and precautions apply during deployment or installation?'] },
    { title: 'Ops & Reliability', code: 'OPERATIONS', questions: ['What monitoring and diagnostic features support routine inspection?', 'What security, redundancy, and reliability safeguards are built in?'] },
  ],
}

const groups = computed(() => {
  const name = activeKbName.value
  const lang = isEnglish.value ? 'en' : 'zh'
  if (/(超聚变|xfusion|fusion|服务器|算力|白皮书)/i.test(name)) return xfusionGroups[lang]
  if (!name || name === 'KB' || /(泵|pump|2196|desmi|summit)/i.test(name)) return pumpGroups[lang]
  return genericGroups[lang]
})
</script>

<template>
  <div class="prompt-groups">
    <section v-for="group in groups" :key="group.title" class="prompt-group">
      <div class="group-heading">
        <span class="group-badge" aria-hidden="true" />
        <div>
          <span class="group-code mono">{{ group.code }}</span>
          <h3>{{ group.title }}</h3>
        </div>
      </div>
      <div class="group-list">
        <button
          v-for="question in group.questions"
          :key="question"
          type="button"
          class="prompt"
          @click="emit('submit', question)"
        >
          <span>{{ question }}</span>
          <b aria-hidden="true">↗</b>
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.prompt-groups {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  align-items: stretch;
  gap: 12px;
}

.prompt-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  min-width: 0;
  padding: 15px;
  border: 1px solid var(--color-line);
  border-radius: 14px;
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.group-heading {
  display: flex;
  align-items: center;
  gap: 9px;
}

.group-badge {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-brand-soft);
}

.prompt-group:nth-child(2) .group-badge {
  background: var(--color-amber);
  box-shadow: 0 0 0 3px var(--color-amber-soft);
}

.prompt-group:nth-child(3) .group-badge {
  background: var(--color-success);
  box-shadow: 0 0 0 3px var(--color-success-soft);
}

.group-code {
  display: block;
  color: var(--color-muted);
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

h3 {
  margin: 1px 0 0;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--color-ink);
}

.group-list {
  display: grid;
  flex: 1;
  grid-auto-rows: 1fr;
  gap: 7px;
}

.prompt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 38px;
  padding: 7px 10px;
  border: 1px solid var(--color-line);
  border-radius: 10px;
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  text-align: left;
  font-size: 12.5px;
  line-height: 1.45;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.prompt:hover {
  border-color: var(--color-brand-border);
  color: var(--color-brand);
  background: var(--color-brand-soft);
}

.prompt b {
  flex: none;
  color: var(--color-muted);
  font-size: 13.5px;
  font-weight: 500;
  transition: transform 0.15s ease, color 0.15s ease;
}

.prompt:hover b {
  color: var(--color-brand);
  transform: translate(2px, -2px);
}

@media (max-width: 820px) {
  .prompt-groups {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
