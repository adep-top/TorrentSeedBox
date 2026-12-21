<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">设备接入</h1>
        <p class="page-sub">平台预配配置 → 复制到 Switch SD 卡 → 重启自动上线；设备主动出站心跳，平台不主动回连</p>
      </div>
      <div class="toolbar">
        <n-button v-if="canWrite" type="primary" @click="openCreate">添加 Switch 设备</n-button>
        <n-button size="small" secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：可查看设备在线与机器状态，不能添加、重置 Token、下载配置或下发任务。" />

    <!-- 接入教程 + 设备端文件下载：无设备时默认展开，有设备时可折叠 -->
    <div class="panel device-guide">
      <div class="device-guide-head">
        <div>
          <h2 class="panel-title">接入教程</h2>
          <span class="muted">没有设备也可以先添加一台 Switch，平台会生成专属 token 与 remote.conf</span>
        </div>
        <n-button v-if="devices.length > 0" size="small" quaternary @click="guideOpen = !guideOpen">
          {{ guideOpen ? '收起教程' : '展开教程' }}
        </n-button>
      </div>
      <div v-show="guideOpen || devices.length === 0" class="device-guide-body">
        <ol class="guide-steps">
          <li>
            <strong>添加设备：</strong>点右上角「添加 Switch 设备」，填写名称，平台生成 <code>device_id</code> 与专属 token。
          </li>
          <li>
            <strong>拿配置和固件：</strong>在设备行点「复制配置」粘贴到 SD 卡 <code>switch/agent/remote.conf</code>，或直接「下载配置」/「下载部署包」。
          </li>
          <li v-if="canWrite">
            <strong>安放到 SD 卡：</strong>单独下载 sysmodule 等文件时，把 <code>tseed-sysmodule.nsp</code> 放
            <code>atmosphere/contents/010000000000bda2/exefs.nsp</code>，新建空文件
            <code>flags/boot2.flag</code>；或把部署包解压后执行 <code>python3 install_sdcard.py --source .</code>。
          </li>
          <li v-else>
            <strong>安放到 SD 卡：</strong>把平台下载的 sysmodule 与 <code>remote.conf</code> 放到 SD 卡对应目录，插回 Switch 重启。
          </li>
          <li>
            <strong>重启上线：</strong>插回 SD 卡重启 Switch，约 15 秒内设备会从「待接入」变为「已连接」，并显示空闲 / 游戏中 / 安装中等机器状态。
          </li>
        </ol>

        <template v-if="canWrite">
          <div class="device-asset-row">
            <span class="form-label">设备端文件</span>
            <div v-if="assets.length" class="device-asset-list">
              <n-button
                v-for="item in assets"
                :key="item.file"
                size="small"
                secondary
                @click="downloadAsset(item)"
              >
                {{ assetButtonLabel(item.file) }}
                <span v-if="item.version" class="muted">（{{ item.version }}）</span>
              </n-button>
            </div>
            <span v-else class="muted">{{ assetsHint || '暂未挂载设备端产物文件' }}</span>
          </div>
          <div v-if="assets.length" class="meta-row device-asset-meta">
            <span v-for="item in assets" :key="item.file">
              {{ item.file }} · {{ fmtBytes(item.size) }}
              <template v-if="item.version"> · {{ item.version }}</template>
              · sha256 <code>{{ item.sha256.slice(0, 8) }}…</code>
            </span>
          </div>
        </template>
      </div>
    </div>

    <div v-if="devices.length === 0 && !loading" class="empty">
      还没有添加 Switch 设备：点击右上角「添加 Switch 设备」创建第一台，然后按上面的教程把配置放进 Switch SD 卡。
    </div>

    <div v-for="dev in devices" :key="dev.device_id" class="share-card device-card">
      <div class="share-head">
        <div>
          <div class="device-title-row">
            <span class="task-title">{{ dev.display_name }}</span>
            <n-button v-if="canWrite" size="tiny" tertiary @click="openRename(dev)">重命名</n-button>
          </div>
          <div class="meta-row" style="margin-top: 4px">
            <span>device_id <code>{{ dev.device_id }}</code></span>
            <span v-if="dev.firmware">固件 {{ dev.firmware }}</span>
            <span v-if="dev.token_hint">token <code>{{ dev.token_hint }}</code></span>
            <span v-if="dev.source === 'self'">自注册设备</span>
          </div>
        </div>
        <div class="tag-row">
          <n-tag :type="linkType(dev.link_state)" size="small" :bordered="false">
            {{ linkLabel(dev.link_state) }}
          </n-tag>
          <n-tag
            v-if="dev.link_state === 'online'"
            :type="machineType(dev.machine_state)"
            size="small"
            :bordered="false"
          >
            {{ machineLabel(dev) }}
          </n-tag>
          <n-tag v-for="cap in dev.capabilities" :key="cap" size="small" :bordered="false">{{ cap }}</n-tag>
        </div>
      </div>

      <div class="meta-row device-status-row">
        <span>最近心跳 {{ relTime(dev.last_seen_at) }}</span>
        <span v-if="dev.source === 'provisioned' && dev.link_state === 'pending'">
          等待 Switch 携带配置上线（把 remote.conf 放到 switch/agent/ 并重启）
        </span>
        <template v-if="dev.link_state === 'online'">
          <span v-if="dev.battery !== null && dev.battery !== undefined">
            电量 {{ dev.battery }}%{{ dev.charging ? ' 充电中' : '' }}
          </span>
          <span v-if="dev.storage_free !== null && dev.storage_free !== undefined">
            SD 剩余 {{ fmtBytes(dev.storage_free) }}
          </span>
          <span v-if="dev.uptime_s !== null && dev.uptime_s !== undefined">
            已运行 {{ fmtDuration(dev.uptime_s) }}
          </span>
          <span v-if="dev.machine_state === 'in_game' && dev.foreground_title_id">
            前台 <code>{{ dev.foreground_title_id }}</code>
            <template v-if="dev.foreground_title"> {{ dev.foreground_title }}</template>
          </span>
        </template>
        <span v-else-if="dev.link_state === 'offline'">
          离线 · 最后状态：{{ machineLabel(dev) }}（{{ relTime(dev.state_updated_at || dev.last_seen_at) }}）
        </span>
      </div>

      <div v-if="canWrite" class="actions-row device-actions">
        <template v-if="dev.has_config">
          <n-button size="small" secondary @click="copyConfig(dev)">复制配置</n-button>
          <n-button size="small" secondary @click="downloadConfig(dev)">下载配置</n-button>
          <n-button size="small" secondary @click="downloadBundle(dev)">下载部署包</n-button>
        </template>
        <n-button size="small" secondary :loading="rotatingId === dev.device_id" @click="rotateToken(dev)">
          {{ dev.has_config ? '重置 Token' : '重置 Token 并生成配置' }}
        </n-button>
        <n-button size="small" type="error" secondary @click="openDelete(dev)">删除</n-button>
      </div>

      <!-- 远程控制 -->
      <div v-if="canWrite" class="panel" style="margin-top: 10px">
        <h2 class="panel-title">远程控制</h2>
        <p class="muted" style="margin: 0 0 8px; font-size: 12px">
          下发后 Switch 在约 4 秒内拉取执行并回传结果；重启/关机/卸载/删除需要二次确认。
        </p>
        <div class="remote-quick-grid">
          <n-button size="small" secondary :loading="isBusy(dev, 'power_info')" @click="quickAction(dev, 'power_info')">状态 / 电量</n-button>
          <n-button size="small" secondary :loading="isBusy(dev, 'app_list')" @click="quickAction(dev, 'app_list')">应用列表</n-button>
          <n-button size="small" secondary :loading="isBusy(dev, 'album_list')" @click="quickAction(dev, 'album_list')">相册列表</n-button>
          <n-button size="small" secondary :loading="isBusy(dev, 'fs_list')" @click="quickAction(dev, 'fs_list', { path: '/switch' })">SD 文件（/switch）</n-button>
          <n-button size="small" secondary :loading="isBusy(dev, 'screenshot')" @click="quickAction(dev, 'screenshot')">截屏</n-button>
          <n-button size="small" type="warning" secondary :loading="isBusy(dev, 'reboot')" @click="confirmQuick(dev, 'reboot')">重启 Switch</n-button>
          <n-button size="small" type="error" secondary :loading="isBusy(dev, 'shutdown')" @click="confirmQuick(dev, 'shutdown')">关机</n-button>
        </div>

        <h2 class="panel-title" style="margin-top: 12px">自定义远程操作</h2>
        <div class="form-grid">
          <div class="form-row">
            <span class="form-label">动作</span>
            <n-select v-model:value="opForm.action" :options="actionOptions" />
          </div>
          <template v-if="opForm.action === 'install'">
            <div class="form-row">
              <span class="form-label">TitleID（可选）</span>
              <n-input v-model:value="opForm.title_id" placeholder="如 010081a00ee62000" />
            </div>
            <div class="form-row">
              <span class="form-label">标题（可选）</span>
              <n-input v-model:value="opForm.title" placeholder="游戏名，便于辨识" />
            </div>
            <div class="form-row full">
              <span class="form-label">NSP 直链（http/https）</span>
              <n-input v-model:value="opForm.nsp_url" type="textarea" :rows="2" placeholder="https://box.adep.top/s/{token}/{path}.nsp" />
            </div>
          </template>
          <div v-else-if="opForm.action === 'note'" class="form-row full">
            <span class="form-label">备注内容</span>
            <n-input v-model:value="opForm.note" placeholder="随 note 下发的文本" />
          </div>
          <div v-else-if="opForm.action === 'app_uninstall'" class="form-row full">
            <span class="form-label">要卸载的 TitleID（16 位十六进制）</span>
            <n-input v-model:value="opForm.title_id" placeholder="如 010081a00ee62000（可从「应用列表」结果查看）" />
          </div>
          <template v-else-if="opForm.action === 'fs_list' || opForm.action === 'album_list' || opForm.action === 'fs_tree'">
            <div class="form-row">
              <span class="form-label">SD 卡路径</span>
              <n-input v-model:value="opForm.path" :placeholder="opForm.action === 'album_list' ? '留空默认 /emuMMC/SD00/Nintendo/Album' : '留空默认 /switch'" />
            </div>
            <div v-if="opForm.action === 'fs_tree'" class="form-row">
              <span class="form-label">目录深度（1-4）</span>
              <n-input-number v-model:value="opForm.depth" :min="1" :max="4" :show-button="false" />
            </div>
          </template>
          <template v-else-if="opForm.action === 'fs_delete' || opForm.action === 'fs_mkdir'">
            <div class="form-row full">
              <span class="form-label">SD 卡路径（不含空格）</span>
              <n-input v-model:value="opForm.path" :placeholder="opForm.action === 'fs_mkdir' ? '/switch/agent/newdir' : '/switch/agent/test.txt'" />
            </div>
          </template>
          <template v-else-if="opForm.action === 'fs_move'">
            <div class="form-row">
              <span class="form-label">源路径</span>
              <n-input v-model:value="opForm.source" placeholder="/switch/agent/a.txt" />
            </div>
            <div class="form-row">
              <span class="form-label">目标路径</span>
              <n-input v-model:value="opForm.target" placeholder="/switch/agent/b.txt" />
            </div>
          </template>
          <div class="form-row full">
            <span class="form-label">操作说明</span>
            <span class="muted" style="font-size: 12px">{{ actionHint(opForm.action) }}</span>
          </div>
          <div class="form-row" style="justify-content: flex-end">
            <span class="form-label">&nbsp;</span>
            <n-button type="primary" :loading="dispatching === dev.device_id" @click="submitAction(dev)">
              下发操作
            </n-button>
          </div>
        </div>
      </div>

      <!-- 磁力推送任务 -->
      <div v-if="canWrite && jobsOf(dev.device_id).length" class="panel" style="margin-top: 10px">
        <h2 class="panel-title">磁力推送任务（{{ jobsOf(dev.device_id).length }}）</h2>
        <div
          v-for="job in jobsOf(dev.device_id)"
          :key="job.id"
          style="padding: 7px 0; border-top: 1px solid rgba(255, 255, 255, 0.06)"
        >
          <div class="meta-row">
            <n-tag :type="jobStateType(job.state)" size="small" :bordered="false">{{ jobStateLabel(job.state) }}</n-tag>
            <span>{{ job.title || `任务 #${job.torrent_task_id}` }}</span>
            <span v-if="job.file_name" class="mono">{{ job.file_name }}</span>
            <span class="muted">平台下载 {{ fmtPct(job.progress) }} · {{ fmtBytes(job.downloaded_bytes) }} / {{ fmtBytes(job.total_size) }}</span>
            <span class="muted">{{ fmtTime(job.updated_at) }}</span>
          </div>
          <n-progress
            v-if="job.state !== 'failed'"
            type="line"
            style="margin-top: 4px"
            :percentage="Math.round((job.progress || 0) * 1000) / 10"
            :height="5"
            :show-indicator="false"
            :status="job.state === 'done' ? 'success' : undefined"
          />
          <div v-if="job.error" class="error-text" style="margin-top: 4px">{{ job.error }}</div>
        </div>
      </div>

      <!-- 任务记录 -->
      <div class="panel" style="margin-top: 10px">
        <h2 class="panel-title">任务记录（{{ tasksOf(dev.device_id).length }}）</h2>
        <div v-if="tasksOf(dev.device_id).length === 0" class="muted" style="padding: 6px 0">暂无任务记录。</div>
        <div
          v-for="task in tasksOf(dev.device_id)"
          :key="task.id"
          style="padding: 7px 0; border-top: 1px solid rgba(255, 255, 255, 0.06)"
        >
          <div class="meta-row">
            <n-tag :type="stateType(task.state)" size="small" :bordered="false">{{ stateLabel(task.state) }}</n-tag>
            <span>#{{ task.id }} {{ actionLabel(task.action) }}</span>
            <span v-if="task.title">{{ task.title }}</span>
            <span v-if="task.title_id">TitleID <code>{{ task.title_id }}</code></span>
            <span v-if="task.command" class="muted mono">{{ task.command }}</span>
            <span v-if="task.result_code !== 0">rc={{ task.result_code }}</span>
            <span class="muted">{{ fmtTime(task.updated_at) }}</span>
            <n-button size="tiny" tertiary @click="openResult(task)">查看结果</n-button>
          </div>
          <div v-if="task.result_msg" class="task-result-preview">{{ firstLine(task.result_msg) }}</div>
        </div>
      </div>
    </div>

    <!-- 添加设备 -->
    <n-modal v-model:show="createShow" preset="card" title="添加 Switch 设备" style="width: 620px; max-width: 94vw">
      <template v-if="!created">
        <p class="muted" style="margin-top: 0">
          填写这台 Switch 的名称。创建后平台会生成专属 device_id 与 token，并可立即复制配置或下载部署包。
        </p>
        <div class="form-grid">
          <div class="form-row full">
            <span class="form-label">Switch 名称</span>
            <n-input
              v-model:value="createName"
              maxlength="64"
              placeholder="如：客厅 Switch"
              @keyup.enter="submitCreate"
            />
          </div>
        </div>
        <div class="actions-row" style="margin-top: 16px">
          <n-button type="primary" :loading="creating" @click="submitCreate">创建</n-button>
          <n-button @click="createShow = false">取消</n-button>
        </div>
      </template>
      <template v-else>
        <div class="device-created-head">
          <n-tag type="success" size="small" :bordered="false">已创建</n-tag>
          <strong>{{ created.device.display_name }}</strong>
          <code>{{ created.device.device_id }}</code>
        </div>
        <div class="device-token-box">
          <div class="device-token-label">设备 Token（请妥善保存，可随时在此页重新复制）</div>
          <div class="device-token-row">
            <code class="device-token-value">{{ tokenVisible ? created.token : maskToken(created.token) }}</code>
            <n-button size="small" secondary @click="tokenVisible = !tokenVisible">
              {{ tokenVisible ? '隐藏' : '显示' }}
            </n-button>
            <n-button size="small" type="primary" @click="copyCreatedToken">复制 Token</n-button>
            <n-button size="small" secondary @click="createdDownloadConfig">下载 remote.conf</n-button>
          </div>
        </div>
        <div class="actions-row" style="margin-top: 10px">
          <n-button size="small" secondary @click="copyCreatedConfig">复制配置</n-button>
          <n-button size="small" secondary @click="createdDownloadBundle">下载一键部署包</n-button>
        </div>
        <div class="panel" style="margin-top: 14px">
          <h2 class="panel-title">接下来</h2>
          <ol class="guide-steps" style="margin-bottom: 0">
            <li>把 <code>remote.conf</code> 放到 SD 卡 <code>switch/agent/remote.conf</code>（或下载部署包由安装脚本自动放置）。</li>
            <li>sysmodule 放到 <code>atmosphere/contents/010000000000bda2/exefs.nsp</code>，新建空文件 <code>flags/boot2.flag</code>。</li>
            <li>插卡重启 Switch，约 15 秒后回到本页，设备会变为「已连接」。</li>
          </ol>
        </div>
        <div class="actions-row" style="margin-top: 14px">
          <n-button @click="createShow = false">完成</n-button>
        </div>
      </template>
    </n-modal>

    <!-- 任务结果 -->
    <n-modal v-model:show="resultShow" preset="card" :title="resultTask ? `任务结果 #${resultTask.id}` : '任务结果'" style="width: 760px; max-width: 94vw">
      <template v-if="resultTask">
        <div class="meta-row">
          <n-tag :type="stateType(resultTask.state)" size="small" :bordered="false">{{ stateLabel(resultTask.state) }}</n-tag>
          <span>{{ actionLabel(resultTask.action) }}</span>
          <span v-if="resultTask.title">{{ resultTask.title }}</span>
          <span v-if="resultTask.title_id">TitleID <code>{{ resultTask.title_id }}</code></span>
          <span class="muted">{{ fmtTime(resultTask.updated_at) }}</span>
        </div>
        <div v-if="resultTask.command" class="form-label" style="margin-top: 12px">执行命令</div>
        <pre v-if="resultTask.command" class="task-result-pre">{{ resultTask.command }}</pre>
        <div class="form-label" style="margin-top: 12px">设备回传</div>
        <pre class="task-result-pre">{{ resultTask.result_msg || '（暂无回传内容）' }}</pre>
        <div class="actions-row" style="margin-top: 12px">
          <n-button size="small" secondary @click="copyResult">复制结果</n-button>
          <n-button @click="resultShow = false">关闭</n-button>
        </div>
      </template>
    </n-modal>

    <!-- 重命名 -->
    <n-modal v-model:show="renameShow" preset="card" title="重命名设备" style="width: 460px; max-width: 94vw">
      <div class="form-grid">
        <div class="form-row full">
          <span class="form-label">Switch 名称</span>
          <n-input v-model:value="renameName" maxlength="64" placeholder="如：客厅 Switch" @keyup.enter="submitRename" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="renaming" @click="submitRename">保存</n-button>
        <n-button @click="renameShow = false">取消</n-button>
      </div>
    </n-modal>

    <!-- 删除确认 -->
    <n-modal v-model:show="deleteShow" preset="card" title="删除 Switch 设备" style="width: 500px; max-width: 94vw">
      <p class="muted" style="margin-top: 0">
        删除后该设备的 token 立即失效、任务历史一并清理，且不可恢复。请输入完整 device_id 以确认：
      </p>
      <div class="url-row">
        <code>{{ deleteTarget ? deleteTarget.device_id : '' }}</code>
      </div>
      <div class="form-grid" style="margin-top: 10px">
        <div class="form-row full">
          <span class="form-label">确认 device_id</span>
          <n-input v-model:value="deleteConfirm" :placeholder="deleteTarget ? deleteTarget.device_id : ''" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="error" :loading="deleting" @click="submitDelete">确认删除</n-button>
        <n-button @click="deleteShow = false">取消</n-button>
      </div>
    </n-modal>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { apiDelete, apiGet, apiPatch, apiPost, copyText, fmtBytes, fmtDuration, fmtPct, fmtTime } from '../api'
