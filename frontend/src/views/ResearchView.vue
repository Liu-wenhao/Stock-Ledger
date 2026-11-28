<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import dayjs from 'dayjs'
import { message, Modal } from 'ant-design-vue'
import { FileSearchOutlined, ReloadOutlined, RobotOutlined } from '@ant-design/icons-vue'
import { analyzeResearch, analyzeTradingAgents, fetchResearchOptions, fetchResearchRun, fetchResearchRuns, startResearch } from '@/api/research'
import TradingAgentsPanel from '@/components/TradingAgentsPanel.vue'
import { tickerOf } from '@/utils/format'

const options = ref({ symbols: [], sources: [] })
const symbol = ref()
const days = ref(30)
const keywords = ref('')
const sources = ref([])
const history = ref([])
const currentRun = ref(null)
const category = ref('news')
const loading = ref(true)
const historyLoading = ref(false)
const submitting = ref(false)
const refreshing = ref(false)
const analyzeAfterCollection = ref(false)
const analysisSubmitting = ref(false)
const tradingSubmitting = ref(false)
const researchMode = ref('ai')
const confirming = ref(false)
const error = ref('')
const pollPaused = ref(false)
const statusLabels = { queued: '等待采集', running: '采集中', completed: '已完成', partial: '部分完成', failed: '采集失败', interrupted: '已中断' }
const groups = [{ key: 'news', label: '资讯' }, { key: 'social', label: '舆情' }, { key: 'company', label: '公司资料' }]
const running = computed(() => ['queued', 'running'].includes(currentRun.value?.status))
const analysis = computed(() => currentRun.value?.analysis)
const report = computed(() => analysis.value?.result)
const analyzing = computed(() => ['waiting', 'queued', 'running'].includes(analysis.value?.status))
const tradingPending = computed(() => ['queued', 'running'].includes(currentRun.value?.tradingagents?.status))
const pending = computed(() => running.value || analyzing.value || tradingPending.value)
const busySubmitting = computed(() => analysisSubmitting.value || tradingSubmitting.value)
const aiConfigured = computed(() => Boolean(options.value.ai?.configured))
const analysisStatusLabels = { waiting: '等待采集完成', queued: '等待分析', running: 'AI 分析中', completed: '分析已保存', failed: '分析失败', interrupted: '分析已中断', skipped: '未调用模型' }
const sentimentLabels = { positive: '材料偏正面', negative: '材料偏负面', mixed: '正负因素并存', neutral: '材料中性', insufficient: '证据不足' }
const confidenceLabels = { low: '低', medium: '中', high: '高' }
const basisLabels = { reported: '来源陈述', opinion: '舆情观点', inference: 'AI 推断', gap: '资料缺口' }
const analysisGroups = [{ key: 'event', label: '关键事件' }, { key: 'positive', label: '正面因素' }, { key: 'negative', label: '负面因素' }, { key: 'risk', label: '主要风险' }, { key: 'social', label: '舆情解读' }, { key: 'verify', label: '待核实事项' }]
const materials = computed(() => (currentRun.value?.materials || []).filter((item) => item.category === category.value))
const activeSource = computed(() => currentRun.value?.source_results?.find((item) => item.key === category.value))
const selectedSymbol = computed(() => options.value.symbols.find((item) => item.symbol === symbol.value))
const symbolOptions = computed(() => options.value.symbols.map((item) => ({ value: item.symbol, label: `${item.name || tickerOf(item.symbol)} · ${item.symbol}${item.closed ? ' · 已清仓' : ''}` })))
const historyOptions = computed(() => history.value.map((item) => ({ value: item.id, label: `${formatTime(item.created_at)} · ${statusLabels[item.status]} · ${item.item_count} 条` })))
let active = true
let version = 0
let pollAttempts = 0
let pollTimer
let confirmDialog

function formatTime(value) {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'
}

function publication(item) {
  if (item.category === 'company') return '公开页面快照'
  if (!item.published_at) return '发布日期待核实'
  return item.date_precision === 'date' ? `${item.published_at.slice(0, 10)}（仅日期）` : formatTime(item.published_at)
}

function count(key) {
  return (currentRun.value?.materials || []).filter((item) => item.category === key).length
}

function findings(key) {
  return (report.value?.findings || []).filter((item) => item.category === key)
}

