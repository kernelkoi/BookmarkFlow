import { createRouter, createWebHistory } from 'vue-router'

export const router = createRouter({
  // The backend serves index.html for every path outside /api and /agent.
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/resources?view=all' },
    { path: '/workspace', redirect: '/resources?view=all' },
    {
      path: '/resources',
      name: 'resources',
      component: () => import('../views/ResourcesView.vue'),
      // Keep the tree mounted when moving between tools, including lazy source branches.
      children: [
        { path: '/import', name: 'import', component: () => import('../views/WorkspaceView.vue') },
        { path: '/history', name: 'history', component: () => import('../views/WorkspaceView.vue') },
        { path: '/monitors', name: 'monitors', component: () => import('../views/MonitorsView.vue') },
      ],
    },
    {
      path: '/notifications',
      name: 'notifications',
      redirect: () => ({ path: '/monitors', query: { tab: 'updates' } }),
    },
    {
      path: '/search',
      name: 'search',
      redirect: (to) => {
        const q = typeof to.query.q === 'string' ? to.query.q.trim() : ''
        return { path: '/resources', query: q ? { view: 'all', q } : { view: 'all' } }
      },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
