<template>
  <n-modal
    :show="show"
    preset="card"
    title="下载并推送到 Switch"
    style="width: 540px; max-width: 94vw"
    @update:show="(value) => emit('update:show', value)"
  >
    <p class="muted" style="margin-top: 0">
      平台先下载磁力任务，完成后自动定位 NSP 文件并下发安装到所选 Switch；进度可在「设备」页查看。
    </p>
    <div v-if="payload && payload.title" class="url-row" style="margin-bottom: 12px">
      <strong style="flex: 1">{{ payload.title }}</strong>
    </div>
    <div v-if="loading" class="muted">正在加载 Switch 设备…</div>
    <template v-else-if="devices.length === 0">
      <div class="muted" style="margin-bottom: 12px">还没有 Switch 设备，请先到设备页添加并完成接入。</div>
      <div class="actions-row">
        <n-button type="primary" @click="goDevices">去设备页</n-button>
        <n-button @click="close">取消</n-button>
      </div>
    </template>
    <template v-else>
      <div class="form-grid">
        <div class="form-row full">
          <span class="form-label">目标 Switch 设备</span>
          <n-select v-model:value="deviceId" :options="deviceOptions" placeholder="选择设备" />
        </div>
        <div v-if="selectedDevice" class="form-row full">
          <span class="muted" style="font-size: 12px">
            {{ selectedDevice.link_state === 'online' ? '当前已连接' : '当前离线：任务会被保留，待设备上线后执行' }}
            <template v-if="selectedDevice.machine_state"> · {{ machineText(selectedDevice) }}</template>
          </span>
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="submitting" :disabled="!deviceId" @click="submit">
          开始下载并推送
        </n-button>
        <n-button @click="close">取消</n-button>
      </div>
    </template>
  </n-modal>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { apiGet, apiPost } from '../api'
import { message } from '../ui'

const props = defineProps({
  show: { type: Boolean, default: false },
  payload: { type: Object, default: null },
})
const emit = defineEmits(['update:show', 'pushed'])
const router = useRouter()

const devices = ref([])
const deviceId = ref('')
const loading = ref(false)
const submitting = ref(false)

const deviceOptions = computed(() =>
  devices.value.map((dev) => ({
    label: `${dev.display_name}${dev.link_state === 'online' ? '（已连接）' : dev.link_state === 'offline' ? '（离线）' : '（待接入）'}`,
    value: dev.device_id,
  }))
)
const selectedDevice = computed(() => devices.value.find((dev) => dev.device_id === deviceId.value) || null)

function machineText(dev) {
  if (dev.machine_state === 'in_game') return '游戏中'
  if (dev.machine_state === 'installing') return '安装中'
  if (dev.machine_state === 'idle') return '空闲'
  return '状态未知'
}

async function loadDevices() {
  loading.value = true
  try {
    const data = await apiGet('/api/devices')
    devices.value = data.items || []
    const online = devices.value.find((dev) => dev.link_state === 'online')
    deviceId.value = (online || devices.value[0] || {}).device_id || ''
  } catch (cause) {
    devices.value = []
    message.error(cause.message || '加载设备失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => props.show,
  (visible) => {
    if (visible) loadDevices()
  }
)

function close() {
  emit('update:show', false)
}

function goDevices() {
  close()
  router.push('/devices')
}

async function submit() {
  if (!deviceId.value || !props.payload) return
  submitting.value = true
  try {
    const p = props.payload
    const body = {}
    if (p.game_id !== undefined && p.game_id !== null) {
      body.game_id = p.game_id
      if (p.variant_id !== undefined && p.variant_id !== null) body.variant_id = p.variant_id
    } else {
      body.magnet = p.magnet
    }
    if (p.title) body.title = p.title
    if (p.title_id) body.title_id = p.title_id
    await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/magnet`, body)
    message.success('已创建磁力下载并推送任务，完成后自动安装到 Switch')
    emit('pushed')
    close()
  } catch (cause) {
    message.error(cause.message || '推送 Switch 失败')
  } finally {
    submitting.value = false
  }
}
</script>
