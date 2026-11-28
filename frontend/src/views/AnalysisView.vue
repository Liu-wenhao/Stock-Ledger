<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { fetchBenchmarks, fetchMonthlyReturns, fetchProfitSeries } from '@/api/portfolio'
import { useTheme } from '@/composables/useTheme'
import { usePortfolioStore } from '@/stores/portfolio'
import { pnlClass, toNumber } from '@/utils/format'
import {
  axisLabelStyle,
  axisLineStyle,
  moneyAxisFormatter,
  noSplitLine,
  pctAxisFormatter,
  zeroMarkLine,
} from '@/utils/chart'

const store = usePortfolioStore()
const { isDark } = useTheme()
const currency = computed(() => ({ us: 'USD', cn: 'CNY', hk: 'HKD' }[store.market]))
const range = ref('3M')
const monthly = ref({ items: [], benchmark: 'QQQ' })
const profit = ref({ points: [], ranges: [] })
const barRef = ref(null)
const lineRef = ref(null)
const benchmarks = ref(null)
const dataLoading = ref(false)
const benchmarkLoading = ref(false)
const analysisError = ref('')
const benchmarkError = ref('')
const fxDirection = ref('cny_usd')
const chartSelection = ref({})
const defaultRanges = [
  { key: '1W', label: '1周' }, { key: '1M', label: '1个月' },
  { key: '3M', label: '3个月' }, { key: '6M', label: '6个月' },
  { key: 'YTD', label: '今年' }, { key: '1Y', label: '1年' },
  { key: 'ALL', label: '全部' },
]
const rangeOptions = computed(() => profit.value.ranges?.length ? profit.value.ranges : defaultRanges)
const benchmarkColors = {
  portfolio: '#2962ff', qqq: '#67e8f9', sp500: '#14977d', treasury: '#94a3b8',
  gold: '#d4a11e', bitcoin: '#f97316', fx: '#a77ce6',
}
const benchmarkDefinitions = [
  { key: 'sp500', label: '标普500' },
  { key: 'treasury', label: '3个月美债（无风险估算）' },
  { key: 'gold', label: '黄金（GLD ETF代理）' },
  { key: 'bitcoin', label: '比特币' },
  { key: 'fx', label: '美元兑人民币' },
]
const benchmarkChartLabels = { treasury: '3个月美债', gold: '黄金' }
let loadToken = 0
let benchmarkToken = 0
let barChart
let lineChart

function chartPalette() {
  return isDark.value
    ? { ink: '#d1d4dc', muted: '#868b96', border: '#363a45', panel: '#1e222d' }
    : { ink: '#131722', muted: '#787b86', border: '#e0e3eb', panel: '#fff' }
}

