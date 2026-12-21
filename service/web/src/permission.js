import { computed, reactive } from 'vue'

// 账号写权限的单一事实来源：
// - /api/me 返回 permissions.can_write 后由 auth.js 同步到这里；
// - api.js 在发请求前按此拦截只读写操作（新页面即使忘了禁用控件也不会真的发写请求）；
// - 页面用 canWrite 控制控件禁用/隐藏，并用 ReadonlyBanner 统一只读提示。
export const permissionState = reactive({
  known: false,
  canWrite: false,
  role: 'guest',
})

export const canWrite = computed(() => permissionState.canWrite)

export function syncPermissions(me) {
  const permissions = me && me.permissions
  permissionState.known = true
  permissionState.canWrite = Boolean(permissions && permissions.can_write)
  permissionState.role = (permissions && permissions.role) || 'guest'
}

export function clearPermissions() {
  permissionState.known = true
  permissionState.canWrite = false
  permissionState.role = 'guest'
}