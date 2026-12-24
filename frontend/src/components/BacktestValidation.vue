<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchBacktestSymbols, fetchBacktestValidation } from '@/api/portfolio'
import { marketCurrency, pnlClass, tickerOf } from '@/utils/format'

const props = defineProps({
  reviewRange: { type: Array, default: null },
})

const settings = ref({
  train_sessions: 252,
  test_sessions: 63,
  holdout_sessions: 63,
  min_closed_cycles: 20,
  risk_free_rate_pct: 0,
})
const settingFields = [
  { key: 'train_sessions', label: '参考训练段 / 交易日', min: 120, max: 1260 },
  { key: 'test_sessions', label: '每折测试段 / 交易日', min: 20, max: 252 },
  { key: 'holdout_sessions', label: '最终留出段 / 交易日', min: 20, max: 252 },
  { key: 'min_closed_cycles', label: '最少验证合计周期', min: 5, max: 500 },
]
const fixedRules = ['均线交叉', 'RSI超卖', '收缩突破', '超跌反弹']
const report = ref(null)
const loading = ref(false)
const error = ref('')
const changedDuringRequest = ref(false)
let requestToken = 0

const symbolItems = ref([])
const symbolsLoading = ref(false)
const symbolsLoaded = ref(false)
const selectedSymbols = ref([])
let initializingSymbols = false

const heldSymbols = computed(() => symbolItems.value.filter((item) => item.held).map((item) => item.symbol))
const symbolOptions = computed(() => {
  const held = symbolItems.value.filter((item) => item.held)
  const closed = symbolItems.value.filter((item) => !item.held)
  const toOption = (item) => ({
    value: item.symbol,
    label: item.name ? `${tickerOf(item.symbol)} · ${item.name}` : tickerOf(item.symbol),
  })
  const groups = []
  if (held.length) groups.push({ label: `当前持仓（${held.length}）`, options: held.map(toOption) })
  if (closed.length) groups.push({ label: `已清仓（${closed.length}）`, options: closed.map(toOption) })
  return groups
})

function filterSymbolOption(input, option) {
  const query = String(input || '').trim().toLowerCase()
  if (!query) return true
  return String(option?.label || '').toLowerCase().includes(query) || String(option?.value || '').toLowerCase().includes(query)
}

function selectHeldSymbols() {
  selectedSymbols.value = [...heldSymbols.value]
}

function selectAllSymbols() {
  selectedSymbols.value = symbolItems.value.map((item) => item.symbol)
}

async function loadSymbols() {
  if (symbolsLoading.value || symbolsLoaded.value) return
  symbolsLoading.value = true
  try {
    const res = await fetchBacktestSymbols()
    const items = Array.isArray(res?.items) ? res.items : []
    symbolItems.value = items
    const held = items.filter((item) => item.held).map((item) => item.symbol)
    initializingSymbols = true
    selectedSymbols.value = held.length ? held : items.map((item) => item.symbol)
    symbolsLoaded.value = true
  } catch {
    // 加载失败时不阻断验证，回退为后端默认标的池
  } finally {
    symbolsLoading.value = false
    await nextTick()
    initializingSymbols = false
  }
}

