<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import dayjs from 'dayjs'
import { Modal, message } from 'ant-design-vue'
import {
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  PlusOutlined,
  UploadOutlined,
} from '@ant-design/icons-vue'
import {
  bookDividends,
  deleteTrade,
  exportTradesUrl,
  fetchPendingDividends,
  fetchTrades,
  importTrades,
} from '@/api/portfolio'
import SymbolCell from '@/components/SymbolCell.vue'
import TradeFormModal from '@/components/TradeFormModal.vue'
import { formatMoney, formatQty } from '@/utils/format'
import { useTableScrollY } from '@/composables/useTableScroll'

const emit = defineEmits(['changed'])
const route = useRoute()
const router = useRouter()
const sideGroup = ref('trades')
const keyword = ref('')
const sideType = ref('')
const loading = ref(false)
const rows = ref([])
const modalOpen = ref(false)
const editRecord = ref(null)
const initialTradeValues = ref(null)
const highlightId = ref(null)
const pendingLoading = ref(false)
const pendingRows = ref([])
const pendingChecked = ref([])
const pendingAmounts = ref({})
const booking = ref(false)
const tableScrollY = useTableScrollY(420)
const viewportWidth = ref(window.innerWidth)

const pagination = reactive({
  current: 1,
  pageSize: 20,
  showSizeChanger: true,
  showTotal: (total) => `共 ${total} 条`,
  pageSizeOptions: ['10', '20', '50', '100'],
})

const tableScroll = computed(() => ({
  x: viewportWidth.value <= 560 ? 860 : 1100,
  y: viewportWidth.value <= 560 ? undefined : tableScrollY.value,
}))

const SIDE_LABELS = {
  Buy: '买入',
  Sell: '卖出',
  Dividend: '股息',
  Bonus: '送转',
  Deposit: '入金',
  Withdrawal: '出金',
}

const SIDE_COLORS = {
  Buy: 'success',
  Sell: 'error',
  Deposit: 'processing',
  Withdrawal: 'warning',
  Dividend: 'cyan',
  Bonus: 'purple',
}

const typeOptions = computed(() => {
  if (sideGroup.value === 'dividends') {
    return [
      { value: '', label: '全部类型' },
      { value: 'Dividend', label: '股息' },
      { value: 'Bonus', label: '送转' },
    ]
  }
  return [
    { value: '', label: '全部类型' },
    { value: 'Buy', label: '买入' },
    { value: 'Sell', label: '卖出' },
    { value: 'Deposit', label: '入金' },
    { value: 'Withdrawal', label: '出金' },
  ]
})

const baseColumns = [
  { title: '商品代码', key: 'symbol', dataIndex: 'symbol', minWidth: 160, fixed: 'left' },
  { title: '类型', key: 'side', dataIndex: 'side', width: 100 },
  { title: '日期', key: 'closing_time', dataIndex: 'closing_time', width: 180 },
  { title: '价格', key: 'fill_price', dataIndex: 'fill_price', align: 'right' },
  { title: '数量', key: 'qty', dataIndex: 'qty', align: 'right' },
  { title: '手续费', key: 'commission', dataIndex: 'commission', align: 'right' },
  { title: '总额', key: 'total', dataIndex: 'total', align: 'right' },
  { title: '笔记', key: 'notes', dataIndex: 'notes' },
  { title: '操作', key: 'actions', width: 130, align: 'center' },
]

const compactColumnWidths = {
  symbol: 136,
  side: 72,
  closing_time: 128,
  fill_price: 88,
  qty: 70,
  commission: 84,
  total: 88,
  notes: 108,
  actions: 96,
}

const columns = computed(() => {
  if (viewportWidth.value > 560) return baseColumns
  return baseColumns.map((column) => {
    const width = compactColumnWidths[column.key]
    return width
      ? {
          ...column,
          width,
          minWidth: undefined,
          fixed: column.key === 'symbol' ? undefined : column.fixed,
        }
      : column
  })
})

function resetPage() {
  pagination.current = 1
}

