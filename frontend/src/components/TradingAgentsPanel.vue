<script setup>
import { computed } from 'vue'
import dayjs from 'dayjs'
import { TeamOutlined } from '@ant-design/icons-vue'

const props = defineProps({
  run: { type: Object, required: true },
  options: { type: Object, default: () => ({}) },
  submitting: Boolean,
  disabled: Boolean,
})
const emit = defineEmits(['analyze', 'evidence'])
const analysis = computed(() => props.run.tradingagents)
const report = computed(() => analysis.value?.result)
const pending = computed(() => ['queued', 'running'].includes(analysis.value?.status))
const labels = { queued: '等待运行', running: '多智能体分析中', completed: '报告已保存', failed: '分析失败', interrupted: '任务已中断' }
const ratings = { Buy: '买入观点', Overweight: '增持观点', Hold: '持有 / 观望观点', Underweight: '减持观点', Sell: '卖出观点' }
const decision = computed(() => report.value?.sections.find((section) => section.key === 'final_decision'))
const sections = computed(() => (report.value?.sections || []).filter((section) => section.key !== 'final_decision'))
const evidence = computed(() => (report.value?.source_ids || []).map((identity) => props.run.materials.find((material) => material.id === identity)).filter(Boolean))
const action = computed(() => pending.value ? '正在后台运行' : ['failed', 'interrupted'].includes(analysis.value?.status) ? '手动重试 TradingAgents' : analysis.value?.status === 'completed' ? '检查并更新研究' : '运行 TradingAgents')
const formatTime = (value) => value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'
</script>

<template>
  <section class="agents-panel" aria-label="TradingAgents 多智能体研究">
    <div class="agents-heading">
      <div><h2><TeamOutlined aria-hidden="true" />TradingAgents</h2><p>技术 · 资讯 · 舆情 · 基本面 → 多空辩论 → 风险评估</p></div>
      <a-button type="primary" :loading="submitting || pending" :disabled="disabled || !options.available || !run.item_count || ['queued', 'running'].includes(run.status) || pending" @click="emit('analyze')">{{ action }}</a-button>
    </div>
    <p class="agents-budget">仅手动运行 · {{ options.provider || '本地配置平台' }} · {{ options.model || '未配置模型' }} · 最多 {{ options.max_model_calls || 24 }} 次模型请求，每次最多 {{ (options.max_output_tokens || 2048).toLocaleString() }} 输出 tokens</p>
    <p class="agents-note">{{ options.note || '请安装隔离组件并重启后端。' }} 此研究不与交易、指标信号或止损自动联动。</p>
    <div v-if="analysis" class="agents-meta">
      <span class="agents-status" :class="analysis.status">{{ labels[analysis.status] }}</span>
      <span>v{{ analysis.version }} · {{ analysis.model }} · {{ analysis.api }}</span>
      <span>{{ analysis.model_calls }} 次请求 · {{ analysis.input_material_count }} 条材料 · {{ analysis.bar_count }} 根日线</span>
      <span v-if="analysis.latest_bar_date">行情截至 {{ analysis.latest_bar_date }}</span>
      <span v-if="analysis.usage?.total_tokens != null">已返回调用合计 {{ analysis.usage.total_tokens.toLocaleString() }} tokens（非完整账单）</span>
      <span v-if="analysis.result_at">保存于 {{ formatTime(analysis.result_at) }}</span>
    </div>
    <p v-if="analysis?.message" class="agents-note">{{ analysis.message }}</p>
    <template v-if="report">
      <p v-if="analysis.status !== 'completed'" class="agents-retained">下方为上次保存的报告（{{ analysis.result_model || analysis.model }}）；本次尚未生成新的有效结果。</p>
      <article class="agents-decision">
        <div><strong>{{ ratings[report.rating] || '结论待人工核查' }}</strong><span>研究日期 {{ report.analysis_date }} · 非交易指令</span></div>
        <p v-if="decision" class="agents-content">{{ decision.content }}</p>
      </article>
      <div class="agents-sections">
        <details v-for="section in sections" :key="section.key">
          <summary>{{ section.title }}</summary>
          <p class="agents-content">{{ section.content }}</p>
        </details>
      </div>
      <div v-if="evidence.length" class="agents-evidence"><h3>本次输入材料</h3><div><button v-for="material in evidence" :key="material.id" type="button" :title="material.title" @click="emit('evidence', material)">{{ material.source }} · {{ material.title }}</button></div></div>
      <div class="agents-limitations"><h3>使用边界</h3><ul><li v-for="(note, index) in report.limitations" :key="index">{{ note }}</li></ul></div>
    </template>
    <p v-else-if="!analysis" class="agents-note">先保存该标的的资讯和历史日线，再手动确认多轮模型额度。刷新与查看历史不会调用模型。</p>
  </section>
</template>

<style scoped>
.agents-panel { margin: 16px 0 24px; padding: 20px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); color: var(--text); min-width: 0; }
.agents-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.agents-heading h2 { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 18px; }
.agents-heading p { color: var(--muted); font-size: 12px; margin: 8px 0 0; line-height: 1.8; }
.agents-budget, .agents-note { margin: 12px 0; color: var(--muted); font-size: 12px; line-height: 1.8; overflow-wrap: anywhere; }
.agents-budget { padding: 10px 12px; border-radius: 6px; background: var(--chip); }
.agents-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-top: 14px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.agents-status { padding: 4px 8px; border-radius: 5px; background: var(--chip); }
.agents-status.completed { color: var(--green); }
.agents-status.failed, .agents-retained { color: var(--orange); }
.agents-status.running, .agents-status.queued { color: var(--blue); }
.agents-retained { font-size: 12px; line-height: 1.8; }
.agents-decision { margin: 18px 0; padding: 16px; border-radius: 8px; background: var(--chip); }
.agents-decision > div { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 16px; }
.agents-decision span { color: var(--muted); font-size: 12px; }
.agents-content { margin: 12px 0 0; line-height: 1.9; font-size: 13px; overflow-wrap: anywhere; white-space: pre-wrap; }
.agents-sections { display: grid; gap: 10px; }
.agents-sections details { padding: 12px 14px; border: 1px solid var(--border); border-radius: 7px; min-width: 0; }
.agents-sections summary { cursor: pointer; font-size: 13px; font-weight: 600; }
.agents-evidence, .agents-limitations { margin-top: 18px; }
.agents-evidence h3, .agents-limitations h3 { margin: 0 0 10px; font-size: 13px; }
.agents-evidence > div { display: flex; flex-wrap: wrap; gap: 8px; }
.agents-evidence button { max-width: 100%; padding: 5px 8px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel); color: var(--blue); font-size: 12px; cursor: pointer; text-align: left; overflow-wrap: anywhere; }
.agents-limitations ul { margin: 0; padding-left: 20px; color: var(--muted); font-size: 12px; line-height: 1.9; }
@media (max-width: 640px) {
  .agents-panel { padding: 14px; }
  .agents-heading { align-items: stretch; flex-direction: column; gap: 12px; }
  .agents-heading :deep(.ant-btn) { width: 100%; white-space: normal; height: auto; min-height: 34px; }
  .agents-decision { padding: 12px; }
}
</style>