function returnNumber(value) {
  if (value == null || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function displayReturn(value) {
  const number = returnNumber(value)
  return number == null ? '—' : `${number > 0 ? '+' : ''}${number.toFixed(2)}%`
}

function inverseReturn(value) {
  const number = returnNumber(value)
  return number == null || number <= -100 ? null : (1 / (1 + number / 100) - 1) * 100
}

const comparisonSeries = computed(() => benchmarkDefinitions.map((definition) => {
  const item = benchmarks.value?.series?.find((series) => series.key === definition.key) || definition
  if (item.key !== 'fx' || fxDirection.value !== 'cny_usd') return item
  return {
    ...item,
    label: '人民币兑美元',
    return_percent: inverseReturn(item.return_percent),
    points: (item.points || []).map((point) => ({ ...point, return_percent: inverseReturn(point.return_percent) })),
    note: 'CNY/USD：每元人民币可兑换的美元；由 USD/CNY 取倒数，正收益代表人民币升值。',
  }
}))

function monthlyReturn(points, start, end) {
  const startReturn = returnNumber(points.get(start))
  const endReturn = returnNumber(points.get(end))
  if (startReturn == null || endReturn == null || startReturn <= -100) return null
  return (1 + endReturn / 100) / (1 + startReturn / 100) * 100 - 100
}

const monthlyBenchmarks = computed(() => comparisonSeries.value.map((item) => {
  const points = new Map((item.points || []).map((point) => [point.date, point.return_percent]))
  return {
    ...item,
    values: (monthly.value.items || []).map((month) => monthlyReturn(points, month.start_date, month.end_date)),
  }
}))

const monthlyChartSeries = computed(() => {
  const items = monthly.value.items || []
  const benchmark = monthly.value.benchmark || 'QQQ'
  return [
    {
      key: 'portfolio', name: '投资组合', detail: `投资组合（${currency.value}）`,
      unit: currency.value, values: items.map((item) => returnNumber(item.portfolio_percent)),
      color: benchmarkColors.portfolio,
    },
    {
      key: 'qqq', name: benchmark, detail: benchmark,
      values: items.map((item) => returnNumber(item.benchmark_percent)),
      color: benchmarkColors.qqq,
    },
    ...monthlyBenchmarks.value.map((item) => ({
      key: item.key, name: benchmarkChartLabels[item.key] || item.label, detail: item.label,
      values: item.values, color: benchmarkColors[item.key],
    })),
  ]
})

const chartDateRange = computed(() => {
  const items = monthly.value.items || []
  const start = items[0]?.start_date
  const end = items[items.length - 1]?.end_date
  return start && end ? `${start} — ${end}` : ''
})

function toggleChartSeries(item) {
  const selected = chartSelection.value[item.key] !== false
  chartSelection.value = { ...chartSelection.value, [item.key]: !selected }
  barChart?.dispatchAction({ type: selected ? 'legendUnSelect' : 'legendSelect', name: item.name })
}

function completedThrough() {
  const through = new Date()
  through.setUTCDate(through.getUTCDate() - 1)
  return through.toISOString().slice(0, 10)
}

function benchmarkParams() {
  const items = monthly.value.items || []
  const start = items[0]?.start_date
  const end = items[items.length - 1]?.end_date
  return start && end ? { start, end } : null
}

async function loadBenchmarks() {
  if (dataLoading.value) return
  const params = benchmarkParams()
  if (!params) return
  const token = ++benchmarkToken
  benchmarkLoading.value = true
  benchmarkError.value = ''
  try {
    const result = await fetchBenchmarks(params)
    if (token !== benchmarkToken) return
    benchmarks.value = result
    await nextTick()
    renderBar()
  } catch (exception) {
    if (token === benchmarkToken) {
      benchmarks.value = null
      renderBar()
      benchmarkError.value = exception?.response?.data?.detail || '基准数据加载失败，可重试；不会按零收益显示。'
    }
  } finally {
    if (token === benchmarkToken) benchmarkLoading.value = false
  }
}

function formatDateLabel(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  const month = d.getMonth() + 1
  const day = d.getDate()
  if (day === 1) return `${month}月`
  return `${day}日`
}

function formatChipMoney(v) {
  if (v == null || v === '') return null
  const n = toNumber(v)
  const abs = Math.abs(n).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  const sign = n < 0 ? '-' : ''
  return { text: `${sign}${abs}`, currency: currency.value }
}

async function load() {
  const token = ++loadToken
  benchmarkToken += 1
  dataLoading.value = true
  benchmarkLoading.value = false
  analysisError.value = ''
  benchmarkError.value = ''
  benchmarks.value = null
  monthly.value = { ...monthly.value, items: [] }
  profit.value = { ...profit.value, points: [] }
  const results = await Promise.allSettled([
    fetchMonthlyReturns({ range: range.value, end: completedThrough() }),
    fetchProfitSeries({ range: range.value }),
  ])
  if (token !== loadToken) return
  if (results[0].status === 'fulfilled') monthly.value = results[0].value
  if (results[1].status === 'fulfilled') profit.value = results[1].value
  if (results.some((result) => result.status === 'rejected')) analysisError.value = '部分账户分析数据加载失败，请刷新重试。'
  dataLoading.value = false
  await nextTick()
  if (token !== loadToken) return
  renderBar()
  renderLine()
  loadBenchmarks()
}

function renderBar() {
  if (!barRef.value) return
  if (!barChart) barChart = echarts.init(barRef.value)
  const tone = chartPalette()
  const compact = barRef.value.clientWidth <= 560
  const items = monthly.value.items || []
  const chartSeries = monthlyChartSeries.value
  const visibleMonths = compact ? 3 : Math.min(12, Math.max(3, Math.floor(barRef.value.clientWidth / 110)))
  const zoom = items.length > visibleMonths
  const zoomStart = Math.max(0, 100 - visibleMonths / items.length * 100)
  barChart.setOption(
    {
      animationDuration: 300,
      legend: {
        show: false,
        data: chartSeries.map((item) => item.name),
        selected: Object.fromEntries(chartSeries.map((item) => [item.name, chartSelection.value[item.key] !== false])),
      },
      grid: { left: 8, right: compact ? 48 : 60, top: 32, bottom: zoom ? 56 : 28 },
      tooltip: {
        trigger: 'axis',
        confine: true,
        axisPointer: { type: 'line', lineStyle: { color: tone.muted, type: 'dashed', width: 1 } },
        className: 'monthly-return-tooltip',
        backgroundColor: tone.panel,
        borderColor: tone.border,
        padding: [12, 14],
        textStyle: { color: tone.ink, fontSize: 12 },
        extraCssText: 'border-radius: 10px; max-width: calc(100% - 8px); box-shadow: 0 8px 24px rgba(0, 0, 0, 0.16);',
        formatter: (params) => {
          const index = params[0]?.dataIndex ?? 0
          const month = items[index]
          if (!month) return ''
          const encode = echarts.format.encodeHTML
          const rows = chartSeries.filter((item) => chartSelection.value[item.key] !== false).map((item) => {
            const value = item.values[index]
            const valueClass = value == null ? 'muted' : pnlClass(value)
            const unit = item.unit ? `<span class="return-tooltip-unit">${encode(item.unit)}</span>` : ''
            return `<div class="return-tooltip-row${item.key === 'portfolio' ? ' is-portfolio' : ''}">
              <span class="return-tooltip-dot" style="background:${item.color}"></span>
              <span class="return-tooltip-name">${encode(item.name)}${unit}</span>
              <strong class="return-tooltip-value ${valueClass}">${displayReturn(value)}</strong>
            </div>`
          })
          return `<div class="return-tooltip-content">
            <div class="return-tooltip-heading"><strong>${encode(month.month_key || month.month)}</strong><span>月度收益</span></div>
            <div class="return-tooltip-dates">${encode(month.start_date)} — ${encode(month.end_date)}</div>
            ${rows.join('')}
          </div>`
        },
      },
      xAxis: {
        type: 'category',
        data: items.map((item) => item.month_key || item.month),
        axisTick: { show: false },
        axisLine: { ...axisLineStyle, lineStyle: { color: tone.border } },
        axisLabel: { ...axisLabelStyle, color: tone.muted, hideOverlap: true, formatter: (value) => compact ? value.slice(2) : value },
      },
      yAxis: {
        type: 'value',
        position: 'right',
        name: '收益率',
        nameTextStyle: { color: tone.muted, fontSize: 11, align: 'right' },
        nameGap: 16,
        splitLine: noSplitLine,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { ...axisLabelStyle, color: tone.muted, formatter: pctAxisFormatter },
      },
      dataZoom: zoom ? [
        { type: 'inside', start: zoomStart, end: 100 },
        { type: 'slider', start: zoomStart, end: 100, bottom: 2, height: 18, borderColor: tone.border, backgroundColor: tone.panel, textStyle: { color: tone.muted } },
      ] : [],
      series: chartSeries.map((item, index) => ({
        name: item.name,
        type: 'bar',
        barMaxWidth: compact ? 14 : 24,
        barGap: '25%',
        barCategoryGap: '32%',
        data: item.values,
        itemStyle: { color: item.color },
        markLine: index === 0 ? { ...zeroMarkLine, lineStyle: { ...zeroMarkLine.lineStyle, color: tone.border } } : undefined,
      })),
    },
    true,
  )
}

function renderLine() {
  if (!lineRef.value) return
  if (!lineChart) lineChart = echarts.init(lineRef.value)
  const tone = chartPalette()
  const compact = window.innerWidth <= 560
  const points = profit.value.points || []
  const total = points.map((p) => toNumber(p.total_pnl))
  const realized = points.map((p) => toNumber(p.realized_pnl))
  const lastTotal = total.length ? total[total.length - 1] : null
  const lastRealized = realized.length ? realized[realized.length - 1] : null

  lineChart.setOption(
    {
      animationDuration: 300,
      legend: {
        top: 0,
        left: 0,
        itemWidth: 10,
        itemHeight: 10,
        textStyle: { color: tone.ink, fontSize: 12 },
        data: ['累计盈亏', '清仓盈亏'],
      },
      grid: { left: compact ? 2 : 8, right: compact ? 38 : 72, top: 36, bottom: compact ? 22 : 28 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: tone.panel,
        borderColor: tone.border,
        textStyle: { color: tone.ink },
        valueFormatter: (v) => moneyAxisFormatter(v),
      },
      xAxis: {
        type: 'category',
        data: points.map((p) => p.date),
        boundaryGap: false,
        axisTick: { show: false },
        axisLine: { ...axisLineStyle, lineStyle: { color: tone.border } },
        axisLabel: {
          ...axisLabelStyle, color: tone.muted,
          formatter: formatDateLabel,
          interval: Math.max(Math.floor(points.length / (compact ? 4 : 8)), 0),
        },
      },
      yAxis: {
        type: 'value',
        position: 'right',
        scale: true,
        splitLine: noSplitLine,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          ...axisLabelStyle, color: tone.muted,
          formatter: moneyAxisFormatter,
        },
      },
      series: [
        {
          name: '累计盈亏',
          type: 'line',
          smooth: 0.25,
          showSymbol: false,
          data: total,
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: 'rgba(41,98,255,0.16)' },
              { offset: 1, color: 'rgba(41,98,255,0.02)' },
            ]),
          },
          lineStyle: { color: '#2962ff', width: 2 },
          itemStyle: { color: '#2962ff' },
          markLine: { ...zeroMarkLine, lineStyle: { ...zeroMarkLine.lineStyle, color: tone.border } },
          endLabel:
            lastTotal == null || compact
              ? undefined
              : {
                  show: true,
                  formatter: () => moneyAxisFormatter(lastTotal),
                  color: '#fff',
                  backgroundColor: '#2962ff',
                  padding: [3, 6],
                  borderRadius: 3,
                  fontSize: 11,
                  fontWeight: 600,
                },
        },
        {
          name: '清仓盈亏',
          type: 'line',
          smooth: 0.25,
          showSymbol: false,
          data: realized,
          lineStyle: { color: '#22d3ee', width: 2 },
          itemStyle: { color: '#22d3ee' },
          endLabel:
            lastRealized == null || compact
              ? undefined
              : {
                  show: true,
                  formatter: () => moneyAxisFormatter(lastRealized),
                  color: '#fff',
                  backgroundColor: '#22d3ee',
                  padding: [3, 6],
                  borderRadius: 3,
                  fontSize: 11,
                  fontWeight: 600,
                },
        },
      ],
    },
    true,
  )
}

