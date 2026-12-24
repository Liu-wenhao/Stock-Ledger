<script setup>
import { computed, onMounted, ref } from 'vue'
import dayjs from 'dayjs'
import { message } from 'ant-design-vue'
import { ReloadOutlined } from '@ant-design/icons-vue'
import { fetchReport, fetchReports, generateReport } from '@/api/reports'
import { renderReportMarkdown } from '@/utils/reportMarkdown'

const list = ref([])
const current = ref(null)
const selected = ref('')
const loading = ref(true)
const detailLoading = ref(false)
const generating = ref(false)
const error = ref('')

const html = computed(() => renderReportMarkdown(current.value?.markdown || ''))
const statusText = computed(() => {
  const status = current.value?.status
  if (status === 'ok') return '已生成'
  if (status === 'failed') return '生成失败'
  return status || ''
})

function stamp(value) {
  if (!value) return ''
  const parsed = dayjs(value)
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm') : String(value).slice(0, 16)
}

async function openReport(reportDate) {
  selected.value = reportDate
  detailLoading.value = true
  error.value = ''
  try {
    current.value = await fetchReport(reportDate)
  } catch (exception) {
    error.value = exception?.response?.data?.detail || '报告没有打开'
    current.value = null
  } finally {
    detailLoading.value = false
  }
}

async function loadList() {
  loading.value = true
  error.value = ''
  try {
    list.value = await fetchReports()
    const today = dayjs().format('YYYY-MM-DD')
    const pick = list.value.find((item) => String(item.report_date).slice(0, 10) === today) || list.value[0]
    if (pick) await openReport(String(pick.report_date).slice(0, 10))
    else current.value = null
  } catch (exception) {
    error.value = exception?.response?.data?.detail || '报告列表没有加载'
  } finally {
    loading.value = false
  }
}

async function regenerate() {
  if (generating.value) return
  generating.value = true
  try {
    const row = await generateReport()
    const reportDate = String(row.report_date).slice(0, 10)
    await loadList()
    await openReport(reportDate)
    if (row.status === 'failed') message.error(row.message || '报告没有生成')
    else message.success('今日报告已更新')
  } catch (exception) {
    message.error(exception?.response?.data?.detail || exception?.message || '报告没有生成')
  } finally {
    generating.value = false
  }
}

onMounted(loadList)
</script>

<template>
  <div class="reports-view">
    <header class="reports-head">
      <div>
        <h2>日报</h2>
        <p>每个上海时间早上 8 点，用美股、港股、A股的当前持仓生成一份收盘报告。</p>
      </div>
      <a-button type="primary" :loading="generating" @click="regenerate">
        <ReloadOutlined /> 重新生成
      </a-button>
    </header>

    <a-alert v-if="error" type="error" show-icon :message="error" class="reports-alert" />

    <a-spin :spinning="loading">
      <div class="reports-body">
        <aside class="reports-dates">
          <button
            v-for="item in list"
            :key="item.report_date"
            type="button"
            class="reports-date"
            :class="{ active: selected === String(item.report_date).slice(0, 10), failed: item.status === 'failed' }"
            @click="openReport(String(item.report_date).slice(0, 10))"
          >
            <b>{{ String(item.report_date).slice(0, 10) }}</b>
            <span>{{ item.status === 'failed' ? '失败' : '已生成' }}</span>
          </button>
          <p v-if="!loading && !list.length" class="reports-empty">还没有报告。8 点后会自动生成，也可以现在生成今天的。</p>
        </aside>

        <article class="reports-article">
          <a-spin :spinning="detailLoading">
            <template v-if="current">
              <div class="reports-meta">
                <span>{{ statusText }}</span>
                <span v-if="current.generated_at">{{ stamp(current.generated_at) }}</span>
                <span v-if="current.model">{{ current.model }}</span>
              </div>
              <a-alert
                v-if="current.status === 'failed'"
                type="warning"
                show-icon
                :message="current.message || '这一天没有生成成功'"
                class="reports-alert"
              />
              <div v-if="html" class="reports-markdown" v-html="html"></div>
              <p v-else-if="current.status !== 'failed'" class="reports-empty">这一天没有正文。</p>
            </template>
            <p v-else-if="!loading" class="reports-empty">选择左侧日期，或生成今天的报告。</p>
          </a-spin>
        </article>
      </div>
    </a-spin>
  </div>
</template>

