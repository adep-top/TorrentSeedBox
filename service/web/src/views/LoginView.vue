<template>
  <div class="login-wrap">
    <div v-if="isGateway" class="panel login-panel">
      <h1 class="page-title">登录 TorrentSeedBox</h1>
      <p class="page-sub">当前站点使用 adep Hub 统一登录</p>
      <p class="muted login-gateway-tip">
        请前往 Hub 登录页使用 Hub 账号登录；登录成功后会自动跳回本站。如需更换账号，请先在右上角账号菜单退出登录。
      </p>
      <n-button type="primary" block @click="goLogin(nextTarget)">前往 Hub 登录</n-button>
    </div>
    <div v-else class="panel login-panel">
      <h1 class="page-title">{{ isSwitch ? '切换账号' : '登录 TorrentSeedBox' }}</h1>
      <p class="page-sub">
        {{ isSwitch ? '已退出当前账号，请输入管理员密码重新登录' : '独立部署模式：输入管理员密码登录管理端' }}
      </p>
      <form class="login-form" @submit.prevent="submit">
        <label class="form-label" for="login-password">管理员密码</label>
        <n-input
          id="login-password"
          v-model:value="password"
          type="password"
          show-password-on="click"
          placeholder="请输入管理员密码"
          autofocus
        />
        <p v-if="error" class="login-error">{{ error }}</p>
        <n-button type="primary" block :loading="submitting" attr-type="submit">登录</n-button>
      </form>
      <p class="muted login-tip">
        密码由部署时的 <code>TSB_ADMIN_PASSWORD</code> / <code>TSB_ADMIN_PASSWORD_HASH</code> 配置。
      </p>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { message } from '../ui'
import { auth, goLogin, login } from '../auth'

const route = useRoute()
const router = useRouter()
const password = ref('')
const submitting = ref(false)
const error = ref('')

const isGateway = computed(() => auth.mode !== 'standalone')
const isSwitch = computed(() => route.query.switch === '1' || route.query.switch === 'true')
const nextTarget = computed(() => {
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
  return redirect.startsWith('/') && !redirect.startsWith('//') ? redirect : '/tasks'
})

async function submit() {
  if (submitting.value) return
  if (!password.value) {
    error.value = '请输入密码'
    return
  }
  submitting.value = true
  error.value = ''
  try {
    await login(password.value)
    password.value = ''
    message.success('登录成功')
    router.replace(nextTarget.value)
  } catch (cause) {
    error.value = cause?.message || '登录失败，请检查密码或稍后重试'
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.login-wrap {
  display: flex;
  justify-content: center;
  padding-top: 8vh;
}
.login-panel {
  width: 100%;
  max-width: 420px;
}
.login-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-top: 16px;
}
.login-error {
  color: #ff8c8c;
  font-size: 13px;
  margin: 0;
}
.login-tip {
  margin: 16px 0 0;
  font-size: 12px;
}
.login-gateway-tip {
  margin: 12px 0 16px;
  font-size: 13px;
}
</style>