function evidence(ids) {
  return (ids || []).map((id) => {
    const index = (currentRun.value?.materials || []).findIndex((item) => item.id === id)
    return index < 0 ? null : { ...currentRun.value.materials[index], number: index + 1 }
  }).filter(Boolean)
}

async function showEvidence(item) {
  category.value = item.category
  await nextTick()
  document.getElementById(`research-material-${item.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function confirmAI(action, submit, content) {
  confirming.value = true
  confirmDialog = Modal.confirm({
    title: action,
    content: content || `将使用 ${options.value.ai?.provider || '已配置平台'} 的 ${options.value.ai?.model || '模型'} 分析已采集公开材料，会消耗平台额度。不发送持仓金额、交易记录或登录信息；失败不自动重试。`,
    okText: action,
    cancelText: '取消',
    async onOk() {
      try { await submit() } finally { confirming.value = false; confirmDialog = undefined }
    },
    onCancel() { confirming.value = false; confirmDialog = undefined },
  })
}

function stopPolling() {
  window.clearTimeout(pollTimer)
  pollTimer = undefined
}

function acceptRun(data) {
  currentRun.value = data
  if (!data.sources.includes(category.value)) category.value = data.sources[0] || 'news'
  history.value = [data, ...history.value.filter((item) => item.id !== data.id)].sort((left, right) => right.created_at.localeCompare(left.created_at)).slice(0, 20)
}

function schedulePoll() {
  stopPolling()
  if (!active || !pending.value) return
  const limit = tradingPending.value ? Math.ceil((options.value.tradingagents?.timeout_seconds || 900) / 2.5) + 24 : 192
  if (pollAttempts >= limit) {
    pollPaused.value = true
    return
  }
  pollTimer = window.setTimeout(async () => {
    if (!active || !pending.value) return
    if (document.visibilityState === 'hidden') {
      schedulePoll()
      return
    }
    const snapshot = version
    const runId = currentRun.value.id
    pollAttempts += 1
    try {
      const data = await fetchResearchRun(runId)
      if (!active || snapshot !== version) return
      acceptRun(data)
      schedulePoll()
    } catch {
      if (active && snapshot === version) pollPaused.value = true
    }
  }, 2500)
}

async function loadHistory() {
  const snapshot = ++version
  stopPolling()
  history.value = []
  currentRun.value = null
  refreshing.value = false
  pollPaused.value = false
  pollAttempts = 0
  error.value = ''
  if (!symbol.value) return
  historyLoading.value = true
  try {
    const records = await fetchResearchRuns(symbol.value)
    if (!active || snapshot !== version) return
    history.value = records
    if (records.length) {
      const data = await fetchResearchRun(records[0].id)
      if (!active || snapshot !== version) return
      acceptRun(data)
      schedulePoll()
    }
  } catch {
    if (active && snapshot === version) error.value = '读取本地研究记录失败，请重新选择股票或刷新页面。'
  } finally {
    if (active && snapshot === version) historyLoading.value = false
  }
}

async function selectRun(runId) {
  const snapshot = ++version
  stopPolling()
  historyLoading.value = false
  pollAttempts = 0
  pollPaused.value = false
  refreshing.value = true
  error.value = ''
  try {
    const data = await fetchResearchRun(runId)
    if (!active || snapshot !== version) return
    acceptRun(data)
    schedulePoll()
  } catch {
    if (active && snapshot === version) error.value = '读取状态失败；本地已保存材料不会删除，请手动重试。'
  } finally {
    if (active && snapshot === version) refreshing.value = false
  }
}

function collect() {
  if (!symbol.value || !sources.value.length || submitting.value || confirming.value || busySubmitting.value || running.value || loading.value || historyLoading.value) return
  if (analyzeAfterCollection.value && aiConfigured.value) confirmAI('开始采集并分析', () => submitCollection(true))
  else submitCollection(false)
}

async function submitCollection(withAnalysis) {
  if (!active) return
  const snapshot = ++version
  stopPolling()
  submitting.value = true
  error.value = ''
  pollAttempts = 0
  pollPaused.value = false
  try {
    const data = await startResearch({ symbol: symbol.value, days: days.value, keywords: keywords.value.trim(), sources: sources.value, analyze: withAnalysis })
    if (!active || snapshot !== version) return
    acceptRun(data)
    message.info(data.reused ? '同样条件的任务已复用，不重复提交。' : withAnalysis ? '采集已提交；材料保存后在后台调用 AI 分析。' : '手动采集已提交；仅收集材料，不调用 AI 模型。')
    schedulePoll()
  } catch {
    if (active && snapshot === version) error.value = '未能提交采集任务；已有材料保留，请查看接口提示后重试。'
  } finally {
    if (active && snapshot === version) submitting.value = false
  }
}

function analyze() {
  if (!currentRun.value?.item_count || !aiConfigured.value || running.value || analyzing.value || tradingPending.value || busySubmitting.value || confirming.value || refreshing.value || historyLoading.value) return
  const runId = currentRun.value.id
  confirmAI(analysis.value?.status === 'failed' || analysis.value?.status === 'interrupted' ? '重试 AI 分析' : '开始 AI 分析', async () => {
    if (!active || currentRun.value?.id !== runId) return
    const snapshot = ++version
    stopPolling()
    analysisSubmitting.value = true
    pollAttempts = 0
    pollPaused.value = false
    error.value = ''
    try {
      const data = await analyzeResearch(runId)
      if (!active || snapshot !== version) return
      acceptRun(data)
      message.info(data.reused ? '已有分析任务或保存结果，未重复调用模型。' : 'AI 分析已提交，结果会保存在本地。')
      schedulePoll()
    } catch {
      if (active && snapshot === version) error.value = '未能提交 AI 分析；已有材料和分析结果保留，请检查模型配置或接口提示。'
    } finally {
      if (active && snapshot === version) analysisSubmitting.value = false
    }
  })
}

function runTradingAgents() {
  if (!currentRun.value?.item_count || !options.value.tradingagents?.available || pending.value || busySubmitting.value || confirming.value || refreshing.value || historyLoading.value) return
  const runId = currentRun.value.id
  const config = options.value.tradingagents
  confirmAI('确认运行 TradingAgents', async () => {
    if (!active || currentRun.value?.id !== runId) return
    const snapshot = ++version
    stopPolling()
    tradingSubmitting.value = true
    pollAttempts = 0
    pollPaused.value = false
    error.value = ''
    try {
      const data = await analyzeTradingAgents(runId)
      if (!active || snapshot !== version) return
      acceptRun(data)
      message.info(data.reused ? '复用已有任务或同一输入的报告，未重复调用模型。' : 'TradingAgents 已提交到后台，可继续浏览，结果会保存到本地。')
      schedulePoll()
    } catch {
      if (active && snapshot === version) error.value = '未能提交 TradingAgents；请检查本地已收盘日线、模型或隔离安装。已有材料和报告保留。'
    } finally {
      if (active && snapshot === version) tradingSubmitting.value = false
    }
  }, `将使用 ${config.provider} 的 ${config.model} 多轮分析已保存公开材料和历史日线，最多 ${config.max_model_calls} 次模型请求，每次最多 ${config.max_output_tokens} 输出 tokens，可能比普通资讯分析消耗更多额度。不发送持仓金额、交易记录或登录信息；不自动交易、额外采集或历史反思。失败不自动重试，已发送请求仍可能计费。`)
}

watch(symbol, loadHistory)

onMounted(async () => {
  try {
    const data = await fetchResearchOptions()
    if (!active) return
    options.value = data
    analyzeAfterCollection.value = Boolean(data.ai?.configured)
    sources.value = data.sources.filter((item) => item.available).map((item) => item.key)
    symbol.value = data.symbols[0]?.symbol
  } catch {
    if (active) error.value = '研究菜单暂不可用，请检查后端接口。'
  } finally {
    if (active) loading.value = false
  }
})

onUnmounted(() => {
  active = false
  version += 1
  stopPolling()
  confirmDialog?.destroy()
})
</script>

<template>
  <section class="research-page">
    <header class="research-heading">
      <div>
        <h1>资讯研究</h1>
        <p>手动采集公开材料，按需使用 AI 分析关键事件、影响与风险，保留出处供你复核。</p>
      </div>
      <span class="research-badge">{{ aiConfigured ? 'AI 分析已配置' : '材料采集不耗模型额度' }}</span>
    </header>

    <div class="research-notice">打开页面、切换股票、查看历史和刷新状态只读数据库。只有手动采集访问资讯来源；AI 分析需明确确认，会消耗已配置平台额度，结果保存后不会因刷新重复调用。原有行情与钉钉提醒不受影响。</div>
    <a-alert v-if="error" type="error" show-icon :message="error" class="research-alert" />

    <a-spin :spinning="loading">
      <div class="research-form">
        <div class="research-inputs">
          <label class="research-stock">
            <span>研究标的 <small>持仓 / 已清仓</small></span>
            <a-select v-model:value="symbol" show-search :options="symbolOptions" option-filter-prop="label" placeholder="选择当前市场的股票或 ETF" :disabled="submitting || confirming || busySubmitting" aria-label="研究标的" />
          </label>
          <label class="research-period">
            <span>资讯区间</span>
            <a-select v-model:value="days" :options="[{ value: 7, label: '近 7 天' }, { value: 30, label: '近 30 天' }]" aria-label="资讯区间" />
          </label>
          <label class="research-keywords">
            <span>补充关键词 <small>选填</small></span>
            <a-input v-model:value="keywords" :maxlength="120" placeholder="例如：财报、分红、风险事件" aria-label="补充关键词" @press-enter="collect" />
          </label>
        </div>
        <fieldset class="research-sources">
          <legend>材料来源</legend>
          <label v-for="source in options.sources" :key="source.key" class="research-source" :class="{ selected: sources.includes(source.key), unavailable: !source.available }">
            <input v-model="sources" type="checkbox" :value="source.key" :disabled="!source.available" />
            <div>
              <div class="research-source-title">{{ source.label }} <small>{{ source.available ? '已安装' : '未安装' }}</small></div>
              <span class="research-tool">{{ source.tool }}</span>
              <p>{{ source.note }}</p>
            </div>
          </label>
        </fieldset>
        <div class="research-ai-settings">
          <a-checkbox v-model:checked="analyzeAfterCollection" :disabled="!aiConfigured || confirming || submitting">采集后自动 AI 分析（消耗模型额度）</a-checkbox>
          <span v-if="aiConfigured">{{ options.ai.provider }} · {{ options.ai.model }}</span>
          <p v-else>{{ options.ai?.note || 'AI 未配置，仍可只采集材料。请在本地运行 python scripts/setup_research_ai.py 配置密钥，并重启后端。' }}</p>
        </div>
        <div class="research-actions">
          <a-button type="primary" :loading="submitting" :disabled="!symbol || !sources.length || running || historyLoading || confirming || busySubmitting" @click="collect">
            <template #icon><FileSearchOutlined aria-hidden="true" /></template>
            {{ running ? '当前记录正在采集' : analyzeAfterCollection && aiConfigured ? '采集并 AI 分析' : '开始手动采集' }}
          </a-button>
          <span>仅采集选中来源；可关闭 AI，仅收集材料。失败不自动重试，不自动下单。</span>
        </div>
        <p v-if="!loading && !options.symbols.length" class="research-empty-scope">当前市场没有持仓或已清仓标的，请先在交易页添加记录。</p>
        <p v-if="!loading && options.sources.length && !sources.length" class="research-empty-scope">请选择至少一个已安装的来源。缺少组件时，可按项目文档隔离安装，不需要填写密钥。</p>
      </div>
    </a-spin>

    <a-spin :spinning="historyLoading">
      <section class="research-results">
        <div class="research-result-toolbar">
          <h2>已保存材料</h2>
          <div v-if="history.length" class="research-history">
            <a-select :value="currentRun?.id" :options="historyOptions" :disabled="confirming || submitting || busySubmitting" aria-label="已保存研究记录" @change="selectRun" />
            <a-button :loading="refreshing" :disabled="!currentRun || confirming || submitting || busySubmitting" @click="selectRun(currentRun.id)">
              <template #icon><ReloadOutlined aria-hidden="true" /></template>刷新状态
            </a-button>
          </div>
        </div>
        <template v-if="currentRun">
          <div class="research-run-info">
            <span class="research-run-status" :class="currentRun.status"><a-spin v-if="running" size="small" />{{ statusLabels[currentRun.status] }}</span>
            <span>{{ currentRun.name || currentRun.symbol }} · 近 {{ currentRun.days }} 天 · {{ currentRun.item_count }} 条</span>
            <span v-if="currentRun.keywords">关键词：{{ currentRun.keywords }}</span>
            <span>开始于 {{ formatTime(currentRun.created_at) }}</span>
          </div>
          <p v-if="pollPaused && pending" class="research-poll-paused">状态自动刷新已暂停。点击“刷新状态”只查询本地任务，不会重新采集或重复调用模型。</p>
          <p v-if="currentRun.message" class="research-disclaimer">{{ currentRun.message }}</p>
          <div class="research-tabs research-modes" role="tablist" aria-label="研究分析方式">
            <button type="button" role="tab" :aria-selected="researchMode === 'ai'" :class="{ active: researchMode === 'ai' }" @click="researchMode = 'ai'">AI 资讯分析</button>
            <button type="button" role="tab" :aria-selected="researchMode === 'tradingagents'" :class="{ active: researchMode === 'tradingagents' }" @click="researchMode = 'tradingagents'">TradingAgents · 多智能体</button>
          </div>
          <TradingAgentsPanel v-if="researchMode === 'tradingagents'" :run="currentRun" :options="options.tradingagents" :submitting="tradingSubmitting" :disabled="confirming || submitting || analyzing || refreshing || historyLoading" @analyze="runTradingAgents" @evidence="showEvidence" />
          <section v-else class="research-ai-panel" aria-label="AI 资讯分析">
            <div class="research-ai-heading">
              <h2><RobotOutlined aria-hidden="true" />AI 资讯分析</h2>
              <a-button :loading="analysisSubmitting || analyzing" :disabled="!aiConfigured || !currentRun.item_count || running || analyzing || tradingPending || busySubmitting || confirming || refreshing || analysis?.status === 'completed'" @click="analyze">
                {{ analysis?.status === 'completed' ? '分析结果已保存' : analysis?.status === 'failed' || analysis?.status === 'interrupted' ? '重试 AI 分析' : '分析已采集材料' }}
              </a-button>
            </div>
            <div v-if="analysis" class="research-ai-meta">
              <span class="research-run-status" :class="analysis.status">{{ analysisStatusLabels[analysis.status] }}</span>
              <span>{{ analysis.model }}</span>
              <span v-if="analysis.input_material_count">分析 {{ analysis.input_material_count }} / {{ analysis.total_material_count }} 条{{ analysis.input_truncated ? ' · 部分内容为摘录' : '' }}</span>
              <span v-if="analysis.result_at">保存于 {{ formatTime(analysis.result_at) }}</span>
              <span v-if="analysis.usage?.total_tokens != null">平台报告 {{ analysis.usage.total_tokens.toLocaleString() }} tokens</span>
            </div>
            <p v-if="analysis?.message" class="research-disclaimer">{{ analysis.message }}</p>
            <template v-if="report">
              <p v-if="analysis.status !== 'completed'" class="research-ai-retained">下方为上次保存的分析（{{ analysis.result_model || analysis.model }}）；本次尚未生成新的有效结果。</p>
              <div class="research-ai-summary">
                <div class="research-ai-verdict"><strong>{{ sentimentLabels[report.sentiment] }}</strong><span>证据充分程度：{{ confidenceLabels[report.confidence] }}（非盈利概率）</span></div>
                <p>{{ report.summary }}</p>
                <div class="research-evidence"><button v-for="item in evidence(report.summary_source_ids)" :key="item.id" type="button" :title="item.title" @click="showEvidence(item)">材料 {{ item.number }} · {{ item.source }}</button></div>
              </div>
              <div class="research-ai-grid">
                <section v-for="group in analysisGroups.filter((item) => findings(item.key).length)" :key="group.key" class="research-ai-group">
                  <h3>{{ group.label }}</h3>
                  <article v-for="(finding, index) in findings(group.key)" :key="index" class="research-ai-finding">
                    <div><strong>{{ finding.title }}</strong><small>{{ basisLabels[finding.basis] }}</small></div>
                    <p>{{ finding.detail }}</p>
                    <div class="research-evidence"><button v-for="item in evidence(finding.source_ids)" :key="item.id" type="button" :title="item.title" @click="showEvidence(item)">材料 {{ item.number }} · {{ item.source }}</button></div>
                  </article>
                </section>
              </div>
              <div class="research-ai-limitations"><h3>分析局限</h3><ul><li v-for="(note, index) in report.limitations" :key="index">{{ note }}</li></ul></div>
            </template>
            <p v-else-if="!analysis" class="research-disclaimer">{{ !aiConfigured ? 'AI 尚未配置，可先保存材料；密钥仅在本地后端设置，不在网页填写。' : running ? '等待材料采集完成。也可在下一次采集时勾选自动 AI 分析。' : currentRun.item_count ? '点击“分析已采集材料”使用模型生成报告，无需重新采集。' : '暂无有效材料，不调用模型。' }}</p>
          </section>
          <div class="research-tabs" role="tablist" aria-label="材料分类">
            <button v-for="group in groups" :key="group.key" type="button" role="tab" :aria-selected="category === group.key" :class="{ active: category === group.key }" @click="category = group.key">
              {{ group.label }} <span>{{ count(group.key) }}</span>
            </button>
          </div>
          <div v-if="activeSource" class="research-source-result" :class="activeSource.status">
            <strong>{{ activeSource.tool }} · {{ statusLabels[activeSource.status] }}</strong>
            <p>{{ activeSource.note }}</p>
            <p v-if="category === 'company' && activeSource.note.includes('公共地址')">本地代理的 Fake-IP 可能触发安全校验。不会放行私网地址，可先手动打开原页面。</p>
            <a v-if="category === 'company' && selectedSymbol?.company_url" class="research-external" :href="selectedSymbol.company_url" target="_blank" rel="noopener noreferrer">手动打开 TradingView 公开页面 ↗</a>
          </div>
          <div v-if="materials.length" class="research-materials">
            <article v-for="item in materials" :id="`research-material-${item.id}`" :key="item.id" class="research-material">
              <div class="research-material-meta"><span>{{ item.source }}</span><time>{{ publication(item) }}</time></div>
              <h3><a v-if="item.url" :href="item.url" target="_blank" rel="noopener noreferrer">{{ item.title }} <span aria-label="打开原文">↗</span></a><span v-else>{{ item.title }}</span></h3>
              <p v-if="item.summary" class="research-summary">{{ item.summary }}</p>
              <details v-if="item.content || item.fields.length" class="research-details">
                <summary>查看{{ item.fields.length ? `公开字段（${item.fields.length} 项）` : '采集原文' }}</summary>
                <dl v-if="item.fields.length"><template v-for="(field, index) in item.fields" :key="index"><dt>{{ field.label }}</dt><dd>{{ field.value }}</dd></template></dl>
                <p v-if="item.content" class="research-content">{{ item.content }}</p>
              </details>
              <footer class="research-material-footer">
                <span v-if="item.author">作者 {{ item.author }}</span>
                <span v-if="item.engagement.comments != null">评论 {{ item.engagement.comments }}</span>
                <span v-if="item.engagement.likes != null">点赞 {{ item.engagement.likes }}</span>
                <span v-if="item.engagement.points != null">HN 分数 {{ item.engagement.points }}</span>
                <span>收集于 {{ formatTime(item.fetched_at) }}</span>
                <a v-if="item.url" :href="item.url" target="_blank" rel="noopener noreferrer">核对原文 ↗</a>
              </footer>
            </article>
          </div>
          <div v-else class="research-empty">
            <FileSearchOutlined />
            <p>{{ !currentRun.sources.includes(category) ? '本次未选择此来源。' : running ? '材料正在后台收集，请稍候。' : '此分类尚未获取有效材料，请查看来源状态或核对原文。' }}</p>
          </div>
          <p class="research-disclaimer">原始材料和 AI 推断分开展示。搜索可能存在同名标的或漏收；日期未知不视为区间内已证实资讯。公司资料为公开页面快照，AI 结论需核对来源，不构成投资建议。</p>
        </template>
        <div v-else class="research-empty"><FileSearchOutlined /><p>{{ historyLoading ? '正在读取本地记录…' : '还没有研究记录。选择股票和来源后，手动开始采集。' }}</p></div>
      </section>
    </a-spin>
  </section>
</template>

<style scoped>
.research-page { padding: 8px 0 32px; color: var(--text); }
.research-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.research-heading h1 { margin: 0 0 6px; font-size: 24px; font-weight: 600; }
.research-heading p { margin: 0; color: var(--muted); line-height: 1.6; }
.research-badge { flex-shrink: 0; padding: 6px 12px; border-radius: 20px; background: var(--chip); color: var(--green); font-size: 12px; }
.research-notice { padding: 12px 16px; margin-bottom: 18px; border: 1px solid var(--border); border-left: 3px solid var(--blue); border-radius: 8px; color: var(--muted); line-height: 1.7; font-size: 13px; }
.research-alert { margin-bottom: 16px; }
.research-form { padding: 20px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); }
.research-inputs { display: flex; align-items: end; flex-wrap: wrap; gap: 16px; }
.research-inputs label { display: flex; flex-direction: column; gap: 8px; min-width: 0; font-size: 13px; }
.research-inputs small { color: var(--muted); font-size: 12px; margin-left: 6px; }
.research-stock { flex: 1.2; min-width: 240px !important; }
.research-period { width: 130px; }
.research-keywords { flex: 1; min-width: 220px !important; }
.research-inputs :deep(.ant-select) { width: 100%; }
.research-sources { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; border: 0; padding: 0; margin: 20px 0 16px; min-width: 0; }
.research-sources legend { margin-bottom: 10px; font-size: 13px; }
.research-source { display: flex; align-items: start; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: 8px; cursor: pointer; min-width: 0; }
.research-source.selected { border-color: var(--blue); background: color-mix(in srgb, var(--blue) 4%, var(--panel)); }
.research-source.unavailable { opacity: .6; cursor: not-allowed; }
.research-source input { accent-color: var(--blue); margin: 3px 0 0; width: 16px; height: 16px; flex-shrink: 0; }
.research-source-title { display: flex; gap: 8px; align-items: center; font-size: 14px; font-weight: 600; }
.research-source-title small { color: var(--muted); font-size: 11px; font-weight: 400; }
.research-tool { display: block; color: var(--blue); margin: 5px 0; font-size: 12px; }
.research-source p { margin: 0; color: var(--muted); font-size: 12px; line-height: 1.7; overflow-wrap: anywhere; }
.research-actions { display: flex; align-items: center; gap: 14px; }
.research-actions > span, .research-empty-scope { color: var(--muted); font-size: 12px; line-height: 1.7; }
.research-empty-scope { margin: 12px 0 0; }
.research-ai-settings { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 16px; padding: 12px 0 16px; font-size: 12px; }
.research-ai-settings > span, .research-ai-settings p { margin: 0; color: var(--muted); line-height: 1.7; overflow-wrap: anywhere; }
.research-ai-settings p { flex-basis: 100%; }
.research-ai-panel { margin: 16px 0 24px; padding: 20px; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; }
.research-ai-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; }
.research-ai-heading h2 { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 18px; }
.research-ai-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-top: 14px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.research-ai-summary { margin: 18px 0; padding: 16px; background: var(--chip); border-radius: 8px; }
.research-ai-verdict { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.research-ai-verdict span { color: var(--muted); font-size: 12px; }
.research-ai-summary p, .research-ai-finding p { line-height: 1.8; overflow-wrap: anywhere; white-space: pre-wrap; }
.research-ai-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px 24px; }
.research-ai-group h3, .research-ai-limitations h3 { margin: 0 0 10px; font-size: 14px; font-weight: 600; }
.research-ai-finding { border-top: 1px solid var(--border); padding: 12px 0; font-size: 13px; }
.research-ai-finding > div:first-child { display: flex; flex-wrap: wrap; align-items: start; gap: 6px 10px; }
.research-ai-finding strong { overflow-wrap: anywhere; }
.research-ai-finding small { flex-shrink: 0; color: var(--muted); font-size: 11px; }
.research-ai-finding p { margin: 8px 0; }
.research-evidence { display: flex; flex-wrap: wrap; gap: 6px; }
.research-evidence button { max-width: 100%; padding: 3px 7px; border: 1px solid var(--border); border-radius: 5px; background: transparent; color: var(--blue); font-size: 11px; cursor: pointer; overflow-wrap: anywhere; text-align: left; }
.research-evidence button:hover { border-color: var(--blue); }
.research-ai-limitations { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--border); color: var(--muted); font-size: 12px; line-height: 1.8; }
.research-ai-limitations ul { margin: 0; padding-left: 18px; }
.research-ai-retained { color: var(--red); font-size: 12px; line-height: 1.7; }
.research-material { scroll-margin-top: 84px; }
@media (max-width: 600px) {
  .research-ai-panel { padding: 14px; }
  .research-ai-grid { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .research-ai-heading :deep(.ant-btn) { max-width: 100%; }
}
.research-results { margin-top: 24px; }
.research-result-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
.research-result-toolbar h2 { font-size: 18px; margin: 0; font-weight: 600; }
.research-history { display: flex; gap: 8px; min-width: 0; }
.research-history :deep(.ant-select) { width: 320px; }
.research-run-info { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; font-size: 12px; color: var(--muted); margin-bottom: 12px; }
.research-run-status { display: flex; align-items: center; gap: 8px; padding: 5px 10px; border-radius: 6px; background: var(--chip); font-weight: 600; color: var(--text); }
.research-run-status.completed { color: var(--green); }
.research-run-status.failed, .research-source-result.failed { color: var(--red); }
.research-run-status.running { color: var(--blue); }
.research-tabs { display: flex; gap: 20px; border-bottom: 1px solid var(--border); margin-bottom: 16px; }
.research-tabs button { border: 0; border-bottom: 2px solid transparent; color: var(--muted); background: transparent; padding: 10px 0; cursor: pointer; font-size: 14px; }
.research-tabs button.active { border-bottom-color: var(--blue); color: var(--blue); }
.research-tabs button span { font-size: 11px; padding: 2px 6px; margin-left: 4px; border-radius: 8px; background: var(--chip); }
.research-source-result { padding: 12px 14px; margin-bottom: 16px; background: var(--chip); border-radius: 8px; font-size: 12px; }
.research-source-result p { color: var(--muted); margin: 6px 0 0; line-height: 1.7; overflow-wrap: anywhere; }
.research-external { display: inline-block; margin-top: 8px; color: var(--blue); }
.research-materials { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; align-items: start; }
.research-material { padding: 18px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); min-width: 0; }
.research-material-meta { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 6px; font-size: 11px; color: var(--muted); }
.research-material h3 { font-size: 16px; font-weight: 600; line-height: 1.65; margin: 10px 0 8px; overflow-wrap: anywhere; }
.research-material h3 a:hover { color: var(--blue); }
.research-material h3 a > span { color: var(--blue); font-size: 13px; }
.research-summary { color: var(--muted); margin: 0; font-size: 13px; line-height: 1.8; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; overflow: hidden; }
.research-details { margin-top: 12px; font-size: 12px; }
.research-details summary { cursor: pointer; color: var(--blue); padding: 4px 0; }
.research-details dl { display: grid; grid-template-columns: minmax(70px, 1fr) minmax(0, 2fr); gap: 8px 12px; padding: 12px; background: var(--chip); border-radius: 6px; }
.research-details dt { color: var(--muted); overflow-wrap: anywhere; }
.research-details dd { margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.research-content { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; max-height: 320px; overflow-y: auto; }
.research-material-footer { display: flex; flex-wrap: wrap; gap: 6px 12px; border-top: 1px solid var(--border); padding-top: 12px; margin-top: 14px; font-size: 11px; color: var(--muted); }
.research-material-footer a { margin-left: auto; color: var(--blue); }
.research-disclaimer, .research-poll-paused { color: var(--muted); font-size: 12px; line-height: 1.8; margin: 10px 0; }
.research-poll-paused { color: var(--blue); }
.research-empty { display: flex; align-items: center; justify-content: center; flex-direction: column; padding: 44px 20px; gap: 14px; color: var(--muted); font-size: 13px; text-align: center; line-height: 1.8; border: 1px dashed var(--border); border-radius: 8px; }
.research-empty > .anticon { font-size: 28px; opacity: .6; }
.research-empty p { margin: 0; }
@media (max-width: 760px) {
  .research-sources { grid-template-columns: 1fr; }
  .research-materials { grid-template-columns: 1fr; }
  .research-source { padding: 12px; }
  .research-stock { min-width: 100% !important; }
}
@media (max-width: 560px) {
  .research-heading { align-items: start; flex-direction: column; gap: 10px; }
  .research-heading h1 { font-size: 21px; }
  .research-heading p { font-size: 12px; }
  .research-form { padding: 14px; }
  .research-inputs { gap: 14px; }
  .research-period { width: 100%; }
  .research-keywords { min-width: 100% !important; }
  .research-actions { align-items: stretch; flex-direction: column; gap: 8px; }
  .research-actions :deep(.ant-btn) { width: 100%; }
  .research-result-toolbar { align-items: stretch; flex-direction: column; }
  .research-history { flex-wrap: wrap; }
  .research-history :deep(.ant-select) { width: 100%; }
  .research-history :deep(.ant-btn) { margin-left: auto; }
  .research-tabs { justify-content: space-between; gap: 10px; }
  .research-material { padding: 14px; }
}
</style>