function onResize() {
  barChart?.resize()
  lineChart?.resize()
  renderBar()
  renderLine()
}

watch(fxDirection, renderBar)
watch(isDark, () => {
  renderBar()
  renderLine()
})
watch(range, load)
onMounted(() => {
  load()
  window.addEventListener('resize', onResize)
})
onUnmounted(() => {
  loadToken += 1
  benchmarkToken += 1
  window.removeEventListener('resize', onResize)
  barChart?.dispose()
  lineChart?.dispose()
  barChart = null
  lineChart = null
})
</script>

<template>
  <div class="analysis">
    <a-alert v-if="analysisError" type="error" :message="analysisError" show-icon class="analysis-error" />
    <a-spin :spinning="dataLoading">
      <section class="profitability-section">
        <div class="benchmark-heading">
          <div>
            <h2 class="section-title">投资组合盈利能力</h2>
            <p class="benchmark-subtitle">
              <span>月度收益对比</span>
              <span v-if="chartDateRange" class="benchmark-date-range">{{ chartDateRange }}</span>
            </p>
          </div>
          <div class="benchmark-actions">
            <label>汇率口径
              <select v-model="fxDirection" aria-label="汇率口径">
                <option value="usd_cny">美元兑人民币</option>
                <option value="cny_usd">人民币兑美元</option>
              </select>
            </label>
            <a-button :loading="benchmarkLoading" :disabled="dataLoading || !monthly.items?.length" @click="loadBenchmarks">刷新基准</a-button>
          </div>
        </div>
        <a-alert v-if="benchmarkError" type="error" :message="benchmarkError" show-icon class="analysis-error" />
        <a-spin :spinning="benchmarkLoading">
          <div class="benchmark-chart-panel">
            <div class="benchmark-legend-heading">
              <span>对比标的</span>
              <span>点击图例显示 / 隐藏</span>
            </div>
            <div class="benchmark-legend" role="group" aria-label="月度收益对比图例">
              <button
                v-for="item in monthlyChartSeries"
                :key="item.key"
                type="button"
                class="benchmark-legend-item"
                :class="{ inactive: chartSelection[item.key] === false }"
                :aria-pressed="chartSelection[item.key] !== false"
                :aria-label="`${chartSelection[item.key] === false ? '显示' : '隐藏'}${item.detail}`"
                :title="item.detail"
                @click="toggleChartSeries(item)"
              >
                <span class="benchmark-legend-dot" :style="{ background: item.color }" aria-hidden="true" />
                <span>{{ item.name }}</span>
                <span v-if="item.unit" class="benchmark-legend-unit">{{ item.unit }}</span>
              </button>
            </div>
            <div ref="barRef" class="chart-box bar-chart" />
            <p v-if="!dataLoading && !monthly.items?.length" class="benchmark-empty">所选区间没有可用的已完成账本净值。</p>
          </div>
        </a-spin>
        <div v-if="benchmarks" class="benchmark-status">
          <span v-for="item in monthlyBenchmarks.filter((series) => series.values.some((value) => value == null))" :key="item.key">
            {{ item.label }}：{{ item.values.every((value) => value == null) ? '缺少有效历史数据' : '部分月份数据缺失' }}
          </span>
        </div>
        <p class="benchmark-note">组合为 {{ currency }} 账本净值变动（含出入金）；QQQ、标普500、黄金及比特币为美元收益，未做币种换算。</p>
        <details class="benchmark-details">
          <summary>收益口径与数据来源</summary>
          <p class="benchmark-note">按各月实际起止日比较收益，首尾不足整月按实际区间计算。缺失数据留空，不填成零收益。</p>
          <p class="benchmark-note">3个月美债按已发布年化利率逐日复利折算同期收益，不是年化利率本身；黄金使用 GLD ETF代理。{{ fxDirection === 'usd_cny' ? 'USD/CNY 正收益表示美元升值、人民币贬值。' : 'CNY/USD 正收益表示人民币升值、美元贬值。' }}</p>
          <div v-if="benchmarks" class="benchmark-sources">
            <details v-for="item in comparisonSeries" :key="item.key">
              <summary>{{ item.label }} · {{ item.source }}</summary>
              <p>{{ item.note }}</p>
            </details>
          </div>
        </details>
      </section>

      <h2 class="section-title profit-title">获利</h2>
      <div ref="lineRef" class="chart-box line-chart" />
      <div class="profit-ranges">
        <button
          v-for="item in rangeOptions"
          :key="item.key"
          type="button"
          class="profit-chip"
          :class="{ active: range === item.key }"
          @click="range = item.key"
        >
          <div class="chip-label">{{ item.label }}</div>
          <div v-if="formatChipMoney(item.pnl)" class="chip-value" :class="pnlClass(item.pnl)">
            <span class="chip-num">{{ formatChipMoney(item.pnl).text }}</span>
            <span class="chip-ccy">{{ formatChipMoney(item.pnl).currency }}</span>
          </div>
          <div v-else class="chip-value muted">—</div>
        </button>
      </div>
    </a-spin>
  </div>
