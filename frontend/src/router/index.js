import { createRouter, createWebHistory } from 'vue-router'
import PortfolioLayout from '@/views/PortfolioLayout.vue'
import { useAuthStore } from '@/stores/auth'
import { safeReturnPath } from '@/utils/navigation'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
    },
    {
      path: '/',
      component: PortfolioLayout,
      meta: { requiresAuth: true },
      redirect: '/overview',
      children: [
        {
          path: 'overview',
          name: 'overview',
          component: () => import('@/views/OverviewView.vue'),
        },
        {
          path: 'stats',
          name: 'stats',
          component: () => import('@/views/StatsView.vue'),
        },
        {
          path: 'holdings',
          name: 'holdings',
          component: () => import('@/views/HoldingsView.vue'),
        },
        {
          path: 'trades',
          name: 'trades',
          component: () => import('@/views/TradesView.vue'),
        },
        {
          path: 'prices',
          redirect: '/holdings',
        },
        {
          path: 'analysis',
          name: 'analysis',
          component: () => import('@/views/AnalysisView.vue'),
        },
        {
          path: 'research',
          name: 'research',
          component: () => import('@/views/ResearchView.vue'),
        },
        {
          path: 'reports',
          name: 'reports',
          component: () => import('@/views/ReportsView.vue'),
        },
        {
          path: 'review',
          name: 'review',
          component: () => import('@/views/ReviewView.vue'),
        },
        {
          path: 'strategy',
          name: 'strategy',
          component: () => import('@/views/StrategyView.vue'),
        },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/overview' },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  await auth.checkSession({ force: true })
  if (to.meta.requiresAuth && !auth.authenticated) {
    return { name: 'login', query: { redirect: safeReturnPath(to.fullPath) } }
  }
  if (to.name === 'login' && auth.authenticated) return safeReturnPath(to.query.redirect)
})

export default router
