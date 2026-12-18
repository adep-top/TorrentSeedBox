import { reactive } from 'vue'

export const live = reactive({
  connected: false,
  snapshot: null,
  system: null,
  tasks: [],
  catalog: { meta: null, sources: [] },
})

let socket = null
let retryTimer = null
let stopped = true

function scheduleReconnect() {
  if (stopped || retryTimer) return
  retryTimer = setTimeout(() => {
    retryTimer = null
    connect()
  }, 3000)
}

function connect() {
  if (stopped) return
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  try {
    socket = new WebSocket(`${proto}//${window.location.host}/api/ws`)
  } catch (cause) {
    scheduleReconnect()
    return
  }
  socket.onopen = () => {
    live.connected = true
  }
  socket.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data)
      if (data && data.type === 'snapshot') {
        live.snapshot = data
        live.system = data.system || {}
        live.tasks = Array.isArray(data.tasks) ? data.tasks : []
        live.catalog = data.catalog || { meta: null, sources: [] }
      }
    } catch (cause) {
      // ignore malformed frame
    }
  }
  socket.onclose = () => {
    live.connected = false
    socket = null
    scheduleReconnect()
  }
  socket.onerror = () => {
    try {
      socket && socket.close()
    } catch (cause) {
      // ignore
    }
  }
}

export function startWs() {
  stopped = false
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return
  }
  connect()
}

export function stopWs() {
  stopped = true
  if (retryTimer) {
    clearTimeout(retryTimer)
    retryTimer = null
  }
  if (socket) {
    try {
      socket.close()
    } catch (cause) {
      // ignore
    }
    socket = null
  }
  live.connected = false
}
