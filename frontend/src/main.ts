import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './app/App.vue'
import router from './app/router'
import { initLocale } from './i18n'
import './styles/tokens.css'
import './styles/workbench.css'

initLocale()
createApp(App).use(createPinia()).use(router).mount('#app')