import { canWrite } from '../auth'
import { dialog, message } from '../ui'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'

const devices = ref([])
const taskMap = ref({})
const jobMap = ref({})
const loading = ref(false)
const dispatching = ref(null)
const busyKey = ref('')
const rotatingId = ref(null)
const guideOpen = ref(false)

const assets = ref([])
const assetsHint = ref('')

const createShow = ref(false)
const createName = ref('')
const creating = ref(false)
const created = ref(null)
const tokenVisible = ref(false)

const renameShow = ref(false)
const renameTarget = ref(null)
const renameName = ref('')
const renaming = ref(false)

const deleteShow = ref(false)
const deleteTarget = ref(null)
const deleteConfirm = ref('')
const deleting = ref(false)

const resultShow = ref(false)
const resultTask = ref(null)

const actionOptions = [
  { label: 'install：下载并安装 NSP', value: 'install' },
  { label: 'power_info：查询电量/电源', value: 'power_info' },
  { label: 'app_list：查看已安装软件', value: 'app_list' },
  { label: 'app_uninstall：卸载软件（需确认）', value: 'app_uninstall' },
  { label: 'album_list：查看相册目录', value: 'album_list' },
  { label: 'fs_list：列出目录', value: 'fs_list' },
  { label: 'fs_tree：目录树', value: 'fs_tree' },
  { label: 'fs_mkdir：新建目录', value: 'fs_mkdir' },
  { label: 'fs_move：移动/重命名文件', value: 'fs_move' },
  { label: 'fs_delete：删除文件（需确认）', value: 'fs_delete' },
  { label: 'screenshot：截屏到相册', value: 'screenshot' },
  { label: 'reboot：重启 Switch（需确认）', value: 'reboot' },
  { label: 'shutdown：关机（需确认）', value: 'shutdown' },
  { label: 'note：仅备注记录', value: 'note' },
]
const CONFIRM_ACTIONS = ['reboot', 'shutdown', 'app_uninstall', 'fs_delete']