async function load() {
  loading.value = true
  try {
    rows.value = await fetchTrades({
      side_group: sideGroup.value,
      q: keyword.value || undefined,
      side: sideType.value || undefined,
    })
  } finally {
    loading.value = false
  }
}

function onTabChange() {
  sideType.value = ''
  resetPage()
  load()
}

function onTableChange(pag) {
  pagination.current = pag.current
  pagination.pageSize = pag.pageSize
}

function openCreate(values = null) {
  editRecord.value = null
  initialTradeValues.value = values ? { ...values } : null
  modalOpen.value = true
}

function queryText(value) {
  return Array.isArray(value) ? String(value[0] ?? '') : String(value ?? '')
}

async function openPrefilledTrade() {
  const query = route.query
  if (queryText(query.new) !== '1') return

  const symbol = queryText(query.symbol)
  const side = queryText(query.side) === 'Sell' ? 'Sell' : 'Buy'
  const qty = Number(queryText(query.qty))
  const price = Number(queryText(query.price))

  if (sideGroup.value !== 'trades') {
    sideGroup.value = 'trades'
    await load()
  }
  sideType.value = ''
  resetPage()

  openCreate({
    side,
    symbol,
    qty: Number.isFinite(qty) && qty > 0 ? qty : null,
    fill_price: Number.isFinite(price) && price >= 0 ? price : null,
    notes: queryText(query.notes),
  })

  const remaining = { ...query }
  delete remaining.new
  delete remaining.side
  delete remaining.symbol
  delete remaining.qty
  delete remaining.price
  delete remaining.notes
  await router.replace({ name: 'trades', query: remaining })
}

function openEdit(record) {
  editRecord.value = record
  modalOpen.value = true
}

function customRow(record) {
  return {
    class: record.id === highlightId.value ? 'trade-row-highlight' : undefined,
  }
}

async function focusTradeById(rawId) {
  const id = Number(rawId)
  if (!Number.isFinite(id) || id <= 0) return

  keyword.value = ''
  sideType.value = ''

  // Probe both tabs so we land on the correct list
  let record = null
  for (const group of ['trades', 'dividends']) {
    sideGroup.value = group
    await load()
    record = rows.value.find((r) => Number(r.id) === id) || null
    if (record) break
  }
  if (!record) {
    message.warning('未找到该交易')
    await router.replace({ name: 'trades', query: {} })
    return
  }

  const wantGroup = ['Dividend', 'Bonus'].includes(record.side) ? 'dividends' : 'trades'
  if (sideGroup.value !== wantGroup) {
    sideGroup.value = wantGroup
    await load()
    record = rows.value.find((r) => Number(r.id) === id) || record
  }

  const idx = rows.value.findIndex((r) => Number(r.id) === id)
  if (idx >= 0) {
    pagination.current = Math.floor(idx / pagination.pageSize) + 1
  }
  highlightId.value = id
  openEdit(record)
  await router.replace({ name: 'trades', query: {} })
  await nextTick()
  document.querySelector('.trade-row-highlight')?.scrollIntoView({ block: 'center', behavior: 'smooth' })
}

function onRemove(record) {
  Modal.confirm({
    title: '移除交易？',
    content: '此操作不可撤销',
    okType: 'danger',
    async onOk() {
      await deleteTrade(record.id)
      message.success('已移除')
      await load()
      emit('changed')
    },
  })
}

async function onUpload(file) {
  const res = await importTrades(file)
  message.success(`已导入 ${res.imported} 条（替换 ${res.deleted} 条）`)
  resetPage()
  await load()
  emit('changed')
  return false
}

function onSaved() {
  load()
  emit('changed')
}

function pendingKindLabel(kind) {
  return kind === 'bonus' ? '送转' : '现金'
}

function pendingStatusLabel(record) {
  if (record.status === 'booked') return '已入账'
  if (record.status === 'waiting') return record.message || '未到入账日'
  if (record.status === 'unverified') return record.message || '待核验'
  return '待确认'
}

