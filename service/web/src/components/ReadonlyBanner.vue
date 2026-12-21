<template>
  <div v-if="!canWrite" class="readonly-banner" role="status">
    {{ text }}
  </div>
</template>

<script setup>
import { canWrite } from '../auth'

defineProps({
  text: {
    type: String,
    default: '当前账号为只读账号：本页配置仅可查看，不能修改或保存；如需调整请联系管理员。',
  },
})
</script>