const stateLabels = {
  dispatched: '已下发',
  downloading: '下载中',
  installing: '安装中',
  done: '完成',
  failed: '失败',
}
const stateTypes = {
  dispatched: 'info',
  downloading: 'info',
  installing: 'warning',
  done: 'success',
  failed: 'error',
}
const jobLabels = {
  downloading: '平台下载中',
  dispatching: '准备推送',
  dispatched: '等待 Switch 安装',
  done: '已完成',
  failed: '失败',
}
const jobTypes = {
  downloading: 'info',
  dispatching: 'warning',
  dispatched: 'warning',
  done: 'success',
  failed: 'error',
}
const ACTION_LABELS = {
  install: '安装',
  note: '备注',
  reboot: '重启 Switch',
  shutdown: '关机',
  power_info: '状态 / 电量',
  app_list: '应用列表',
  app_uninstall: '卸载软件',
  fs_list: '列出目录',
  fs_tree: '目录树',
  fs_delete: '删除文件',
  fs_mkdir: '新建目录',
  fs_move: '移动/重命名',
  album_list: '相册列表',
  screenshot: '截屏',
}
const stateLabel = (state) => stateLabels[state] || state
const stateType = (state) => stateTypes[state] || 'default'
const actionLabel = (action) => ACTION_LABELS[action] || action
const jobStateLabel = (state) => jobLabels[state] || state
const jobStateType = (state) => jobTypes[state] || 'default'