async function findDividends() {
  pendingLoading.value = true
  try {
    const rows = await fetchPendingDividends()
    pendingRows.value = rows
    pendingChecked.value = rows.filter((row) => row.bookable).map((row) => row.key)
    const amounts = {}
    for (const row of rows) {
      if (row.kind === 'cash' && row.cash_amount != null) amounts[row.key] = Number(row.cash_amount)
    }
    pendingAmounts.value = amounts
    if (!rows.length) message.info('没有找到待确认的分红或送转')
  } catch (error) {
    message.error(error?.response?.data?.detail || '查找分红失败')
  } finally {
    pendingLoading.value = false
  }
}

async function confirmDividends() {
  const items = pendingRows.value
    .filter((row) => pendingChecked.value.includes(row.key) && row.bookable)
    .map((row) => ({
      key: row.key,
      cash_amount: row.kind === 'cash' ? pendingAmounts.value[row.key] : undefined,
    }))
  if (!items.length) {
    message.warning('请勾选要入账的分红或送转')
    return
  }
  booking.value = true
  try {
    const result = await bookDividends(items)
    message.success(`已入账 ${result.booked.length} 条`)
    await load()
    await findDividends()
    emit('changed')
  } catch (error) {
    message.error(error?.response?.data?.detail || '入账失败')
  } finally {
    booking.value = false
  }
}

function onViewportResize() {
  viewportWidth.value = window.innerWidth
}

watch(sideType, () => {
  resetPage()
  load()
})

watch(
  () => route.query.editId,
  async (editId) => {
    if (editId) await focusTradeById(editId)
  },
)

watch(
  () => route.query.new,
  async (showNew, previous) => {
    if (queryText(showNew) === '1' && showNew !== previous) await openPrefilledTrade()
  },
)

onMounted(async () => {
  window.addEventListener('resize', onViewportResize)
  await load()
  if (route.query.editId) await focusTradeById(route.query.editId)
  else await openPrefilledTrade()
})

onUnmounted(() => {
  window.removeEventListener('resize', onViewportResize)
})
</script>

