import { createRouter, createWebHistory } from 'vue-router'
import Workspace from '../views/Workspace.vue'
import ResourceManage from '../views/ResourceManage.vue'
import Search from '../views/Search.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/workspace' },
    { path: '/workspace', name: 'workspace', component: Workspace },
    { path: '/resources', name: 'resources', component: ResourceManage },
    { path: '/search', name: 'search', component: Search },
  ],
})