</template>

<style scoped>
.analysis {
  padding-top: 4px;
}

.analysis-error { margin-bottom: 12px; }
.benchmark-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 16px;
}
.benchmark-subtitle {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.7;
}
.benchmark-date-range { font-variant-numeric: tabular-nums; }
.benchmark-actions { display: flex; align-items: center; gap: 10px; }
.benchmark-actions label { color: var(--muted); font-size: 12px; }
.benchmark-actions select {
  margin-left: 6px;
  padding: 6px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel);
  color: var(--text);
}
.benchmark-chart-panel {
  min-width: 0;
  padding: 14px 16px 8px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
}
.benchmark-legend-heading {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
  color: var(--muted);
  font-size: 11px;
}
.benchmark-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
.benchmark-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 32px;
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
  font-size: 12px;
  line-height: 1.5;
  cursor: pointer;
  transition: background 0.15s ease, opacity 0.15s ease;
}
.benchmark-legend-item:hover { background: var(--chip); }
.benchmark-legend-item.inactive { opacity: 0.45; }
.benchmark-legend-item.inactive .benchmark-legend-dot { filter: grayscale(1); }
.benchmark-legend-dot {
  width: 8px;
  height: 8px;
  flex: 0 0 8px;
  border-radius: 2px;
}
.benchmark-legend-unit { color: var(--muted); font-size: 10px; }
.benchmark-details { margin-top: 10px; color: var(--muted); font-size: 12px; }
.benchmark-details > summary { width: fit-content; cursor: pointer; }
.benchmark-status { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 12px; color: #d9852a; font-size: 12px; }
.benchmark-empty { margin: 0; padding: 12px; text-align: center; color: var(--muted); }
.benchmark-note { margin: 10px 0 0; color: var(--muted); font-size: 12px; line-height: 1.7; }
.benchmark-sources { display: grid; gap: 6px; margin: 12px 0 0; color: var(--muted); font-size: 12px; }
.benchmark-sources summary { cursor: pointer; }
.benchmark-sources p { margin: 6px 0 0; line-height: 1.7; }

:deep(.return-tooltip-content) {
  width: min(244px, calc(100vw - 100px));
  white-space: normal;
  font-family: inherit;
}
:deep(.return-tooltip-heading) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
:deep(.return-tooltip-heading strong) { font-size: 14px; color: var(--text); }
:deep(.return-tooltip-heading > span) { color: var(--muted); font-size: 11px; }
:deep(.return-tooltip-dates) {
  margin: 3px 0 10px;
  color: var(--muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
:deep(.return-tooltip-row) {
  display: grid;
  grid-template-columns: 8px minmax(0, 1fr) max-content;
  align-items: center;
  gap: 8px;
  padding: 5px 0;
  line-height: 1.5;
}
:deep(.return-tooltip-row.is-portfolio) {
  margin-bottom: 4px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
  font-weight: 600;
}
:deep(.return-tooltip-dot) { width: 8px; height: 8px; border-radius: 2px; }
:deep(.return-tooltip-name) { color: var(--text); }
:deep(.return-tooltip-unit) { margin-left: 5px; color: var(--muted); font-size: 10px; font-weight: 400; }
:deep(.return-tooltip-value) { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; font-weight: 600; }

.section-title {
  margin: 0 0 8px;
  font-size: 18px;
  font-weight: 700;
  color: var(--text);
  line-height: 1.3;
}

.profit-title {
  margin-top: 28px;
}

.chart-box {
  width: 100%;
}

.bar-chart {
  height: 320px;
}

.line-chart {
  height: 320px;
}

.profit-ranges {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 8px;
  margin-top: 12px;
}

.profit-chip {
  border: none;
  background: transparent;
  border-radius: 8px;
  padding: 12px 8px;
  text-align: center;
  cursor: pointer;
  transition: background 0.15s ease;
}

.profit-chip:hover {
  background: var(--chip);
}

.profit-chip.active {
  background: var(--chip);
}

.chip-label {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.35;
}

.chip-value {
  margin-top: 6px;
  font-weight: 700;
  font-size: 13px;
  line-height: 1.3;
}

.chip-num {
  font-size: 13px;
}

.chip-ccy {
  margin-left: 3px;
  font-size: 11px;
  font-weight: 600;
}

.muted {
  color: var(--muted);
}

@media (max-width: 800px) {
  .profit-ranges {
    grid-template-columns: 1fr 1fr;
  }
}

@media (max-width: 560px) {
  .analysis {
    padding-top: 0;
  }
  .benchmark-actions { flex-wrap: wrap; }
  .benchmark-heading { gap: 10px; margin-bottom: 12px; }
  .benchmark-subtitle { font-size: 11px; gap: 2px 8px; }
  .benchmark-actions { width: 100%; justify-content: space-between; gap: 8px; }
  .benchmark-chart-panel { padding: 12px 10px 6px; }
  .benchmark-legend { gap: 6px; }
  .benchmark-legend-item { padding: 5px 8px; gap: 6px; }

  .section-title {
    font-size: 16px;
  }

  .profit-title {
    margin-top: 22px;
  }

  .bar-chart {
    height: 290px;
  }

  .line-chart {
    height: 270px;
  }

  .profit-ranges {
    gap: 6px;
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }

  .profit-chip {
    padding: 9px 6px;
    border: 1px solid var(--border);
  }

  .profit-chip.active {
    border-color: #c7d2fe;
  }
}
</style>