const opForm = reactive({
  action: 'app_list',
  title_id: '',
  title: '',
  nsp_url: '',
  note: '',
  path: '',
  depth: 2,
  source: '',
  target: '',
})

const ASSET_BUTTON_LABELS = {
  'tseed-sysmodule.nsp': '下载 sysmodule',
  'tseed-bridge.nro': '下载 tseed-bridge',
  'install_sdcard.py': '下载安装脚本',
  'SHA256SUMS.txt': '下载 SHA256SUMS',
}
function assetButtonLabel(file) {
  return ASSET_BUTTON_LABELS[file] || `下载 ${file}`
}

function linkLabel(state) {
  if (state === 'online') return '已连接'
  if (state === 'offline') return '离线'
  return '待接入'
}
function linkType(state) {
  if (state === 'online') return 'success'
  if (state === 'offline') return 'default'
  return 'warning'
}
function machineLabel(dev) {
  const state = dev.machine_state
  if (state === 'idle') return '空闲'
  if (state === 'in_game') return `游戏中${dev.foreground_title ? ` · ${dev.foreground_title}` : ''}`
  if (state === 'installing') return '安装中'
  if (state === 'sleeping') return '休眠'
  return '未知'
}
function machineType(state) {
  if (state === 'idle') return 'success'
  if (state === 'in_game') return 'info'
  if (state === 'installing') return 'warning'
  return 'default'
}