<template>
  <div class="trades-view">
    <a-tabs v-model:activeKey="sideGroup" size="small" @change="onTabChange">
      <a-tab-pane key="trades" tab="交易" />
      <a-tab-pane key="dividends" tab="股息" />
    </a-tabs>

    <div class="toolbar trades-toolbar">
      <a-space class="filter-actions">
        <a-select
          v-model:value="sideType"
          class="type-select"
          :options="typeOptions"
          placeholder="类型"
        />
        <a-input-search
          v-model:value="keyword"
          placeholder="搜索商品代码"
          class="trade-search"
          allow-clear
          @search="
            () => {
              resetPage()
              load()
            }
          "
        />
      </a-space>
      <a-space class="primary-actions">
        <a-button v-if="sideGroup === 'dividends'" :loading="pendingLoading" @click="findDividends">
          查找分红
        </a-button>
        <a-button type="primary" @click="openCreate()">
          <PlusOutlined /> 添加交易
        </a-button>
        <a-upload :before-upload="onUpload" :show-upload-list="false" accept=".csv">
          <a-button>
            <UploadOutlined /> 上传
          </a-button>
        </a-upload>
        <a-button :href="exportTradesUrl">
          <DownloadOutlined /> 下载
        </a-button>
      </a-space>
    </div>

    <div v-if="sideGroup === 'dividends' && pendingRows.length" class="pending-panel">
      <div class="pending-head">
        <strong>待确认分红与送转</strong>
        <a-button type="primary" size="small" :loading="booking" @click="confirmDividends">确认入账</a-button>
      </div>
      <div class="pending-table">
        <a-table
          :columns="[
            { title: '选择', key: 'check', width: 64 },
            { title: '商品', key: 'symbol' },
            { title: '类型', key: 'kind', width: 72 },
            { title: '资格日', dataIndex: 'entitlement_date', width: 120 },
            { title: '派息日', dataIndex: 'pay_date', width: 120 },
            { title: '资格股数', key: 'eligible_qty', align: 'right' },
            { title: '每股', key: 'per_share', align: 'right' },
            { title: '现金或股数', key: 'amount', align: 'right' },
            { title: '状态', key: 'status', width: 110 },
          ]"
          :data-source="pendingRows"
          :pagination="false"
          row-key="key"
          size="small"
        >
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'check'">
              <a-checkbox
                :checked="pendingChecked.includes(record.key)"
                :disabled="!record.bookable"
                @change="(event) => {
                  pendingChecked = event.target.checked
                    ? [...pendingChecked, record.key]
                    : pendingChecked.filter((key) => key !== record.key)
                }"
              />
            </template>
            <template v-else-if="column.key === 'symbol'">
              <SymbolCell :symbol="record.symbol" :name="record.name" />
            </template>
            <template v-else-if="column.key === 'kind'">{{ pendingKindLabel(record.kind) }}</template>
            <template v-else-if="column.key === 'eligible_qty'">
              {{ record.eligible_qty == null ? '—' : formatQty(record.eligible_qty) }}
            </template>
            <template v-else-if="column.key === 'per_share'">
              {{ record.per_share == null ? '—' : record.per_share }}
            </template>
            <template v-else-if="column.key === 'amount'">
              <a-input-number
                v-if="record.kind === 'cash' && record.bookable"
                v-model:value="pendingAmounts[record.key]"
                :min="0"
                :step="0.01"
                size="small"
              />
              <span v-else-if="record.kind === 'bonus'">{{ record.bonus_qty == null ? '—' : formatQty(record.bonus_qty) }}</span>
              <span v-else>{{ record.cash_amount == null ? '—' : record.cash_amount }}</span>
            </template>
            <template v-else-if="column.key === 'status'">{{ pendingStatusLabel(record) }}</template>
          </template>
        </a-table>
      </div>
      <div class="pending-cards">
        <article v-for="record in pendingRows" :key="record.key" class="pending-card">
          <label class="pending-card-head">
            <a-checkbox
              :checked="pendingChecked.includes(record.key)"
              :disabled="!record.bookable"
              @change="(event) => {
                pendingChecked = event.target.checked
                  ? [...pendingChecked, record.key]
                  : pendingChecked.filter((key) => key !== record.key)
              }"
            />
            <SymbolCell :symbol="record.symbol" :name="record.name" />
          </label>
          <dl>
            <div><dt>类型</dt><dd>{{ pendingKindLabel(record.kind) }}</dd></div>
            <div><dt>资格日</dt><dd>{{ record.entitlement_date || '—' }}</dd></div>
            <div><dt>派息日</dt><dd>{{ record.pay_date || '—' }}</dd></div>
            <div><dt>资格股数</dt><dd>{{ record.eligible_qty == null ? '—' : formatQty(record.eligible_qty) }}</dd></div>
            <div><dt>每股</dt><dd>{{ record.per_share == null ? '—' : record.per_share }}</dd></div>
            <div>
              <dt>{{ record.kind === 'bonus' ? '送转股数' : '现金' }}</dt>
              <dd>
                <a-input-number
                  v-if="record.kind === 'cash' && record.bookable"
                  v-model:value="pendingAmounts[record.key]"
                  :min="0"
                  :step="0.01"
                  size="small"
                />
                <span v-else-if="record.kind === 'bonus'">{{ record.bonus_qty == null ? '—' : formatQty(record.bonus_qty) }}</span>
                <span v-else>{{ record.cash_amount == null ? '—' : record.cash_amount }}</span>
              </dd>
            </div>
            <div><dt>状态</dt><dd>{{ pendingStatusLabel(record) }}</dd></div>
          </dl>
        </article>
      </div>
    </div>

    <div class="mobile-scroll-hint">左右滑动查看价格、数量和操作</div>
    <a-table
      class="mobile-data-table trades-table"
      :columns="columns"
      :data-source="rows"
      :loading="loading"
      row-key="id"
      :pagination="pagination"
      :scroll="tableScroll"
      size="middle"
      :custom-row="customRow"
      @change="onTableChange"
    >
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'symbol'">
          <SymbolCell
            v-if="record.symbol"
            :symbol="record.symbol"
            :name="record.name"
            :logo-url="record.logo_url"
          />
          <span v-else class="muted">现金</span>
        </template>
        <template v-else-if="column.key === 'side'">
          <a-tag :color="SIDE_COLORS[record.side] || 'default'">
            {{ SIDE_LABELS[record.side] || record.side }}
          </a-tag>
        </template>
        <template v-else-if="column.key === 'closing_time'">
          {{ dayjs(record.closing_time).format('YYYY年M月D日 HH:mm') }}
        </template>
        <template v-else-if="column.key === 'qty'">
          {{ ['Deposit', 'Withdrawal'].includes(record.side) ? '—' : formatQty(record.qty) }}
        </template>
        <template v-else-if="column.key === 'fill_price'">
          {{ formatMoney(record.fill_price, 'USD', 4).replace(/ [A-Z]{3}$/, '') }}
        </template>
        <template v-else-if="column.key === 'commission'">
          {{ formatMoney(record.commission) }}
        </template>
        <template v-else-if="column.key === 'total'">{{ formatMoney(record.total) }}</template>
        <template v-else-if="column.key === 'actions'">
          <a-space :size="0">
            <a-button class="action-button" type="link" size="small" aria-label="编辑交易" title="编辑" @click="openEdit(record)">
              <EditOutlined />
            </a-button>
            <a-button class="action-button" type="link" size="small" danger aria-label="删除交易" title="删除" @click="onRemove(record)">
              <DeleteOutlined />
            </a-button>
          </a-space>
        </template>
      </template>
    </a-table>

    <TradeFormModal
      v-model:open="modalOpen"
      :edit-record="editRecord"
      :initial-values="initialTradeValues"
      @saved="onSaved"
    />
  </div>