const summary = computed(() => report.value?.summary || {})
const folds = computed(() => report.value?.folds || [])
const holdout = computed(() => report.value?.holdout || null)
const coverage = computed(() => report.value?.coverage || [])
const currency = computed(() => report.value?.currency || marketCurrency())
const sampleMinimum = computed(() => report.value?.settings?.min_closed_cycles ?? settings.value.min_closed_cycles)
const foldMinimum = computed(() => report.value?.settings?.min_fold_cycles ?? 5)
const holdoutMinimum = computed(() => report.value?.settings?.min_holdout_cycles ?? 5)
const selectedRange = computed(() => {
  const [start, end] = props.reviewRange || []
  return start && end ? `${start.format('YYYY.MM.DD')} – ${end.format('YYYY.MM.DD')}` : '全部已有日线'
})
const resultRange = computed(() => `${dateText(report.value?.start)} – ${dateText(report.value?.end)}`)
const coverageComplete = computed(() => coverage.value.filter((row) => row.complete === true).length)
const observations = computed(() => [...new Set([
  ...(summary.value.reasons || []),
  ...(report.value?.warnings || []),
])])
const testRuleRows = computed(() => folds.value.flatMap((fold) =>
  (fold.test?.rule_stats || []).map((rule) => ({ ...rule, fold: fold.index })),
))
const hasEnoughSamples = computed(() => {
  if (folds.value.length < 3 || !holdout.value || !coverage.value.length) return false
  const metrics = folds.value.flatMap((fold) => [fold.test, fold.stress])
  return coverage.value.every((row) => row.complete === true)
    && metrics.every((row) => row?.complete === true && Number(row.closed_cycles) >= Number(foldMinimum.value))
    && Number(summary.value.validation_cycles) >= Number(sampleMinimum.value)
    && [holdout.value.test, holdout.value.stress].every((row) => row?.complete === true && Number(row.closed_cycles) >= Number(holdoutMinimum.value))
})
const statusInfo = computed(() => {
  if (summary.value.status === 'insufficient' || (summary.value.status === 'consistent' && !hasEnoughSamples.value)) {
    return { label: '数据或样本不足', tone: 'caution', detail: '不能据此判断规则有效；可选近3年或近5年，并检查历史覆盖。' }
  }
  if (summary.value.status === 'consistent' && hasEnoughSamples.value) {
    return { label: '研究表现较稳', tone: 'stable', detail: '仅表示这组研究检查较稳，不是通过、盈利保证或可交易结论。' }
  }
  return { label: '需要复核', tone: 'caution', detail: '检查样本外收益、回撤与滑点压力，不自动替换现有策略。' }
})

