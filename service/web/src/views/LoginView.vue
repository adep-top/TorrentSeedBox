<template>
  <div class="login-wrap">
    <div class="panel login-panel">
      <h1 class="page-title">登录 TorrentSeedBox</h1>
      <p class="page-sub">独立部署模式：输入管理员密码登录管理端</p>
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
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { message } from '../ui'
import { auth, login } from '../auth'

const route = useRoute()
const router = useRouter()
const password = ref('')
const submitting = ref(false)
const error = ref('')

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
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/tasks'
    router.replace(redirect.startsWith('/') ? redirect : '/tasks')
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
</style>