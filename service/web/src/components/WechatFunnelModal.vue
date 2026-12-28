<template>
  <n-modal
    :show="show"
    preset="card"
    title="获取最新地址"
    :style="{ maxWidth: '420px' }"
    :bordered="false"
    @update:show="(v) => emit('update:show', v)"
  >
    <div class="funnel-body">
      <p class="funnel-lead">盒子地址偶尔会被封。关注服务号、发送关键字，随时拿到最新地址：</p>
      <ol class="funnel-steps">
        <li>微信扫描 / 长按识别下方二维码，关注 <strong>{{ serviceName }}</strong></li>
        <li>
          发送关键字
          <code class="funnel-kw" role="button" tabindex="0" @click="copyKeyword" @keydown.enter="copyKeyword">
            {{ keyword }}
          </code>
          <span class="muted small">（点击复制）</span>
        </li>
        <li>服务号自动回复最新地址；地址失效后再发一次「{{ keyword }}」即可</li>
      </ol>
      <div class="funnel-qr">
        <img :src="qrSrc" :alt="`${serviceName} 二维码`" width="200" height="200" />
        <span v-if="!hasRealQr" class="muted small">二维码占位图（待替换为真实服务号二维码）</span>
      </div>
      <p v-if="hint" class="muted small funnel-hint">{{ hint }}</p>
    </div>
    <template #footer>
      <n-button secondary block @click="copyKeyword">复制关键字 {{ keyword }}</n-button>
    </template>
  </n-modal>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { apiGet } from '../api'
import { message } from '../ui'

const props = defineProps({
  show: { type: Boolean, default: false },
})
const emit = defineEmits(['update:show'])

const KEYWORD = 'tsb'
const DEFAULT_SERVICE_NAME = '云驿柯站服务号'

// 占位二维码：内联 SVG data URI（无 public 目录，避免构建配置改动）。
const PLACEHOLDER_QR = `data:image/svg+xml;utf8,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">` +
    `<rect width="200" height="200" fill="#f5f5f5"/>` +
    `<rect x="10" y="10" width="180" height="180" fill="none" stroke="#999" stroke-width="2" stroke-dasharray="6 4"/>` +
    `<text x="100" y="92" text-anchor="middle" font-size="16" fill="#666" font-family="sans-serif">服务号二维码</text>` +
    `<text x="100" y="116" text-anchor="middle" font-size="13" fill="#999" font-family="sans-serif">占位 · 待替换</text>` +
    `</svg>`
)}`

const keyword = ref(KEYWORD)
const serviceName = ref(DEFAULT_SERVICE_NAME)
const qrImageUrl = ref(null)
const hint = ref(null)
const loaded = ref(false)

const hasRealQr = computed(() => loaded.value && Boolean(qrImageUrl.value))
const qrSrc = computed(() => qrImageUrl.value || PLACEHOLDER_QR)

async function loadFunnel() {
  if (loaded.value) return
  try {
    const data = await apiGet('/api/wechat-funnel')
    if (data && data.ok) {
      if (data.serviceName) serviceName.value = data.serviceName
      if (data.qrImageUrl) qrImageUrl.value = data.qrImageUrl
      if (data.hint) hint.value = data.hint
      if (data.keyword) keyword.value = data.keyword
    }
  } catch {
    // Hub 不可达：回落占位二维码 + 默认文案，弹窗照常可用。
  } finally {
    loaded.value = true
  }
}

async function copyKeyword() {
  try {
    await navigator.clipboard.writeText(keyword.value)
    message.success(`已复制关键字：${keyword.value}`)
  } catch {
    message.info(`请手动输入关键字：${keyword.value}`)
  }
}

// 首次打开弹窗时才拉取（避免每页加载都打一次 Hub）。
watch(
  () => props.show,
  (visible) => {
    if (visible) loadFunnel()
  }
)
onMounted(() => {
  if (props.show) loadFunnel()
})
</script>

<style scoped>
.funnel-lead {
  margin: 0 0 10px;
}
.funnel-steps {
  margin: 0 0 12px;
  padding-left: 20px;
  display: grid;
  gap: 6px;
}
.funnel-kw {
  display: inline-block;
  padding: 1px 8px;
  border: 1px solid rgba(255, 255, 255, 0.24);
  border-radius: 6px;
  font-family: var(--mono-font, monospace);
  cursor: pointer;
}
.funnel-qr {
  display: grid;
  justify-items: center;
  gap: 6px;
  padding: 10px 0 4px;
}
.funnel-qr img {
  border-radius: 8px;
  background: #fff;
}
.funnel-hint {
  margin: 8px 0 0;
}
</style>