function actionHint(action) {
  const hints = {
    install: '让 Switch 从 NSP 直链下载并安装；https 链接由 sysmodule v30+ 的 libcurl 下载。',
    note: '只记录一条备注，不会在设备上执行命令。',
    reboot: 'Switch 将立即重启（约 1 分钟后重新上线）。',
    shutdown: 'Switch 将进入关机状态，之后需要手动开机。',
    power_info: '返回当前电量、充电状态等电源信息。',
    app_list: '返回 SD 卡与 NAND 上已安装软件的 TitleID、版本与存储位置。',
    app_uninstall: '按 TitleID 卸载软件（含更新补丁），不可恢复。',
    fs_list: '列出 SD 卡指定目录；路径不能包含空格。',
    album_list: '列出 Switch 相册目录（默认 /emuMMC/SD00/Nintendo/Album）。',
    fs_tree: '递归列出指定目录树，深度 1-4。',
    fs_delete: '删除 SD 卡上的单个文件，不可恢复；路径不能包含空格。',
    fs_mkdir: '在 SD 卡上新建目录；路径不能包含空格。',
    fs_move: '移动或重命名 SD 卡上的文件/目录；路径不能包含空格。',
    screenshot: '调用 Switch 截屏接口保存当前画面到相册（受系统权限限制，结果见回传）。',
  }
  return hints[action] || ''
}