</template>

<style scoped>
.type-select {
  width: 140px;
}

.trade-search {
  width: 240px;
}

.action-button {
  min-width: 40px;
}

.pending-panel {
  margin: 0 0 16px;
  padding: 12px;
  border: 1px solid #e6e8ee;
  border-radius: 10px;
  background: #fafbfe;
}

.pending-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.pending-cards {
  display: none;
}

.pending-card {
  padding: 12px;
  border: 1px solid #e6e8ee;
  border-radius: 10px;
  background: #fff;
}

.pending-card + .pending-card {
  margin-top: 8px;
}

.pending-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.pending-card dl {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px 12px;
  margin: 0;
}

.pending-card dt {
  color: #6b7280;
  font-size: 12px;
}

.pending-card dd {
  margin: 0;
}

:deep(.trade-row-highlight > td) {
  background: #e8f0fe !important;
}

@media (max-width: 800px) {
  .trades-toolbar,
  .filter-actions,
  .primary-actions {
    width: 100%;
  }

  .filter-actions,
  .primary-actions {
    display: grid;
    gap: 8px !important;
  }

  .filter-actions {
    grid-template-columns: minmax(120px, 0.8fr) minmax(180px, 1.2fr);
  }

  .primary-actions {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .filter-actions :deep(.ant-space-item),
  .primary-actions :deep(.ant-space-item),
  .primary-actions :deep(.ant-upload),
  .primary-actions :deep(.ant-btn) {
    width: 100%;
  }

  .type-select,
  .trade-search {
    width: 100%;
  }

}

@media (max-width: 560px) {
  .pending-table {
    display: none;
  }

  .pending-cards {
    display: block;
  }

  .filter-actions {
    grid-template-columns: 1fr;
  }

  .primary-actions {
    grid-template-columns: 1fr 1fr;
  }

  .primary-actions :deep(.ant-space-item:first-child) {
    grid-column: 1 / -1;
  }

  .trades-table :deep(.ant-table-cell-fix-left) {
    box-shadow: 8px 0 12px -12px rgba(19, 23, 34, 0.5);
  }
}
</style>
