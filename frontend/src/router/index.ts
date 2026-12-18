import { createRouter, createWebHistory } from 'vue-router'
import WorkspaceView from '../views/WorkspaceView.vue'
import ResourcesView from '../views/ResourcesView.vue'
import SearchView from '../views/SearchView.vue'
import MonitorsView from '../views/MonitorsView.vue'
import NotificationsView from '../views/NotificationsView.vue'

export const router = createRouter({
  // The backend serves index.html for every path outside /api and /agent.
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/workspace' },
    { path: '/workspace', name: 'workspace', component: WorkspaceView },
    { path: '/resources', name: 'resources', component: ResourcesView },
    { path: '/monitors', name: 'monitors', component: MonitorsView },
    { path: '/notifications', name: 'notifications', component: NotificationsView },
    { path: '/search', name: 'search', component: SearchView },
    { path: '/:pathMatch(.*)*', redirect: '/workspace' },
  ],
})
