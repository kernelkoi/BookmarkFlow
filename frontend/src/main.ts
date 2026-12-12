import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import * as Icons from '@element-plus/icons-vue'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles/tokens.css'
import './styles/theme.css'
import App from './App.vue'
import { router } from './router'

const app = createApp(App)

// Icons as global components: templates use `<el-icon><Plus /></el-icon>` without importing, and
// Element Plus resolves some by name (for example the tree's loading icon).
for (const [name, icon] of Object.entries(Icons)) {
  app.component(name, icon)
}

app.use(ElementPlus)
app.use(router)
app.mount('#app')
