import { defineStore } from 'pinia'
import { ref } from 'vue'
import { fetchSummary } from '@/api/portfolio'

const MARKET_KEY = 'ledger-market'
const AMOUNTS_KEY = 'ledger-amounts-visibility'
const MARKETS = ['us', 'cn', 'hk']

export const usePortfolioStore = defineStore('portfolio', () => {
  const saved = localStorage.getItem(MARKET_KEY)
  const summary = ref(null)
  const loading = ref(false)
  const market = ref(MARKETS.includes(saved) ? saved : 'us')
  const amountsVisible = ref(localStorage.getItem(AMOUNTS_KEY) !== 'hidden')
  let summaryVersion = 0

  function reset() {
    summaryVersion += 1
    summary.value = null
    loading.value = false
  }

  function toggleAmounts() {
    amountsVisible.value = !amountsVisible.value
    localStorage.setItem(AMOUNTS_KEY, amountsVisible.value ? 'visible' : 'hidden')
  }

  function setMarket(next) {
    if (!MARKETS.includes(next) || next === market.value) return
    market.value = next
    localStorage.setItem(MARKET_KEY, next)
    reset()
  }

  async function loadSummary({ silent = false } = {}) {
    const version = ++summaryVersion
    if (!silent) loading.value = true
    try {
      const data = await fetchSummary()
      if (version === summaryVersion) summary.value = data
    } finally {
      if (version === summaryVersion) loading.value = false
    }
  }

  const quoteTick = ref(0)

  function bumpQuoteTick() {
    quoteTick.value += 1
  }

  return {
    summary, loading, market, quoteTick, amountsVisible,
    setMarket, loadSummary, bumpQuoteTick, toggleAmounts, reset,
  }
})