<style scoped>
.reports-view { display: grid; gap: 14px; width: 100%; max-width: 980px; min-width: 0; }
.reports-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-end; }
.reports-head h2 { margin: 0; font-size: 22px; font-weight: 650; letter-spacing: 0.01em; }
.reports-head p { margin: 6px 0 0; max-width: 42em; color: var(--muted); font-size: 13px; line-height: 1.6; }
.reports-alert { margin: 0; }
.reports-body { display: grid; gap: 12px; min-width: 0; }
.reports-dates {
  display: flex; gap: 8px; overflow-x: auto; padding-bottom: 2px;
  scroll-snap-type: x proximity;
}
.reports-date {
  flex: 0 0 auto; scroll-snap-align: start;
  display: flex; flex-direction: column; gap: 2px; min-width: 112px; min-height: 52px;
  padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px;
  background: var(--panel); color: var(--text); text-align: left; cursor: pointer;
}
.reports-date.active { border-color: var(--blue); background: var(--chip); }
.reports-date.failed span { color: var(--red); }
.reports-date b { font-weight: 650; font-variant-numeric: tabular-nums; }
.reports-date span { color: var(--muted); font-size: 12px; }
.reports-article {
  min-width: 0; max-width: 100%; min-height: 240px; padding: 8px 0 18px;
}
.reports-meta { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 12px; }
.reports-meta span {
  padding: 3px 8px; border-radius: 999px; background: var(--chip); color: var(--muted); font-size: 12px;
}
.reports-empty { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
.reports-markdown { display: grid; gap: 12px; min-width: 0; max-width: 100%; }
.reports-markdown :deep(.report-section) {
  min-width: 0; max-width: 100%; padding: 14px 16px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel);
  overflow-wrap: anywhere;
}
.reports-markdown :deep(.report-section.is-action) {
  border-color: color-mix(in srgb, var(--teal) 45%, var(--border));
  background: color-mix(in srgb, var(--teal) 8%, var(--panel));
}
.reports-markdown :deep(.report-section.is-risk) {
  border-color: color-mix(in srgb, var(--red) 35%, var(--border));
}
.reports-markdown :deep(h3) { margin: 0 0 10px; font-size: 16px; font-weight: 700; line-height: 1.4; }
.reports-markdown :deep(.is-action h3) { color: var(--teal); }
.reports-markdown :deep(p),
.reports-markdown :deep(li) { overflow-wrap: anywhere; }
.reports-markdown :deep(p) { margin: 0 0 10px; line-height: 1.75; }
.reports-markdown :deep(p:last-child),
.reports-markdown :deep(ul:last-child),
.reports-markdown :deep(ol:last-child) { margin-bottom: 0; }
.reports-markdown :deep(ul),
.reports-markdown :deep(ol) { margin: 0 0 10px; padding-left: 1.2em; line-height: 1.75; }
.reports-markdown :deep(li + li) { margin-top: 6px; }
.reports-markdown :deep(strong) { font-weight: 750; }
.reports-markdown :deep(.report-cards) { display: none; }
.reports-markdown :deep(.table-scroll) {
  max-width: 100%; overflow-x: auto; margin: 0 0 12px; -webkit-overflow-scrolling: touch;
}
.reports-markdown :deep(table) {
  width: 100%; min-width: 680px; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums;
}
.reports-markdown :deep(th),
.reports-markdown :deep(td) {
  padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; white-space: nowrap;
}
.reports-markdown :deep(td:last-child) { white-space: normal; min-width: 140px; }
.reports-markdown :deep(th) { color: var(--muted); font-weight: 650; background: var(--chip); }
.reports-markdown :deep(td.is-up),
.reports-markdown :deep(dd.is-up) { color: var(--green); font-weight: 650; }
.reports-markdown :deep(td.is-down),
.reports-markdown :deep(dd.is-down) { color: var(--red); font-weight: 650; }
@media (max-width: 720px) {
  .reports-view { gap: 10px; }
  .reports-head { flex-direction: column; align-items: stretch; }
  .reports-head h2 { font-size: 20px; }
  .reports-head :deep(.ant-btn) { width: 100%; min-height: 40px; }
  .reports-date { min-height: 48px; }
  .reports-markdown :deep(.report-section) { padding: 12px; border-radius: 10px; }
  .reports-markdown :deep(h3) { font-size: 15px; }
  .reports-markdown :deep(p),
  .reports-markdown :deep(li) { font-size: 14px; }
  .reports-markdown :deep(.table-scroll) { display: none; }
  .reports-markdown :deep(.report-cards) { display: grid; gap: 8px; }
  .reports-markdown :deep(.report-card) {
    padding: 10px 12px; border-radius: 10px; background: var(--bg); border: 1px solid var(--border);
  }
  .reports-markdown :deep(.report-card h4) { margin: 0 0 8px; font-size: 14px; line-height: 1.45; overflow-wrap: anywhere; }
  .reports-markdown :deep(.report-card dl) { display: grid; gap: 6px; margin: 0; }
  .reports-markdown :deep(.report-card div) { display: grid; grid-template-columns: 5.5em 1fr; gap: 8px; align-items: start; }
  .reports-markdown :deep(.report-card dt) { color: var(--muted); font-size: 12px; }
  .reports-markdown :deep(.report-card dd) { margin: 0; font-size: 13px; line-height: 1.45; overflow-wrap: anywhere; }
}
</style>