function relTime(ts) {
  if (!ts) return '—'
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - Number(ts))
  if (diff < 60) return `${diff} 秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  return fmtTime(ts)
}

function maskToken(token) {
  const text = String(token || '')
  if (text.length <= 14) return text
  return `${text.slice(0, 9)}…${text.slice(-4)}`
}

function tasksOf(deviceId) {
  return taskMap.value[deviceId] || []
}
function jobsOf(deviceId) {
  return jobMap.value[deviceId] || []
}
function firstLine(text) {
  const line = String(text || '').split('\n')[0] || ''
  return line.length > 140 ? `${line.slice(0, 140)}…` : line
}
function isBusy(dev, action) {
  return busyKey.value === `${dev.device_id}:${action}`
}

async function load({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    const data = await apiGet('/api/devices')
    devices.value = data.items || []
    await Promise.all(devices.value.map((dev) => Promise.all([loadTasks(dev.device_id), loadJobs(dev.device_id)])))
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设备失败')
  } finally {
    if (!silent) loading.value = false
  }
}

async function loadAssets() {
  if (!canWrite.value) return
  try {
    const data = await apiGet('/api/device-assets')
    assets.value = data.items || []
    assetsHint.value = data.hint || ''
  } catch {
    assets.value = []
    assetsHint.value = '设备端文件列表加载失败（仅管理员可下载）'
  }
}

async function loadTasks(deviceId) {
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId)}/tasks`)
    taskMap.value = { ...taskMap.value, [deviceId]: data.items || [] }
  } catch {
    taskMap.value = { ...taskMap.value, [deviceId]: [] }
  }
}

async function loadJobs(deviceId) {
  if (!canWrite.value) return
  try {
    const data = await apiGet(`/api/device-download-jobs?device_id=${encodeURIComponent(deviceId)}`)
    jobMap.value = { ...jobMap.value, [deviceId]: data.items || [] }
  } catch {
    jobMap.value = { ...jobMap.value, [deviceId]: [] }
  }
}

function openCreate() {
  createName.value = '我的 Switch'
  created.value = null
  tokenVisible.value = false
  createShow.value = true
}

