import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { installUI } from './ui'
import './styles.css'

const app = createApp(App)
installUI(app)
app.use(router)
app.mount('#app')