function numeric(value) {
  if (value == null || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function count(value) {
  const number = numeric(value)
  return number == null ? '—' : number.toLocaleString('en-US', { maximumFractionDigits: 0 })
}

function pct(value, signed = false) {
  const number = numeric(value)
  return number == null ? '—' : `${signed && number > 0 ? '+' : ''}${number.toFixed(2)}%`
}

function points(value) {
  const number = numeric(value)
  return number == null ? '—' : `${number > 0 ? '+' : ''}${number.toFixed(2)} 个百分点`
}

function decimal(value, suffix = '') {
  const number = numeric(value)
  return number == null ? '—' : `${number.toFixed(2)}${suffix}`
}

function money(value, signed = false) {
  const number = numeric(value)
  if (number == null) return '—'
  const amount = number.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return `${signed && number > 0 ? '+' : ''}${amount} ${currency.value}`
}

function dateText(value) {
  return value ? String(value).slice(0, 10).replaceAll('-', '.') : '—'
}

function sampleLabel(metrics, minimum = foldMinimum.value) {
  if (metrics?.complete !== true) return '覆盖不完整'
  const cycles = numeric(metrics.closed_cycles)
  if (cycles == null || cycles < Number(minimum)) return '样本不足'
  return '样本达到门槛'
}

function metricRows(metrics, stress) {
  return [
    { label: '净收益', strategy: pct(metrics?.return_pct, true), baseline: pct(metrics?.baseline_return_pct, true), stress: pct(stress?.return_pct, true) },
    { label: '相对同池超额', strategy: points(metrics?.excess_return_pct), baseline: '比较基准', stress: points(stress?.excess_return_pct) },
    { label: '最大回撤', strategy: pct(metrics?.max_drawdown_pct), baseline: pct(metrics?.baseline_drawdown_pct), stress: pct(stress?.max_drawdown_pct) },
    { label: '夏普', strategy: decimal(metrics?.sharpe), baseline: '—', stress: decimal(stress?.sharpe) },
    { label: 'Calmar', strategy: decimal(metrics?.calmar), baseline: '—', stress: decimal(stress?.calmar) },
    { label: '完整周期 / 平仓笔数', strategy: `${count(metrics?.closed_cycles)} / ${count(metrics?.closed_trades)}`, baseline: '不强制平仓', stress: `${count(stress?.closed_cycles)} / ${count(stress?.closed_trades)}` },
    { label: '佣金税费', strategy: money(metrics?.fees), baseline: '收益已扣同口径费用', stress: money(stress?.fees) },
  ]
}

function invalidate() {
  requestToken += 1
  report.value = null
  error.value = ''
  if (loading.value) changedDuringRequest.value = true
}

async function reload() {
  if (loading.value) return
  if (!symbolsLoaded.value) await loadSymbols()
  if (symbolItems.value.length > 0 && selectedSymbols.value.length === 0) {
    error.value = '请至少选择一只验证标的。'
    return
  }
  const invalidSetting = settingFields.find((field) => {
    const value = numeric(settings.value[field.key])
    return !Number.isInteger(value) || value < field.min || value > field.max
  })
  const riskFree = numeric(settings.value.risk_free_rate_pct)
  if (invalidSetting || riskFree == null || riskFree < -5 || riskFree > 30) {
    error.value = invalidSetting
      ? `${invalidSetting.label}需为 ${invalidSetting.min} – ${invalidSetting.max} 之间的整数。`
      : '无风险年化收益率需为 -5% – 30% 之间的数值。'
    return
  }
  const token = ++requestToken
  loading.value = true
  changedDuringRequest.value = false
  report.value = null
  error.value = ''
  const [start, end] = props.reviewRange || []
  const params = { ...settings.value }
  if (start && end) {
    params.start = start.format('YYYY-MM-DD')
    params.end = end.format('YYYY-MM-DD')
  }
  if (selectedSymbols.value.length > 0) {
    params.symbols = selectedSymbols.value.join(',')
  }
  try {
    const result = await fetchBacktestValidation(params)
    if (token === requestToken) report.value = result
  } catch (exception) {
    if (token === requestToken) {
      const detail = exception?.response?.data?.detail
      error.value = typeof detail === 'string' ? detail : exception?.message || '滚动验证没有完成'
    }
  } finally {
    loading.value = false
  }
}

watch(() => props.reviewRange, invalidate, { deep: true })
watch(settings, invalidate, { deep: true })
watch(selectedSymbols, () => {
  if (initializingSymbols) return
  invalidate()
}, { deep: true })
onMounted(() => { loadSymbols() })
onUnmounted(() => { requestToken += 1 })
defineExpose({ reload, busy: loading })
</script>

<template>
  <section class="validation" aria-label="固定规则滚动验证">
    <div class="method-card">
      <div class="method-heading">
        <h2>固定规则 · 样本外检查</h2>
        <span class="scope-tag">只读研究</span>
      </div>
      <p class="description">当前范围 {{ selectedRange }}。默认选中当前持仓，可在下方自由增删持仓或已清仓标的；训练段只作参考，不拟合参数。修改配置后点击顶部“刷新数据”运行，不自动调参、启用策略或下单。</p>
      <div class="rule-tags"><span v-for="rule in fixedRules" :key="rule">{{ rule }}</span></div>
      <div class="symbols-field">
        <div class="symbols-head">
          <span>验证股票（已选 {{ selectedSymbols.length }} / {{ symbolItems.length }}）</span>
          <div class="symbols-actions">
            <button type="button" :disabled="loading || !heldSymbols.length" @click="selectHeldSymbols">仅持仓</button>
            <button type="button" :disabled="loading || !symbolItems.length" @click="selectAllSymbols">全选</button>
          </div>
        </div>
        <a-select
          v-model:value="selectedSymbols"
          mode="multiple"
          show-search
          allow-clear
          :loading="symbolsLoading"
          :disabled="loading"
          :options="symbolOptions"
          :filter-option="filterSymbolOption"
          :max-tag-count="'responsive'"
          placeholder="默认选中当前持仓，可搜索添加或移除标的"
          aria-label="滚动验证股票多选"
        />
      </div>
      <div class="setting-grid">
        <label v-for="field in settingFields" :key="field.key">
          <span>{{ field.label }}</span>
          <a-input-number v-model:value="settings[field.key]" :min="field.min" :max="field.max" :precision="0" :disabled="loading" :aria-label="field.label" />
        </label>
        <label>
          <span>同币种无风险年化 / %</span>
          <a-input-number v-model:value="settings.risk_free_rate_pct" :min="-5" :max="30" :precision="2" :step="0.25" :disabled="loading" aria-label="同币种无风险年化收益率百分比" />
        </label>
      </div>
      <p class="fine-print">默认收盘确认信号、下一交易日开盘成交，预热 120 根日线；策略和同池买入不动使用同一引擎、费用与成交限制。无风险率手动指定，默认 0%，不自动读取美债。至少 3 个测试折，每折和留出各至少 5 个完整周期；验证合计达到设定门槛。各折账户重置，最多 16 折，不是连续实盘资金曲线。</p>
    </div>

    <a-alert v-if="error" type="error" :message="error" show-icon class="notice" />
    <div v-if="loading" class="waiting" role="status" aria-live="polite">
      <a-spin />
      <p>{{ changedDuringRequest ? '日期已修改，正在等待上次计算结束；结束后请重新刷新。' : '正在冻结数据并计算参考段、测试段、最终留出与双倍滑点压力，请稍候。' }}</p>
    </div>
    <div v-else-if="!report && !error" class="empty-state">
      <h3>尚未运行滚动验证</h3>
      <p>建议从顶部选择“近3年”或“近5年”，再点击“刷新数据”。短区间或历史覆盖不足会明确显示不足，不给出有效性结论。</p>
    </div>

    <template v-if="report">
      <div class="result-meta"><span>{{ resultRange }} · {{ currency }} · {{ report.engine }}</span><span>数据版本 <code>{{ report.data_version || '—' }}</code></span></div>
      <div class="summary-grid">
        <article class="summary-card status-card" :class="statusInfo.tone">
          <span class="metric-label">研究状态</span>
          <strong>{{ statusInfo.label }}</strong>
          <p>{{ statusInfo.detail }}</p>
        </article>
        <article class="summary-card">
          <span class="metric-label">测试折数</span>
          <strong>{{ count(summary.total_folds) }}</strong>
          <p>正超额 {{ count(summary.positive_folds) }} 折 · {{ pct(summary.positive_ratio_pct) }}</p>
        </article>
        <article class="summary-card">
          <span class="metric-label">验证完整周期</span>
          <strong>{{ count(summary.validation_cycles) }}</strong>
          <p>验证合计门槛 {{ count(sampleMinimum) }} 轮 · 留出 {{ count(holdout?.test?.closed_cycles) }} / {{ count(holdoutMinimum) }} 轮</p>
        </article>
        <article class="summary-card">
          <span class="metric-label">测试超额中位数</span>
          <strong class="compact-metric" :class="pnlClass(summary.median_excess_pct)">{{ points(summary.median_excess_pct) }}</strong>
          <p>最差最大回撤 {{ pct(summary.worst_drawdown_pct) }}</p>
        </article>
      </div>

      <div v-if="observations.length" class="observation-card" role="note">
        <h3>需要留意</h3>
        <ul><li v-for="warning in observations" :key="warning">{{ warning }}</li></ul>
      </div>
      <p v-if="report.note" class="description report-note">{{ report.note }}</p>

      <div class="stage-grid" aria-label="时间拆分方法">
        <article><span>01 · 参考训练段</span><strong>{{ count(report.settings?.train_sessions) }} 个交易日</strong><p>只观察原规则，不用此段拟合参数。</p></article>
        <article><span>02 · 随后测试段</span><strong>每折 {{ count(report.settings?.test_sessions) }} 个交易日</strong><p>向前滚动；测试区间不重叠，现金与持仓重置。</p></article>
        <article><span>03 · 最终留出段</span><strong>{{ count(report.settings?.holdout_sessions) }} 个交易日</strong><p>排除在前面所有折之外，不参与参考训练。</p></article>
      </div>

      <section class="result-section" aria-label="真实数据覆盖">
        <div class="section-heading"><h3>真实数据覆盖</h3><span>{{ coverageComplete }} / {{ coverage.length }} 个标的完整</span></div>
        <p class="description">每只标的展示实际历史、评价区间、预热与异常；数据缺失不会当作完整现金收益。不扩大到全市场选股。</p>
        <div v-if="coverage.length" class="table-scroll" tabindex="0" role="region" aria-label="数据覆盖表，可横向滚动">
          <table class="coverage-table">
            <thead><tr><th>标的 / 数据源</th><th>已有历史</th><th class="num">评价 / 总日线</th><th class="num">预热 / 要求</th><th class="num">缺失交易日</th><th class="num">异常日线</th><th>覆盖状态</th></tr></thead>
            <tbody>
              <tr v-for="row in coverage" :key="row.symbol">
                <td><b>{{ tickerOf(row.symbol) }}<template v-if="row.name"> · {{ row.name }}</template></b><small>{{ row.source || '—' }}</small></td>
                <td class="date-cell">{{ dateText(row.available_start) }}<small>至 {{ dateText(row.available_end) }}</small></td>
                <td class="num">{{ count(row.window_bars) }} / {{ count(row.bars) }}</td>
                <td class="num">{{ count(row.warmup_bars) }} / {{ count(report.settings?.warmup_bars) }}</td>
                <td class="num">{{ count(row.missing_sessions) }}</td>
                <td class="num">{{ count(row.invalid_bars) }}</td>
                <td class="quality-cell"><span class="quality-tag" :class="row.complete === true ? 'stable' : 'caution'">{{ row.complete === true ? '覆盖完整' : '覆盖不足' }}</span><small v-if="row.error">{{ row.error }}</small><ul v-if="row.warnings?.length"><li v-for="warning in row.warnings" :key="warning">{{ warning }}</li></ul></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="empty-text">没有可评价的历史日线。</p>
      </section>

      <section class="result-section" aria-label="逐折样本外表现">
        <div class="section-heading"><h3>逐折样本外表现</h3><span>下一开盘 · 费用后 · 同数据压力测试</span></div>
        <p class="description">双倍滑点与正常测试使用同一冻结数据。正超额不等于可靠；完整周期不足时明确标记，不据此启用规则。</p>
        <div v-if="folds.length" class="table-scroll" tabindex="0" role="region" aria-label="逐折表现表，可横向滚动">
          <table class="fold-table">
            <thead><tr><th>折 / 参考训练段</th><th>随后测试段</th><th class="num">参考段净收益<br />策略 / 同池不动</th><th class="num">测试净收益<br />策略 / 同池不动</th><th class="num">测试超额<br />百分点</th><th class="num">最大回撤<br />策略 / 同池不动</th><th class="num">完整周期<br />平仓笔数</th><th class="num">佣金税费</th><th class="num">夏普 / Calmar</th><th class="num">双倍滑点<br />净收益 / 超额</th><th>覆盖与样本</th></tr></thead>
            <tbody>
              <tr v-for="fold in folds" :key="fold.index">
                <td class="date-cell"><b>第 {{ fold.index }} 折</b><small>{{ dateText(fold.train_start) }}<br />至 {{ dateText(fold.train_end) }}</small><small v-if="fold.training?.complete !== true">参考段覆盖不完整</small></td>
                <td class="date-cell">{{ dateText(fold.test_start) }}<small>至 {{ dateText(fold.test_end) }}</small></td>
                <td class="num">{{ pct(fold.training?.return_pct, true) }}<small>{{ pct(fold.training?.baseline_return_pct, true) }}</small></td>
                <td class="num"><b :class="pnlClass(fold.test?.return_pct)">{{ pct(fold.test?.return_pct, true) }}</b><small>{{ pct(fold.test?.baseline_return_pct, true) }}</small></td>
                <td class="num" :class="pnlClass(fold.test?.excess_return_pct)">{{ decimal(fold.test?.excess_return_pct) }}</td>
                <td class="num">{{ pct(fold.test?.max_drawdown_pct) }}<small>{{ pct(fold.test?.baseline_drawdown_pct) }}</small></td>
                <td class="num">{{ count(fold.test?.closed_cycles) }}<small>{{ count(fold.test?.closed_trades) }} 笔</small></td>
                <td class="num">{{ money(fold.test?.fees) }}</td>
                <td class="num">{{ decimal(fold.test?.sharpe) }}<small>{{ decimal(fold.test?.calmar) }}</small></td>
                <td class="num"><b :class="pnlClass(fold.stress?.return_pct)">{{ pct(fold.stress?.return_pct, true) }}</b><small>{{ points(fold.stress?.excess_return_pct) }}</small><small>基准 {{ pct(fold.stress?.baseline_return_pct, true) }}</small><small>基准回撤 {{ pct(fold.stress?.baseline_drawdown_pct) }}</small></td>
                <td><span class="quality-tag" :class="sampleLabel(fold.test) === '样本达到门槛' ? 'neutral' : 'caution'">{{ sampleLabel(fold.test) }}</span><small>每折至少 {{ count(foldMinimum) }} 轮</small><small v-if="sampleLabel(fold.stress) !== '样本达到门槛'">滑点压力：{{ sampleLabel(fold.stress) }}</small><small v-for="warning in fold.test?.warnings || []" :key="warning">{{ warning }}</small></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="empty-text">区间或覆盖不足，未形成可测试的折。请查看数据覆盖和顶部提示。</p>
        <details v-if="testRuleRows.length" class="rule-details">
          <summary>查看测试段逐规则样本</summary>
          <div class="table-scroll" tabindex="0" role="region" aria-label="逐规则样本表，可横向滚动">
            <table><thead><tr><th>折 / 主导规则</th><th class="num">完整周期</th><th class="num">胜率</th><th class="num">盈亏比</th><th class="num">平均每笔</th><th class="num">净盈亏</th></tr></thead><tbody><tr v-for="row in testRuleRows" :key="`${row.fold}-${row.rule}`"><td>第 {{ row.fold }} 折 · {{ row.rule }}</td><td class="num">{{ count(row.cycles) }}</td><td class="num">{{ pct(row.win_rate) }}</td><td class="num">{{ decimal(row.payoff) }}</td><td class="num">{{ decimal(row.expect_r, 'R') }}</td><td class="num" :class="pnlClass(row.net)">{{ money(row.net, true) }}</td></tr></tbody></table>
          </div>
        </details>
      </section>

      <section class="result-section" aria-label="最终留出区间">
        <div class="section-heading"><h3>最终留出</h3><span>{{ holdout ? `${dateText(holdout.start)} – ${dateText(holdout.end)}` : '尚未形成留出区间' }}</span></div>
        <template v-if="holdout">
          <p class="description">最后这段不参与前面的任何折，至少 {{ count(holdoutMinimum) }} 个完整周期。<b class="holdout-state">{{ sampleLabel(holdout.test, holdoutMinimum) }}</b>；即使收益较好，也不自动升级策略。</p>
          <div class="table-scroll" tabindex="0" role="region" aria-label="最终留出对比表，可横向滚动">
            <table><thead><tr><th>指标</th><th class="num">原规则 · 正常滑点</th><th class="num">同池买入不动</th><th class="num">原规则 · 双倍滑点</th></tr></thead><tbody><tr v-for="row in metricRows(holdout.test, holdout.stress)" :key="row.label"><td>{{ row.label }}</td><td class="num">{{ row.strategy }}</td><td class="num">{{ row.baseline }}</td><td class="num">{{ row.stress }}</td></tr></tbody></table>
          </div>
          <p class="description">双倍滑点基准净收益 {{ pct(holdout.stress?.baseline_return_pct, true) }}、最大回撤 {{ pct(holdout.stress?.baseline_drawdown_pct) }}；压力超额以这一同池基准计算。压力样本：{{ sampleLabel(holdout.stress, holdoutMinimum) }}。</p>
          <ul v-if="holdout.test?.warnings?.length || holdout.stress?.warnings?.length" class="inline-warnings"><li v-for="warning in [...new Set([...(holdout.test?.warnings || []), ...(holdout.stress?.warnings || [])])]" :key="warning">{{ warning }}</li></ul>
        </template>
        <p v-else class="empty-text">当前历史不足以同时保留参考训练、滚动测试和最终留出。</p>
      </section>

      <div class="limitations-card" role="note">
        <h3>结论边界</h3>
        <ul><li v-for="limitation in report.limitations || []" :key="limitation">{{ limitation }}</li><li>这份结果只评价当前股票池，不推广到全市场；不连接 Trading-R1 自动执行，不修改真实持仓。</li></ul>
        <p>夏普按本次指定的同币种无风险年化 {{ pct(report.settings?.risk_free_rate_pct) }} 折算日收益；日线时间戳不代表真实分钟成交。最终只估值、不强制清仓；滑点含在成交价，佣金税费单列。</p>
      </div>
    </template>
  </section>
</template>

<style scoped>
.validation { min-width: 0; color: var(--text); }
.method-card, .observation-card, .limitations-card { padding: 20px; border: 1px solid var(--border); border-radius: 14px; background: var(--panel); }
.method-heading, .section-heading { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
h2, h3 { margin: 0; color: var(--text); font-size: 16px; font-weight: 650; }
.description, .fine-print, .limitations-card p { margin: 10px 0 0; color: var(--muted); font-size: 12px; line-height: 1.8; }
.scope-tag, .rule-tags span, .quality-tag { display: inline-block; padding: 4px 8px; border-radius: 6px; background: var(--chip); color: var(--muted); font-size: 11px; white-space: nowrap; }
.scope-tag { color: var(--blue); }
.rule-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
.symbols-field { display: flex; flex-direction: column; gap: 8px; margin-top: 16px; min-width: 0; }
.symbols-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; color: var(--muted); font-size: 11px; }
.symbols-actions { display: inline-flex; gap: 10px; }
.symbols-actions button { padding: 0; border: 0; background: transparent; color: var(--blue); font: inherit; font-size: 11px; cursor: pointer; }
.symbols-actions button:disabled { opacity: 0.4; cursor: not-allowed; }
.symbols-field :deep(.ant-select) { width: 100%; }
.setting-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; margin-top: 14px; }
.setting-grid label { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.setting-grid label > span { color: var(--muted); font-size: 11px; }
.setting-grid :deep(.ant-input-number) { width: 100%; }
.notice { margin-top: 16px; }
.waiting, .empty-state { margin-top: 18px; padding: 32px 20px; border: 1px dashed var(--border); border-radius: 12px; text-align: center; background: var(--panel); }
.waiting p, .empty-state p { max-width: 720px; margin: 12px auto 0; color: var(--muted); font-size: 12px; line-height: 1.8; }
.result-meta { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin: 20px 0 12px; color: var(--muted); font-size: 11px; line-height: 1.7; overflow-wrap: anywhere; }
.summary-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.summary-card { min-width: 0; padding: 18px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); }
.metric-label { color: var(--muted); font-size: 11px; }
.summary-card strong { display: block; margin-top: 10px; font-size: 24px; font-variant-numeric: tabular-nums; line-height: 1.4; }
.summary-card .compact-metric, .status-card strong { font-size: 19px; }
.summary-card p { margin: 8px 0 0; color: var(--muted); font-size: 11px; line-height: 1.75; }
.status-card.caution { border-left: 3px solid #b88332; }
.status-card.stable { border-left: 3px solid var(--blue); }
.observation-card { margin-top: 16px; }
.observation-card ul, .limitations-card ul, .inline-warnings { margin: 10px 0 0; padding-left: 18px; color: var(--muted); font-size: 12px; line-height: 1.8; }
.report-note { margin-top: 14px; }
.stage-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 18px; }
.stage-grid article { padding: 16px; border: 1px solid var(--border); border-radius: 10px; background: var(--chip); }
.stage-grid article > span { color: var(--blue); font-size: 11px; }
.stage-grid strong { display: block; margin-top: 7px; font-size: 15px; }
.stage-grid p { margin: 8px 0 0; color: var(--muted); font-size: 11px; line-height: 1.7; }
.result-section { margin-top: 28px; }
.section-heading > span { color: var(--muted); font-size: 11px; }
.table-scroll { width: 100%; overflow-x: auto; margin-top: 12px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); }
.table-scroll:focus-visible, .rule-details > summary:focus-visible { outline: 2px solid var(--blue); outline-offset: 2px; }
table { width: 100%; min-width: 650px; border-collapse: collapse; font-size: 12px; }
.coverage-table { min-width: 940px; }
.fold-table { min-width: 1450px; }
th { padding: 12px 14px; background: var(--chip); border-bottom: 1px solid var(--border); color: var(--muted); text-align: left; font-size: 11px; font-weight: 500; line-height: 1.6; white-space: nowrap; }
td { padding: 14px; border-bottom: 1px solid var(--border); vertical-align: top; line-height: 1.7; }
tbody tr:last-child td { border-bottom: 0; }
td small { display: block; margin-top: 3px; color: var(--muted); font-size: 11px; }
td b { font-weight: 600; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.date-cell { white-space: nowrap; }
.quality-cell { min-width: 190px; max-width: 320px; }
.quality-cell ul { margin: 8px 0 0; padding-left: 15px; color: var(--muted); font-size: 11px; }
.quality-tag.stable { color: var(--blue); }
.quality-tag.caution { color: #b88332; }
.empty-text { margin: 12px 0 0; padding: 18px; border: 1px dashed var(--border); border-radius: 10px; color: var(--muted); font-size: 12px; line-height: 1.8; }
.rule-details { margin-top: 12px; }
.rule-details > summary { color: var(--blue); font-size: 12px; cursor: pointer; }
.holdout-state { color: var(--text); font-weight: 600; }
.limitations-card { margin-top: 24px; }
@media (max-width: 1000px) {
  .setting-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .method-card, .observation-card, .limitations-card { padding: 16px; border-radius: 12px; }
  .setting-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 10px; }
  .setting-grid label:last-child { grid-column: 1 / -1; }
  .summary-grid { gap: 10px; }
  .summary-card { padding: 14px; }
  .summary-card strong { font-size: 22px; }
  .summary-card .compact-metric, .status-card strong { font-size: 16px; }
  .stage-grid { grid-template-columns: 1fr; gap: 8px; }
  .result-section { margin-top: 22px; }
  .waiting, .empty-state { padding: 24px 16px; }
  th, td { padding: 12px; }
}
</style>