async function submitCreate() {
  const name = createName.value.trim()
  if (!name) {
    message.warning('请填写 Switch 名称')
    return
  }
  creating.value = true
  try {
    const result = await apiPost('/api/devices', { name })
    created.value = result
    tokenVisible.value = true
    message.success('设备已创建，可以复制配置或下载部署包了')
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '创建设备失败')
  } finally {
    creating.value = false
  }
}

async function copyCreatedToken() {
  if (!created.value) return
  const ok = await copyText(created.value.token)
  message[ok ? 'success' : 'error'](ok ? 'Token 已复制到剪贴板' : '复制失败，请手动选择复制')
}

async function copyCreatedConfig() {
  if (!created.value) return
  const ok = await copyText(created.value.config)
  message[ok ? 'success' : 'error'](
    ok ? '配置已复制，请粘贴到 SD 卡 switch/agent/remote.conf' : '复制失败，请改用下载配置'
  )
}

function createdDownloadConfig() {
  if (!created.value) return
  downloadText(created.value.config, 'remote.conf')
}

function createdDownloadBundle() {
  if (!created.value) return
  downloadDeviceFile(created.value.device.device_id, 'bundle')
}

async function copyConfig(dev) {
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(dev.device_id)}/config`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载配置失败（HTTP ${resp.status}）`)
    const text = await resp.text()
    const ok = await copyText(text)
    message[ok ? 'success' : 'error'](
      ok ? '配置已复制，请粘贴到 SD 卡 switch/agent/remote.conf' : '复制失败，请改用下载配置'
    )
  } catch (cause) {
    message.error(cause.message || '复制配置失败')
  }
}

async function downloadConfig(dev) {
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(dev.device_id)}/config`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载配置失败（HTTP ${resp.status}）`)
    const text = await resp.text()
    downloadText(text, 'remote.conf')
  } catch (cause) {
    message.error(cause.message || '下载配置失败')
  }
}

async function downloadDeviceFile(deviceId, kind) {
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(deviceId)}/${kind}`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载失败（HTTP ${resp.status}）`)
    const blob = await resp.blob()
    const filename = `tsb-switch-${deviceId}.zip`
    triggerDownload(blob, filename)
  } catch (cause) {
    message.error(cause.message || '下载部署包失败')
  }
}

function downloadBundle(dev) {
  return downloadDeviceFile(dev.device_id, 'bundle')
}

async function downloadAsset(item) {
  try {
    const resp = await fetch(item.url, { credentials: 'same-origin' })
    if (!resp.ok) throw new Error(`下载失败（HTTP ${resp.status}）`)
    triggerDownload(await resp.blob(), item.file)
  } catch (cause) {
    message.error(cause.message || '下载文件失败')
  }
}

function downloadText(text, filename) {
  triggerDownload(new Blob([text], { type: 'text/plain;charset=utf-8' }), filename)
}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function rotateToken(dev) {
  dialog.warning({
    title: '重置 Token',
    content: `重置后「${dev.display_name}」的旧配置立即失效，设备需重新使用新配置才能上线。确定继续？`,
    positiveText: '确定重置',
    negativeText: '取消',
    onPositiveClick: async () => {
      rotatingId.value = dev.device_id
      try {
        const result = await apiPost(`/api/devices/${encodeURIComponent(dev.device_id)}/token/rotate`, {})
        message.success('Token 已重置，请重新复制配置到 Switch')
        created.value = result
        tokenVisible.value = true
        createName.value = dev.display_name
        createShow.value = true
        await load({ silent: true })
      } catch (cause) {
        message.error(cause.message || '重置 Token 失败')
      } finally {
        rotatingId.value = null
      }
    },
  })
}

function openRename(dev) {
  renameTarget.value = dev
  renameName.value = dev.display_name || ''
  renameShow.value = true
}

async function submitRename() {
  const name = renameName.value.trim()
  if (!name) {
    message.warning('请填写设备名称')
    return
  }
  renaming.value = true
  try {
    await apiPatch(`/api/devices/${encodeURIComponent(renameTarget.value.device_id)}`, { name })
    message.success('已重命名')
    renameShow.value = false
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '重命名失败')
  } finally {
    renaming.value = false
  }
}

function openDelete(dev) {
  deleteTarget.value = dev
  deleteConfirm.value = ''
  deleteShow.value = true
}

async function submitDelete() {
  const target = deleteTarget.value
  if (!target) return
  if (deleteConfirm.value.trim() !== target.device_id) {
    message.warning('请输入完整的 device_id 以确认删除')
    return
  }
  deleting.value = true
  try {
    await apiDelete(`/api/devices/${encodeURIComponent(target.device_id)}`, {
      confirm: deleteConfirm.value.trim(),
    })
    message.success('设备已删除')
    deleteShow.value = false
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '删除失败')
  } finally {
    deleting.value = false
  }
}

