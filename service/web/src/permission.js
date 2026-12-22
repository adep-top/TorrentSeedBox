import { computed, reactive } from 'vue'

// 账号写权限的单一事实来源：
// - /api/me 返回 permissions.can_write 后由 auth.js 同步到这里；
// - api.js 在发请求前按此拦截只读写操作（新页面即使忘了禁用控件也不会真的发写请求）；
// - 页面用 canWrite 控制控件禁用/隐藏，并用 ReadonlyBanner 统一只读提示。
export const permissionState = reactive({
  known: false,
  canWrite: false,
  role: 'guest',
  allDevices: false,
  devices: {},
})

export const canWrite = computed(() => permissionState.canWrite)

// 当前账号对某设备是否具备指定权限（admin 全权；ACL 按设备授权；未配置沿用现状）。
export function canDevice(deviceId, perm) {
  if (permissionState.allDevices) return true
  const perms = permissionState.devices[deviceId] || []
  return perm === 'view' ? perms.length > 0 : perms.includes(perm)
}

export function syncPermissions(me) {
  const permissions = me && me.permissions
  permissionState.known = true
  permissionState.canWrite = Boolean(permissions && permissions.can_write)
  permissionState.role = (permissions && permissions.role) || 'guest'
  permissionState.allDevices = Boolean(permissions && permissions.all_devices)
  permissionState.devices = (permissions && permissions.devices) || {}
}

export function clearPermissions() {
  permissionState.known = true
  permissionState.canWrite = false
  permissionState.role = 'guest'
  permissionState.allDevices = false
  permissionState.devices = {}
}