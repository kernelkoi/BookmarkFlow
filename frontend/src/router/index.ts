import { createRouter, createWebHistory } from 'vue-router'

export const router = createRouter({
  // The backend serves index.html for every path outside /api and /agent.
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/workspace' },
    { path: '/workspace', name: 'workspace', component: () => import('../views/WorkspaceView.vue') },
    { path: '/resources', name: 'resources', component: () => import('../views/ResourcesView.vue') },
    { path: '/monitors', name: 'monitors', component: () => import('../views/MonitorsView.vue') },
    {
      path: '/notifications',
      name: 'notifications',
      component: () => import('../views/NotificationsView.vue'),
    },
    { path: '/search', name: 'search', component: () => import('../views/SearchView.vue') },
    { path: '/:pathMatch(.*)*', redirect: '/workspace' },
  ],
})