async function sendAction(dev, payload, busyAction = '') {
  const key = `${dev.device_id}:${busyAction || payload.action}`
  busyKey.value = key
  dispatching.value = dev.device_id
  try {
    await apiPost(`/api/devices/${encodeURIComponent(dev.device_id)}/dispatch`, payload)
    message.success('操作已下发，等待 Switch 执行')
    await Promise.all([loadTasks(dev.device_id), loadJobs(dev.device_id)])
    setTimeout(() => {
      loadTasks(dev.device_id)
      loadJobs(dev.device_id)
    }, 4500)
    setTimeout(() => {
      loadTasks(dev.device_id)
    }, 12000)
  } catch (cause) {
    message.error(cause.message || '下发失败')
  } finally {
    if (busyKey.value === key) busyKey.value = ''
    if (dispatching.value === dev.device_id) dispatching.value = null
  }
}

function confirmThenSend(dev, payload, busyAction, text) {
  dialog.warning({
    title: `确认${busyAction === 'reboot' ? '重启' : busyAction === 'shutdown' ? '关机' : busyAction === 'app_uninstall' ? '卸载软件' : '删除文件'}`,
    content: `${text} 目标设备：「${dev.display_name}」。操作不可撤销，确定继续？`,
    positiveText: '确认执行',
    negativeText: '取消',
    onPositiveClick: async () => {
      payload.confirmed = true
      await sendAction(dev, payload, busyAction)
    },
  })
}

function quickAction(dev, action, params = {}) {
  sendAction(dev, { action, params }, action)
}

function confirmQuick(dev, action) {
  const text = action === 'reboot' ? 'Switch 将立即重启。' : 'Switch 将关机，需要手动重新开机。'
  confirmThenSend(dev, { action, params: {} }, action, text)
}

function openResult(task) {
  resultTask.value = task
  resultShow.value = true
}

async function copyResult() {
  if (!resultTask.value) return
  const text = `#${resultTask.value.id} ${actionLabel(resultTask.value.action)}\n命令: ${resultTask.value.command || '-'}\n${resultTask.value.result_msg || ''}`
  const ok = await copyText(text)
  message[ok ? 'success' : 'warning'](ok ? '已复制结果' : '复制失败')
}

function buildPayload(dev) {
  const action = opForm.action
  const params = {}
  const payload = { action, params }
  if (action === 'install') {
    const nspUrl = opForm.nsp_url.trim()
    if (!nspUrl || !/^https?:\/\//i.test(nspUrl)) {
      message.warning('install 任务须提供 http/https NSP 直链')
      return null
    }
    payload.nsp_url = nspUrl
    payload.title_id = opForm.title_id.trim()
    payload.title = opForm.title.trim()
  } else if (action === 'note') {
    if (!opForm.note.trim()) {
      message.warning('请填写备注内容')
      return null
    }
    payload.title = opForm.note.trim()
  } else if (action === 'app_uninstall') {
    const tid = opForm.title_id.trim().toLowerCase()
    if (!/^[0-9a-f]{16}$/.test(tid)) {
      message.warning('卸载软件须填写 16 位十六进制 TitleID')
      return null
    }
    payload.title_id = tid
  } else if (action === 'fs_list' || action === 'album_list' || action === 'fs_tree') {
    if (opForm.path.trim()) params.path = opForm.path.trim()
    if (action === 'fs_tree') params.depth = Number(opForm.depth || 2)
  } else if (action === 'fs_delete' || action === 'fs_mkdir') {
    if (!opForm.path.trim()) {
      message.warning('请填写 SD 卡路径')
      return null
    }
    params.path = opForm.path.trim()
  } else if (action === 'fs_move') {
    if (!opForm.source.trim() || !opForm.target.trim()) {
      message.warning('请填写源路径与目标路径')
      return null
    }
    params.source = opForm.source.trim()
    params.target = opForm.target.trim()
  }
  return payload
}

async function submitAction(dev) {
  const payload = buildPayload(dev)
  if (!payload) return
  if (CONFIRM_ACTIONS.includes(payload.action)) {
    const what = payload.action === 'app_uninstall'
      ? `将卸载 TitleID ${payload.title_id} 的软件。`
      : payload.action === 'fs_delete'
        ? `将删除路径 ${payload.params.path}。`
        : payload.action === 'reboot'
          ? 'Switch 将立即重启。'
          : 'Switch 将关机，需要手动重新开机。'
    confirmThenSend(dev, payload, payload.action, what)
    return
  }
  await sendAction(dev, payload)
  if (payload.action !== 'install') {
    opForm.title_id = ''
    opForm.title = ''
    opForm.note = ''
    opForm.path = ''
    opForm.source = ''
    opForm.target = ''
  }
}

let pollTimer = null

onMounted(() => {
  load()
  loadAssets()
  pollTimer = setInterval(() => load({ silent: true }), 8000)
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>
