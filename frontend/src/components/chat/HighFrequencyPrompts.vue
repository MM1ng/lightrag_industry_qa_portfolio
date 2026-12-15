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
        'FusionServer 2288H V7 最多支持几张双宽 GPU 卡？',
        'FusionServer 2288H V7 与 5288 V7 的硬盘配置有什么区别？',
      ],
    },
    {
      title: '液冷与融合',
      code: 'LIQUID & HCI',
      questions: [
        'CH121L V5 液冷计算节点采用什么散热方式？',
        'FusionOne Compute 虚拟化解决方案有哪些核心特点？',
      ],
    },
    {
      title: '管理与运维',
      code: 'MANAGEMENT',
      questions: [
        'iBMC 支持哪些带外管理接口与协议？',
        'FusionDirector 提供哪些智能运维功能？',
      ],
    },
  ],
  en: [
    {
      title: 'Specs & Sizing',
      code: 'SPEC & CONFIG',
      questions: [
        'What is the maximum number of dual-width GPU cards supported by FusionServer 2288H V7?',
        'How do the drive configurations of FusionServer 2288H V7 and 5288 V7 differ?',
      ],
    },
    {
      title: 'Liquid Cooling & HCI',
      code: 'LIQUID & HCI',
      questions: [
        'What cooling method does the CH121L V5 liquid-cooled compute node use?',
        'What are the core features of the FusionOne Compute virtualization solution?',
      ],
    },
    {
      title: 'Management & Ops',
      code: 'MANAGEMENT',
      questions: [
        'Which out-of-band management interfaces and protocols does iBMC support?',
        'What intelligent O&M functions does FusionDirector provide?',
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
  if (isXfusionKb(name)) return xfusionGroups[lang]
  if (!name || name === 'KB' || /(泵|pump|2196|desmi|summit)/i.test(name)) return pumpGroups[lang]
  return genericGroups[lang]
})

function isXfusionKb(name: string) {
  return /(超聚变|xfusion|fusion|服务器|算力|白皮书)/i.test(name)
}

// 拒答演示：知识库中不存在的型号，用于展示“证据不足主动拒答”
const refusalDemo = computed(() => {
  if (!isXfusionKb(activeKbName.value)) return ''
  return isEnglish.value
    ? 'What is the maximum system power of FusionServer X9900 V8?'
    : 'FusionServer X9900 V8 的最大整机功耗是多少？'
})
</script>

<template>
  <div class="prompts-root">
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
  <button v-if="refusalDemo" type="button" class="prompt-demo" @click="emit('submit', refusalDemo)">
    <span class="prompt-demo-tag mono">{{ isEnglish ? 'TRY A REFUSAL' : '试试拒答' }}</span>
    <span class="prompt-demo-text">{{ refusalDemo }}</span>
    <span class="prompt-demo-note">{{ isEnglish ? 'model not in the library' : '库中无此型号' }}</span>
  </button>
  </div>
</template>

<style scoped>
/* Linear 特性网格：一个外框，内部以发丝线分栏 */
.prompt-groups {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  overflow: hidden;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-card);
  background: color-mix(in srgb, var(--color-surface) 70%, transparent);
  box-shadow: var(--color-inner-highlight);
}

.prompt-group {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 14px 10px 10px;
  transition: background-color 0.18s ease;
}

.prompt-group + .prompt-group {
  border-left: 1px solid var(--color-line);
}

.prompt-group::before {
  content: '';
  position: absolute;
  inset: 0 0 auto 0;
  height: 1px;
  background: linear-gradient(90deg, transparent, var(--group-accent, var(--color-brand)), transparent);
  opacity: 0;
  transition: opacity 0.2s ease;
}

.prompt-group:hover {
  background: var(--color-hover-row);
}

.prompt-group:hover::before {
  opacity: 0.9;
}

.prompt-group:nth-child(2) {
  --group-accent: var(--color-amber);
}

.prompt-group:nth-child(3) {
  --group-accent: var(--color-success);
}

.group-heading {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 0 6px 6px;
}

.group-badge {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--group-accent, var(--color-brand));
  box-shadow: 0 0 8px var(--group-accent, var(--color-brand));
}

.group-code {
  display: block;
  color: var(--color-subtle);
  font-size: 9.5px;
  font-weight: 500;
  letter-spacing: 0.12em;
}

h3 {
  margin: 1px 0 0;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

.group-list {
  display: grid;
  flex: 1;
  grid-auto-rows: 1fr;
  gap: 2px;
}

.prompt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  min-height: 40px;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: transparent;
  text-align: left;
  font-size: 12.5px;
  line-height: 1.5;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.prompt:hover {
  border-color: var(--color-line);
  color: var(--color-ink);
  background: var(--color-surface-subtle);
}

.prompt b {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 5px;
  color: var(--color-subtle);
  font-size: 11px;
  font-weight: 400;
  transition: transform 0.14s ease, color 0.14s ease, background-color 0.14s ease;
}

.prompt:hover b {
  color: var(--color-cta-ink);
  background: var(--color-cta-bg);
}

/* 拒答演示入口：细线外框，强调“无据拒答”这一卖点 */
.prompt-demo {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 38px;
  margin-top: 8px;
  padding: 0 12px;
  border: 1px dashed var(--color-line-strong);
  border-radius: var(--radius-panel);
  color: var(--color-muted);
  background: transparent;
  text-align: left;
  font-size: 12.5px;
  transition: border-color 0.14s ease, color 0.14s ease, background-color 0.14s ease;
}

.prompt-demo:hover {
  border-color: var(--color-amber-border);
  color: var(--color-ink);
  background: var(--color-amber-soft);
}

.prompt-demo-tag {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--color-amber-border);
  border-radius: 4px;
  color: var(--color-amber);
  font-size: 10px;
  letter-spacing: 0.06em;
}

.prompt-demo-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.prompt-demo-note {
  flex: none;
  color: var(--color-subtle);
  font-size: 11.5px;
}

@media (max-width: 820px) {
  .prompt-groups {
    grid-template-columns: minmax(0, 1fr);
  }

  .prompt-group + .prompt-group {
    border-left: 0;
    border-top: 1px solid var(--color-line);
  }
}
</style>
