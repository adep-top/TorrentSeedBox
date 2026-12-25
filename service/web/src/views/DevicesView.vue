<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">设备接入</h1>
        <p class="page-sub">平台预配配置 → 复制到 Switch SD 卡 → 重启自动上线；设备主动出站心跳，平台不主动回连</p>
      </div>
      <div class="toolbar">
        <n-button v-if="isAdmin" type="primary" @click="openCreate">添加 Switch 设备</n-button>
        <n-button secondary @click="openOnboarding">接入新设备</n-button>
        <n-button size="small" secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <div class="device-refresh-bar">
      <span class="muted">{{ lastUpdatedText }} · 每 8 秒自动刷新</span>
      <n-button size="tiny" quaternary @click="autoRefresh = !autoRefresh">
        {{ autoRefresh ? '暂停自动刷新' : '恢复自动刷新' }}
      </n-button>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：可查看设备在线与机器状态，不能添加、重置 Token、下载配置或下发任务。" />

    <!-- 活跃告警置顶：只占一行，可直接跳转到运维详情 / 失败重试 -->
    <div v-if="alertEntries.length" class="device-alert-strip" role="status">
      <n-tag :type="alertType(alertEntries[0][1].level)" size="small" :bordered="false">告警</n-tag>
      <span class="alert-strip-text">{{ alertEntries[0][1].message }}</span>
      <span v-if="alertEntries.length > 1" class="muted">另有 {{ alertEntries.length - 1 }} 条</span>
      <span class="alert-strip-actions">
        <n-button v-if="hasRetryableItems && canWrite" size="tiny" secondary @click="openOps('ops-retry')">
          失败项重试（{{ retryableCount }}）
        </n-button>
        <n-button size="tiny" tertiary @click="openOps('ops-panel')">运维详情</n-button>
      </span>
    </div>

    <!-- 多设备快速定位，避免长页面里找设备 -->
    <div v-if="devices.length > 1" class="device-nav">
      <button
        v-for="dev in devices"
        :key="dev.device_id"
        type="button"
        class="device-nav-chip"
        @click="scrollToDevice(dev.device_id)"
      >
        <i class="nav-dot" :class="dev.link_state"></i>{{ dev.display_name }}
      </button>
    </div>

    <div v-if="devices.length === 0 && !loading" class="empty">
      还没有添加 Switch 设备：点击右上角「添加 Switch 设备」创建第一台，然后按下方「接入教程」把配置放进 Switch SD 卡。
    </div>

    <div v-for="dev in devices" :key="dev.device_id" :id="`device-${dev.device_id}`" class="share-card device-card">
      <div class="share-head">
        <div>
          <div class="device-title-row">
            <span class="task-title">{{ dev.display_name }}</span>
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
          <n-tag
            v-if="dev.link_state === 'online' && dev.sd_mounted === 0"
            type="error"
            size="small"
            :bordered="false"
          >
            SD 未挂载
          </n-tag>
          <n-tag
            v-else-if="dev.link_state === 'online' && dev.sd_mounted === 1"
            type="success"
            size="small"
            :bordered="false"
          >
            SD 已挂载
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
          <span v-if="sdSpace(dev) !== null && sdSpace(dev) !== undefined">
            SD 剩余 {{ fmtBytes(sdSpace(dev)) }}
          </span>
          <span v-if="dev.sd_mounted === 0" class="sd-warn">SD 卡未挂载，上传/下载将被拒绝</span>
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

      <div v-if="channelHint(dev)" class="device-channel-hint">
        <n-tag :type="channelTagType(channelHint(dev).state)" size="small" :bordered="false">
          {{ channelLabel(channelHint(dev).state) }}
        </n-tag>
        <span>{{ channelHint(dev).explain }}</span>
        <span v-if="channelHint(dev).clock_offset_sec !== null && channelHint(dev).clock_offset_sec !== undefined" class="muted">
          · 时钟偏差 {{ clockOffsetText(channelHint(dev).clock_offset_sec) }}（{{ channelHint(dev).clock_status === 'warn' ? '偏差过大' : channelHint(dev).clock_status === 'notice' ? '留意' : '正常' }}）
        </span>
      </div>

      <div v-if="isAdmin || canWrite" class="actions-row device-actions device-actions-grouped">
        <span v-if="isAdmin && dev.has_config" class="device-action-group">
          <n-button size="small" secondary @click="copyConfig(dev)">复制配置</n-button>
          <n-button size="small" secondary @click="downloadConfig(dev)">下载配置</n-button>
          <n-button size="small" secondary @click="downloadBundle(dev)">下载部署包</n-button>
        </span>
        <span v-if="isAdmin" class="device-action-group">
          <n-button size="small" secondary :loading="rotatingId === dev.device_id" @click="rotateToken(dev)">
            {{ dev.has_config ? '重置 Token' : '重置 Token 并生成配置' }}
          </n-button>
          <n-button size="small" secondary @click="openAcl(dev)">权限</n-button>
          <n-button size="small" secondary @click="openRename(dev)">重命名</n-button>
        </span>
        <span v-if="isAdmin || canWrite" class="device-action-group">
          <n-button
            size="small"
            secondary
            :loading="diagLogRefreshId === dev.device_id"
            :disabled="diagLogState[dev.device_id]?.waiting"
            @click="refreshDiagnosticLog(dev)"
          >
            刷新日志
          </n-button>
          <n-button
            size="small"
            secondary
            :loading="diagPackId === dev.device_id"
            @click="downloadDiagnosticPack(dev)"
          >
            导出诊断包
          </n-button>
        </span>
        <n-button v-if="isAdmin" size="small" type="error" secondary class="device-danger-btn" @click="openDelete(dev)">删除</n-button>
      </div>

      <div v-if="diagLogState[dev.device_id]" class="diag-log-status" :class="diagLogState[dev.device_id].status">
        <template v-if="diagLogState[dev.device_id].waiting">
          <span>后台抓取中…已等待 {{ diagLogState[dev.device_id].elapsed }}s</span>
        </template>
        <template v-else-if="diagLogState[dev.device_id].status === 'success'">
          <span>
            日志已刷新：{{ diagLogState[dev.device_id].result.lines }} 行 /
            {{ fmtBytes(diagLogState[dev.device_id].result.tail_bytes) }}
            <template v-if="diagLogState[dev.device_id].result.elapsed_ms != null">
              · 耗时 {{ diagLogState[dev.device_id].result.elapsed_ms }} ms
            </template>
            <template v-if="diagLogState[dev.device_id].result.stale"> · 缓存已过期</template>
          </span>
        </template>
        <template v-else-if="diagLogState[dev.device_id].status === 'failed'">
          <span>
            日志刷新失败：{{ diagLogState[dev.device_id].reason }}<template v-if="diagLogState[dev.device_id].message"> — {{ diagLogState[dev.device_id].message }}</template>
          </span>
          <n-button v-if="isAdmin || canWrite" size="tiny" secondary @click="refreshDiagnosticLog(dev)">重试</n-button>
        </template>
        <template v-else>
          <span>{{ diagLogState[dev.device_id].message || '日志刷新在后台进行中' }}</span>
        </template>
      </div>

      <!-- 远程控制台：按设备权限显隐；只读瓦片需 view，安装/合集需 install，系统控制需 danger -->
      <SwitchRemotePanel
        v-if="canPerm(dev.device_id, 'view')"
        :dev="dev"
        :permissions="permsOf(dev.device_id)"
        @updated="load({ silent: true })"
      />

      <!-- 磁力推送任务：默认折叠，展开后按状态筛选 + 限长滚动 -->
      <div v-if="canPerm(dev.device_id, 'install') && jobsOf(dev.device_id).length" class="device-subpanel">
        <div class="device-subpanel-head" @click="toggleDeviceDetail('jobs', dev.device_id)">
          <div class="device-subpanel-title">
            <h2 class="panel-title">磁力推送任务（{{ jobsOf(dev.device_id).length }}）</h2>
            <span class="muted">进行中 {{ activeJobsOf(dev.device_id).length }} · 失败 {{ failedJobsOf(dev.device_id).length }}</span>
          </div>
          <n-button size="tiny" quaternary @click.stop="toggleDeviceDetail('jobs', dev.device_id)">
            {{ jobsExpanded[dev.device_id] ? '收起' : '展开查看' }}
          </n-button>
        </div>
        <div v-if="jobsExpanded[dev.device_id]" class="device-subpanel-body">
          <div class="device-subpanel-filter">
            <n-select :value="jobFilter[dev.device_id] || 'all'" size="tiny" :options="jobFilterOptions" style="width: 120px" @update:value="(value) => setJobFilter(dev.device_id, value)" />
            <span class="muted">显示 {{ visibleJobsOf(dev.device_id).length }} / {{ filteredJobsOf(dev.device_id).length }} 条</span>
          </div>
          <div v-if="!filteredJobsOf(dev.device_id).length" class="empty-inline">该状态下暂无任务。</div>
          <div v-else class="device-log-scroll" :class="{ 'timeline-open': hasOpenJobTimeline(dev.device_id) }">
            <div
              v-for="job in visibleJobsOf(dev.device_id)"
              :key="job.id"
              class="job-row"
            >
              <div class="job-row-head">
                <n-tag :type="jobStateType(job.state)" size="small" :bordered="false">{{ jobStateLabel(job.state) }}</n-tag>
                <span class="job-row-title">{{ job.title || `任务 #${job.torrent_task_id}` }}</span>
                <span v-if="job.file_name" class="mono job-row-file">{{ job.file_name }}</span>
              </div>
              <div class="job-row-meta muted">
                <span>平台下载 {{ fmtPct(job.progress) }} · {{ fmtBytes(job.downloaded_bytes) }} / {{ fmtBytes(job.total_size) }}</span>
                <span>{{ fmtTime(job.updated_at) }}</span>
              </div>
              <div v-if="job.convert_state === 'converting'" class="meta-row" style="margin-top: 2px">
                <span class="muted">
                  转换 {{ fmtPct(job.convert_progress) }} · {{ fmtBytes(job.convert_bytes) }} / {{ fmtBytes(job.convert_total) }}<template v-if="job.convert_eta_sec != null"> · 约 {{ fmtDuration(job.convert_eta_sec) }}</template>
                </span>
              </div>
              <n-progress
                v-if="jobInFlight(job.state)"
                type="line"
                style="margin-top: 4px"
                :percentage="Math.round((job.progress || 0) * 1000) / 10"
                :height="5"
                :show-indicator="false"
                :status="job.state === 'done' ? 'success' : undefined"
              />
              <div v-if="job.error" class="error-text" style="margin-top: 4px">{{ job.error }}</div>
              <div class="meta-row job-timeline-actions">
                <n-button size="tiny" quaternary @click.stop="toggleJobTimeline(job)">
                  {{ jobTimelineOpen[job.id] ? '收起时间线' : '时间线' }}
                </n-button>
              </div>
              <div v-if="jobTimelineOpen[job.id]" class="job-timeline">
                <div v-if="jobTimelineLoading[job.id]" class="muted">时间线加载中…</div>
                <div v-else-if="!jobTimelines[job.id]" class="error-text">时间线加载失败</div>
                <template v-else>
                  <div
                    v-for="stage in jobTimelines[job.id].stages"
                    :key="stage.stage"
                    class="job-timeline-stage"
                  >
                    <span class="stage-dot" :class="`stage-${stage.status}`" />
                    <div class="stage-body">
                      <div class="meta-row">
                        <n-tag :type="stageTagType(stage.status)" size="small" :bordered="false">
                          {{ stage.label }}
                        </n-tag>
                        <span class="muted">{{ stageStatusText(stage) }}</span>
                        <span v-if="stage.duration_ms != null" class="muted">
                          耗时 {{ fmtDuration(Math.round(stage.duration_ms / 1000)) }}
                        </span>
                        <span v-if="stage.derived" class="muted">派生</span>
                      </div>
                      <div class="meta-row muted">
                        <span>{{ fmtStageTime(stage.started_at) }} → {{ fmtStageTime(stage.finished_at) }}</span>
                        <span v-if="stage.bytes != null"> · {{ fmtBytes(stage.bytes) }}</span>
                        <span v-if="stage.rate_bps != null"> · {{ fmtRate(stage.rate_bps) }}</span>
                        <span v-if="stage.retries != null"> · 重试 {{ stage.retries }}</span>
                        <span v-if="stage.reason" class="stage-reason"> · {{ stage.reason }}</span>
                      </div>
                      <div v-if="stage.note" class="meta-row muted">{{ stage.note }}</div>
                    </div>
                  </div>
                  <div class="meta-row job-timeline-totals muted">
                    总耗时 {{ fmtDuration(Math.round((jobTimelines[job.id].totals.total_duration_ms || 0) / 1000)) }}
                    · 下载 {{ jobTimelines[job.id].totals.download_bytes == null ? '—' : fmtBytes(jobTimelines[job.id].totals.download_bytes) }}
                    · 安装 rc={{ jobTimelines[job.id].totals.install_rc ?? '—' }}
                    · 重试 {{ jobTimelines[job.id].totals.retries_total }}
                  </div>
                  <div
                    v-if="job.state === 'failed' && canWrite && canPerm(job.device_id, 'install')"
                    class="meta-row"
                  >
                    <n-button
                      size="tiny"
                      type="primary"
                      :loading="retryingId === `job:${job.id}`"
                      @click="retryJob(job)"
                    >
                      重试
                    </n-button>
                  </div>
                </template>
              </div>
            </div>
          </div>
          <button
            v-if="filteredJobsOf(dev.device_id).length > 5"
            type="button"
            class="show-more-btn"
            @click="showAllJobs = { ...showAllJobs, [dev.device_id]: !showAllJobs[dev.device_id] }"
          >
            {{ showAllJobs[dev.device_id] ? '收起为最近 5 条' : `显示全部 ${filteredJobsOf(dev.device_id).length} 条` }}
          </button>
        </div>
      </div>

      <!-- 最近活动：默认折叠，展开后限长滚动，支持逐条详情 -->
      <div v-if="activityOf(dev.device_id).length" class="device-subpanel">
        <div class="device-subpanel-head" @click="toggleDeviceDetail('activity', dev.device_id)">
          <div class="device-subpanel-title">
            <h2 class="panel-title">最近活动（{{ activityOf(dev.device_id).length }}）</h2>
            <span v-if="!activityExpanded[dev.device_id] && activityOf(dev.device_id).length" class="muted">
              最新：{{ eventLabel(activityOf(dev.device_id)[0].event_type) }} · {{ relTime(activityOf(dev.device_id)[0].created_at) }}
            </span>
          </div>
          <n-button size="tiny" quaternary @click.stop="toggleDeviceDetail('activity', dev.device_id)">
            {{ activityExpanded[dev.device_id] ? '收起' : '展开查看' }}
          </n-button>
        </div>
        <div v-if="activityExpanded[dev.device_id]" class="device-subpanel-body">
          <div class="device-log-scroll">
            <div
              v-for="event in visibleActivityOf(dev.device_id)"
              :key="event.id"
              class="activity-row"
              :class="{ expanded: expandedActivity.has(event.id) }"
            >
              <div class="meta-row activity-main" @click="toggleActivity(event.id)">
                <n-tag :type="eventType(event.event_type)" size="small" :bordered="false">
                  {{ eventLabel(event.event_type) }}
                </n-tag>
                <span class="activity-message">{{ event.message }}</span>
                <span class="muted">{{ deliveryLabel(event.delivery) }}</span>
                <span class="muted">{{ relTime(event.created_at) }}</span>
                <n-button size="tiny" quaternary @click.stop="toggleActivity(event.id)">
                  {{ expandedActivity.has(event.id) ? '收起' : '详情' }}
                </n-button>
              </div>
              <div
                v-if="expandedActivity.has(event.id) && event.detail && Object.keys(event.detail).length"
                class="activity-detail"
              >
                <pre>{{ JSON.stringify(event.detail, null, 2) }}</pre>
              </div>
            </div>
          </div>
          <button
            v-if="activityOf(dev.device_id).length > 8"
            type="button"
            class="show-more-btn"
            @click="showAllActivity = { ...showAllActivity, [dev.device_id]: !showAllActivity[dev.device_id] }"
          >
            {{ showAllActivity[dev.device_id] ? '收起为最近 8 条' : `显示全部 ${activityOf(dev.device_id).length} 条` }}
          </button>
        </div>
      </div>

      </div>

    <!-- 运维统计、指标与日志：设备卡片之后，默认折叠 -->
    <div class="ops-drawer">
      <div class="panel ops-drawer-bar" id="ops-panel">
        <div class="ops-drawer-summary">
          <h2 class="panel-title">运维统计与告警</h2>
          <span v-if="stats" class="muted">在线率 {{ fmtPct(stats.devices.online_rate) }}</span>
          <span v-if="alertEntries.length" class="muted">活跃告警 {{ alertEntries.length }}</span>
          <span v-if="hasRetryableItems && canWrite" class="muted">可重试失败项 {{ retryableCount }}</span>
        </div>
        <n-button size="small" secondary @click="opsOpen = !opsOpen">
          {{ opsOpen ? '收起运维面板' : '展开运维面板' }}
        </n-button>
      </div>

      <div v-show="opsOpen">
        <div class="panel stats-panel">
          <div class="device-guide-head">
            <h2 class="panel-title">运维统计</h2>
            <span class="muted">在线率 · 离线原因 · 传输成功/失败/取消与字节数</span>
          </div>
          <div v-if="statsLoading && !stats" class="muted">统计加载中…</div>
          <div v-else-if="!stats || stats.devices.total === 0" class="empty-inline">
            还没有设备与传输记录，接入后这里展示在线率与传输统计。
          </div>
          <div v-else class="stats-grid">
            <div class="stat-item">
              <span class="stat-label">在线率</span>
              <span class="stat-value">{{ fmtPct(stats.devices.online_rate) }}</span>
              <span class="muted">{{ stats.devices.online }}/{{ stats.devices.total }} 在线 · {{ stats.devices.offline }} 离线</span>
            </div>
            <div class="stat-item">
              <span class="stat-label">离线原因</span>
              <span v-if="reasonEntries.length" class="muted">
                <span v-for="reason in reasonEntries" :key="reason.key" class="reason-chip">
                  {{ reasonLabel(reason.key) }} {{ reason.count }}
                </span>
              </span>
              <span v-else class="muted">暂无离线记录</span>
            </div>
            <div class="stat-item">
              <span class="stat-label">传输结果</span>
              <span class="muted">
                成功 {{ stateCount('done') }} · 失败 {{ stateCount('failed') }} · 取消 {{ stateCount('canceled') }}
              </span>
              <span class="muted">共 {{ fmtBytes(stats.transfers.total.bytes) }}</span>
            </div>
            <div class="stat-item">
              <span class="stat-label">平均耗时</span>
              <span class="stat-value">{{ fmtDuration(stats.transfers.avg_duration_sec) }}</span>
            </div>
          </div>
        </div>

        <!-- E4 可观测性与告警面板：只读聚合，写操作按权限隐藏 -->
        <div class="panel obs-panel">
          <div class="device-guide-head">
            <h2 class="panel-title">运行指标与告警</h2>
            <span class="muted">成功率 · 失败原因 · 传输速度 · 存储趋势 · 离线/崩溃时间线</span>
          </div>
          <div v-if="metricsLoading && !metrics" class="muted">指标加载中…</div>
          <div v-else-if="!metrics" class="empty-inline">指标加载失败，稍后可点「刷新」重试。</div>
          <template v-else>
            <div v-if="alertEntries.length" class="alert-row">
              <n-tag
                v-for="[key, alert] in alertEntries"
                :key="key"
                :type="alertType(alert.level)"
                size="small"
                :bordered="false"
              >
                {{ alert.message }}<span v-if="alert.silenced" class="muted"> · 已静默</span>
              </n-tag>
            </div>
            <div v-else-if="alerts && alerts.enabled" class="muted">当前无激活告警。</div>
            <div v-else-if="alerts && !alerts.enabled" class="muted">告警总开关已关闭（阈值规则未外发）。</div>

            <div class="stats-grid">
              <div class="stat-item">
                <span class="stat-label">任务成功率</span>
                <span class="stat-value">{{ fmtPct(metrics.tasks.success_rate) }}</span>
                <span class="muted">{{ metrics.tasks.done }}/{{ metrics.tasks.success_rate_denominator }} 终态 · 失败 {{ metrics.tasks.failed }}</span>
              </div>
              <div class="stat-item">
                <span class="stat-label">Job 成功率</span>
                <span class="stat-value">{{ fmtPct(metrics.download_jobs.success_rate) }}</span>
                <span class="muted">{{ metrics.download_jobs.done }}/{{ metrics.download_jobs.success_rate_denominator }} 终态 · 失败 {{ metrics.download_jobs.failed }}</span>
              </div>
              <div class="stat-item">
                <span class="stat-label">传输总量</span>
                <span class="stat-value">{{ fmtBytes(metrics.transfers.total.bytes) }}</span>
                <span class="muted">
                  平均 {{ metrics.transfers.total.avg_rate_bps ? `${fmtBytes(metrics.transfers.total.avg_rate_bps)}/s` : '—' }}
                  · 峰值 {{ metrics.transfers.total.peak_rate_bps ? `${fmtBytes(metrics.transfers.total.peak_rate_bps)}/s` : '—' }}
                </span>
              </div>
              <div class="stat-item">
                <span class="stat-label">平均转换耗时</span>
                <span class="stat-value">{{ fmtDuration(metrics.conversion.avg_duration_sec) }}</span>
                <span class="muted">
                  样本 {{ metrics.conversion.sample_count }} · 峰值内存 {{ metrics.conversion.peak_memory_rss ? fmtBytes(metrics.conversion.peak_memory_rss) : '暂无采样' }}
                </span>
              </div>
            </div>

            <div class="obs-cols">
              <div class="obs-col">
                <h3 class="obs-subtitle">任务失败原因</h3>
                <div v-if="!failureReasons.length" class="muted">窗口内无失败任务。</div>
                <div v-for="reason in failureReasons" :key="`t-${reason.bucket}-${reason.reason}`" class="reason-row">
                  <span class="reason-bar" :style="{ width: `${(reason.count / maxReasonCount) * 100}%` }" />
                  <span class="reason-text">{{ reason.reason }}</span>
                  <span class="reason-count">{{ reason.count }}</span>
                </div>
              </div>
              <div class="obs-col">
                <h3 class="obs-subtitle">下载 Job 失败原因</h3>
                <div v-if="!jobFailureReasons.length" class="muted">窗口内无失败 Job。</div>
                <div v-for="reason in jobFailureReasons" :key="`j-${reason.bucket}-${reason.reason}`" class="reason-row">
                  <span class="reason-bar" :style="{ width: `${(reason.count / maxReasonCount) * 100}%` }" />
                  <span class="reason-text">{{ reason.reason }}</span>
                  <span class="reason-count">{{ reason.count }}</span>
                </div>
              </div>
            </div>

            <div class="obs-section">
              <h3 class="obs-subtitle">SD 存储趋势</h3>
              <div v-if="!storageLatest" class="muted">暂无心跳快照，接入后这里展示剩余空间趋势。</div>
              <template v-else>
                <svg viewBox="0 0 320 96" class="storage-trend" role="img" aria-label="SD 剩余空间趋势">
                  <polyline :points="storagePath" fill="none" stroke="#2080f0" stroke-width="2" />
                </svg>
                <div class="muted">
                  最新 {{ storageLatest.sd_free !== null && storageLatest.sd_free !== undefined ? fmtBytes(storageLatest.sd_free) : '未知' }}
                  / {{ storageLatest.sd_total !== null && storageLatest.sd_total !== undefined ? fmtBytes(storageLatest.sd_total) : '未知' }}
                  · 采样点 {{ storagePoints.length || storageDaily.length }}
                  <span v-if="!storagePoints.length && storageDaily.length">（按日聚合，缺采样不插值）</span>
                </div>
              </template>
            </div>

            <div class="obs-section">
              <h3 class="obs-subtitle">近期传输速率快照</h3>
              <div v-if="!sampledTransfers.length" class="muted">窗口内无有效速率采样；终态速率按字节/耗时估算，未采样传输不插值。</div>
              <div v-else class="device-log-scroll" :class="{ 'timeline-open': hasOpenJobTimeline(dev.device_id) }">
                <div v-for="s in sampledTransfers" :key="s.transfer_id" class="reason-row">
                  <span class="reason-text">{{ s.direction === 'upload' ? '设备→平台' : '平台→设备' }} · 传输 #{{ s.transfer_id }}</span>
                  <span class="reason-count">{{ fmtBytes(latestRate(s)) }}/s</span>
                </div>
              </div>
            </div>

            <div class="obs-section">
              <div class="obs-subtitle-row">
                <h3 class="obs-subtitle">离线 / 崩溃时间线（{{ timelineItems.length }}）</h3>
                <div class="obs-controls">
                  <n-select v-model:value="timelineRange" size="tiny" :options="timelineRangeOptions" style="width: 96px" />
                  <n-select v-model:value="timelineFilter" size="tiny" :options="timelineOptions" style="width: 100px" />
                </div>
              </div>
              <div v-if="!timelineItems.length" class="muted">所选范围内无离线/崩溃事件。</div>
              <template v-else>
                <div class="device-log-scroll">
                  <div v-for="item in visibleTimelineItems" :key="item.id" class="timeline-row">
                    <n-tag :type="eventType(item.event_type)" size="tiny" :bordered="false">{{ eventLabel(item.event_type) }}</n-tag>
                    <span class="timeline-message">{{ cleanEventMessage(item) }}</span>
                    <span class="muted">{{ relTime(item.created_at) }}</span>
                  </div>
                </div>
                <button v-if="timelineItems.length > 8" type="button" class="show-more-btn" @click="showAllTimeline = !showAllTimeline">
                  {{ showAllTimeline ? '收起为最近 8 条' : `显示全部 ${timelineItems.length} 条` }}
                </button>
              </template>
            </div>

            <div v-if="canWrite" id="ops-retry" class="obs-section">
              <div class="obs-subtitle-row">
                <h3 class="obs-subtitle">失败项重试（{{ retryableCount }}）</h3>
                <span class="muted">仅展示可重试项；危险动作不可一键重试</span>
              </div>
              <div v-if="!hasRetryableItems" class="muted">当前没有可重试的失败项。</div>
              <template v-else>
                <div class="device-log-scroll">
                  <div v-for="item in visibleRetryItems" :key="item.key" class="retry-row">
                    <span>{{ item.label }}</span>
                    <n-button size="tiny" type="primary" :loading="retryingId === item.key" @click="item.run()">
                      重试
                    </n-button>
                  </div>
                </div>
                <button v-if="retryItems.length > 6" type="button" class="show-more-btn" @click="showAllRetry = !showAllRetry">
                  {{ showAllRetry ? '收起为最近 6 条' : `显示全部 ${retryItems.length} 条` }}
                </button>
              </template>
            </div>
          </template>
        </div>
      </div>
    </div>

    <!-- 接入教程 + 设备端文件下载：无设备时默认展开，有设备时默认折叠 -->
    <div class="panel device-guide">
      <div class="device-guide-head">
        <div>
          <h2 class="panel-title">接入教程</h2>
          <span v-if="devices.length === 0 || guideOpen" class="muted">没有设备也可以先添加一台 Switch，平台会生成专属 token 与 remote.conf</span>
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
            <strong>拿配置和固件：</strong>在设备行点「下载部署包」，一次拿到专属 <code>remote.conf</code> 与设备端文件；只想拿配置时点「复制配置」/「下载配置」。
          </li>
          <li v-if="isAdmin">
            <strong>解压拖进 SD 卡：</strong>解压下载的 <code>tsb-switch-&lt;device_id&gt;.zip</code>，把里面的 <code>atmosphere</code> 与
            <code>switch</code> 两个文件夹整个拖到 SD 卡根目录（已有同名目录时选「合并」）；
            空文件 <code>flags/boot2.flag</code>、<code>awake.flag</code> 与 <code>remote.conf</code> 已在包里摆好，不用改名、不用新建。
          </li>
          <li v-else>
            <strong>解压拖进 SD 卡：</strong>把部署包里的 <code>atmosphere</code> 与 <code>switch</code> 两个文件夹拖到 SD 卡根目录，插回 Switch 重启。
          </li>
          <li>
            <strong>重启上线：</strong>插回 SD 卡重启 Switch，约 15 秒内设备会从「待接入」变为「已连接」，并显示空闲 / 游戏中 / 安装中等机器状态。
          </li>
        </ol>

        <template v-if="isAdmin">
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
            <li>点「下载一键部署包」拿到 <code>tsb-switch-&lt;device_id&gt;.zip</code>，解压后里面有 <code>atmosphere</code> 与 <code>switch</code> 两个文件夹。</li>
            <li>把这两个文件夹整个拖到 SD 卡根目录（已有同名目录时选「合并」）；<code>remote.conf</code>、<code>boot2.flag</code>、<code>awake.flag</code> 已在包里摆好。</li>
            <li>插卡重启 Switch，约 15 秒后回到本页，设备会变为「已连接」。</li>
          </ol>
        </div>
        <div class="actions-row" style="margin-top: 14px">
          <n-button @click="createShow = false">完成</n-button>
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

    <!-- 设备 ACL 授权（仅管理员） -->
    <n-modal v-model:show="aclShow" preset="card" title="设备权限授权" style="width: 560px; max-width: 94vw">
      <p class="muted" style="margin-top: 0">
        按邮箱限定可访问这台设备的账号与分级权限；未被授权的只读账号在列表与详情中均不可见。
      </p>
      <div v-if="aclEntries.length" class="panel" style="margin-bottom: 12px">
        <div v-for="entry in aclEntries" :key="entry.id" class="acl-row">
          <div class="meta-row">
            <code>{{ entry.actor_kind }}:{{ entry.actor_key }}</code>
            <n-tag v-for="p in entry.permissions" :key="p" size="small" :bordered="false">
              {{ aclPermLabel(p) }}
            </n-tag>
          </div>
          <n-button size="tiny" secondary @click="revokeAcl(entry)">撤销</n-button>
        </div>
      </div>
      <div class="form-grid">
        <div class="form-row full">
          <span class="form-label">授权对象邮箱</span>
          <n-input v-model:value="aclActorKey" placeholder="如：guest@example.test" />
        </div>
        <div class="form-row full">
          <span class="form-label">权限分级</span>
          <div class="acl-checks">
            <n-checkbox v-model:checked="aclPerms.view">查看</n-checkbox>
            <n-checkbox v-model:checked="aclPerms.transfer">文件传输</n-checkbox>
            <n-checkbox v-model:checked="aclPerms.install">安装下发</n-checkbox>
            <n-checkbox v-model:checked="aclPerms.danger">危险操作</n-checkbox>
          </div>
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="aclSaving" @click="saveAcl">保存授权</n-button>
        <n-button @click="aclShow = false">关闭</n-button>
      </div>
    </n-modal>
    <!-- I3 接入新设备向导：选择设备 → 下载模板/部署包 → SD 写入步骤 → 连通性自检 -->
    <n-modal v-model:show="onboardingShow" preset="card" title="接入新设备向导" style="width: 720px; max-width: 94vw">
      <div class="onb-steps">
        <div
          v-for="step in onboardingSteps"
          :key="step.n"
          class="onb-step-chip"
          :class="{ active: onboardingStep === step.n, done: onboardingStep > step.n }"
        >
          {{ step.n }}. {{ step.label }}
        </div>
      </div>

      <!-- ① 选择 / 创建设备 -->
      <div v-if="onboardingStep === 1" class="onb-body">
        <div class="form-row full">
          <span class="form-label">选择要接入的 Switch 设备</span>
          <n-select v-model:value="onboardingDeviceId" :options="onboardingDeviceOptions" placeholder="选择已有设备" />
        </div>
        <p class="muted" style="margin: 10px 0 0">
          还没有设备？{{ isAdmin ? '点「添加 Switch 设备」先创建一台，平台会生成 device_id 与专属 token。' : '请联系管理员创建设备后再继续。' }}
        </p>
        <div class="actions-row" style="margin-top: 16px">
          <n-button v-if="isAdmin" secondary @click="openCreate">添加 Switch 设备</n-button>
          <n-button type="primary" :disabled="!onboardingDeviceId" @click="onboardingNext">下一步</n-button>
        </div>
      </div>

      <!-- ② 下载 conf 模板与部署包 -->
      <div v-if="onboardingStep === 2" class="onb-body">
        <p class="muted" style="margin-top: 0">
          向导配置为<strong>占位模板</strong>，不含真实 token；真实凭据仍走既有配置 / 部署包下载入口。
        </p>
        <div class="device-action-group">
          <template v-if="isAdmin">
            <n-button size="small" secondary @click="downloadOnboardingConf">下载配置模板</n-button>
            <n-button size="small" secondary @click="downloadOnboardingBundle">下载部署包</n-button>
            <n-button size="small" secondary @click="downloadOnboardingRealConfig">下载 remote.conf（含 Token）</n-button>
          </template>
          <span v-else class="muted">当前为只读账号：配置模板与部署包下载入口仅管理员可见。</span>
        </div>
        <div class="panel" style="margin-top: 12px">
          <span class="form-label">配置模板预览（占位符）</span>
          <pre class="onb-pre">{{ onboardingTemplate.conf_template }}</pre>
        </div>
        <div class="actions-row" style="margin-top: 16px">
          <n-button @click="onboardingStep = 1">上一步</n-button>
          <n-button type="primary" @click="onboardingNext">下一步</n-button>
        </div>
      </div>

      <!-- ③ SD 卡写入步骤 -->
      <div v-if="onboardingStep === 3" class="onb-body">
        <ol class="guide-steps">
          <li v-for="(step, idx) in onboardingTemplate.sd_steps" :key="idx">
            <strong>{{ step.title }}</strong>：{{ step.detail }}
          </li>
        </ol>
        <div class="panel" style="margin-top: 12px">
          <span class="form-label">SD 卡文件清单</span>
          <div v-for="file in onboardingTemplate.sd_files" :key="file.path" class="meta-row onb-file-row">
            <code>{{ file.path }}</code>
            <span class="muted">{{ file.encoding }}</span>
            <span class="muted">{{ file.description }}</span>
          </div>
        </div>
        <div class="actions-row" style="margin-top: 16px">
          <n-button @click="onboardingStep = 2">上一步</n-button>
          <n-button type="primary" @click="onboardingNext">下一步</n-button>
        </div>
      </div>

      <!-- ④ 连通性自检 -->
      <div v-if="onboardingStep === 4" class="onb-body">
        <div v-if="onboardingLoading" class="muted">正在读取设备状态…</div>
        <template v-else-if="onboardingState">
          <div class="meta-row">
            <n-tag :type="onboardingStateTagType" size="small" :bordered="false">{{ onboardingStateLabel }}</n-tag>
            <span v-if="onboardingState.last_seen_at">最近心跳 {{ relTime(onboardingState.last_seen_at) }}</span>
            <span v-if="onboardingState.firmware">固件 {{ onboardingState.firmware }}</span>
          </div>
          <div v-for="reason in onboardingState.reasons" :key="reason" class="onb-reason">{{ reason }}</div>
          <div v-if="onboardingTimedOut" class="onb-reason">等待超时：仍未收到心跳，请按下方错误码逐项排查后重试。</div>
          <div class="panel" style="margin-top: 12px">
            <span class="form-label">常见错误码排查</span>
            <div v-for="item in onboardingState.troubleshooting" :key="item.code" class="onb-trouble">
              <div class="meta-row">
                <n-tag size="small" :bordered="false">{{ item.code }}</n-tag>
                <strong>{{ item.title }}</strong>
              </div>
              <div class="muted">{{ item.advice }}</div>
            </div>
          </div>
        </template>
        <div class="actions-row" style="margin-top: 16px">
          <n-button @click="onboardingStep = 3">上一步</n-button>
          <n-button @click="onboardingShow = false">完成</n-button>
        </div>
      </div>
    </n-modal>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { apiDelete, apiFetchBlob, apiGet, apiPatch, apiPost, apiPut, copyText, fmtBytes, fmtDuration, fmtPct, fmtTime, saveBlob } from '../api'
import { canWrite } from '../auth'
import { canDevice, permissionState } from '../permission'
import { dialog, message } from '../ui'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'
import SwitchRemotePanel from '../components/SwitchRemotePanel.vue'

const devices = ref([])
const jobMap = ref({})
const activityMap = ref({})
const expandedActivity = ref(new Set())
const loading = ref(false)
const rotatingId = ref(null)
const diagPackId = ref(null)
const diagLogRefreshId = ref(null)
// 日志后台抓取状态：device_id -> { status, waiting, elapsed, result, reason, message }
const diagLogState = ref({})
const diagPollTimers = {}
let diagElapsedTimer = null
const guideOpen = ref(false)
// 页面信息架构：设备卡片置顶，运维统计与长日志默认折叠；自动刷新可暂停
const opsOpen = ref(false)
const autoRefresh = ref(true)
const lastUpdatedAt = ref(null)
const lastUpdatedText = computed(() =>
  lastUpdatedAt.value ? `更新于 ${fmtTime(Math.floor(lastUpdatedAt.value / 1000))}` : '正在加载'
)
const jobsExpanded = ref({})
const activityExpanded = ref({})
const jobFilter = ref({})
const showAllJobs = ref({})
const showAllActivity = ref({})
const showAllTimeline = ref(false)
const showAllRetry = ref(false)

// I3 接入新设备向导（docs/17 §I I3）：只读轮询真实心跳状态，不触发设备写命令
const onboardingShow = ref(false)
const onboardingStep = ref(1)
const onboardingDeviceId = ref(null)
const onboardingTemplate = ref({
  conf_template: '',
  fields: [],
  sd_steps: [],
  sd_files: [],
  troubleshooting: [],
  token_note: '',
})
const onboardingState = ref(null)
const onboardingLoading = ref(false)
const onboardingTimedOut = ref(false)
const ONBOARDING_POLL_SEC = 5
const ONBOARDING_TIMEOUT_SEC = 120
let onboardingPollTimer = null
let onboardingElapsed = 0
const onboardingSteps = [
  { n: 1, label: '选择设备' },
  { n: 2, label: '下载模板 / 部署包' },
  { n: 3, label: '写入 SD 卡' },
  { n: 4, label: '连通性自检' },
]
const onboardingDeviceOptions = computed(() =>
  devices.value.map((d) => ({ label: d.display_name, value: d.device_id }))
)
const onboardingStateLabel = computed(() => {
  const map = { waiting: '等待心跳中', connected: '已连通', failed: '自检失败' }
  return map[onboardingState.value?.state] || '等待中'
})
const onboardingStateTagType = computed(() => {
  const map = { waiting: 'warning', connected: 'success', failed: 'error' }
  return map[onboardingState.value?.state] || 'default'
})
function stopOnboardingPoll() {
  if (onboardingPollTimer) {
    clearTimeout(onboardingPollTimer)
    onboardingPollTimer = null
  }
}
async function openOnboarding() {
  onboardingStep.value = 1
  onboardingState.value = null
  onboardingTimedOut.value = false
  onboardingElapsed = 0
  onboardingShow.value = true
  if (!onboardingTemplate.value.sd_steps.length) {
    try {
      onboardingTemplate.value = await apiGet('/api/devices/onboarding/template')
    } catch (cause) {
      if (cause.status !== 401) message.error(cause.message || '向导说明加载失败')
    }
  }
  onboardingDeviceId.value = devices.value[0]?.device_id || null
  if (onboardingDeviceId.value) await loadOnboardingState()
}
async function loadOnboardingState() {
  if (!onboardingDeviceId.value) return
  onboardingLoading.value = true
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(onboardingDeviceId.value)}/onboarding`)
    onboardingState.value = data.onboarding
    if (data.onboarding.state === 'waiting') {
      scheduleOnboardingPoll()
    } else {
      stopOnboardingPoll()
    }
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '读取设备状态失败')
    stopOnboardingPoll()
  } finally {
    onboardingLoading.value = false
  }
}
function scheduleOnboardingPoll() {
  stopOnboardingPoll()
  onboardingPollTimer = setTimeout(async () => {
    onboardingElapsed += ONBOARDING_POLL_SEC
    if (onboardingElapsed >= ONBOARDING_TIMEOUT_SEC) {
      onboardingTimedOut.value = true
      stopOnboardingPoll()
      return
    }
    await loadOnboardingState()
  }, ONBOARDING_POLL_SEC * 1000)
}
function onboardingNext() {
  if (onboardingStep.value < 4) onboardingStep.value += 1
  if (onboardingStep.value === 4) loadOnboardingState()
}
async function downloadOnboardingConf() {
  if (!onboardingDeviceId.value) return
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(onboardingDeviceId.value)}/onboarding/conf`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载失败（HTTP ${resp.status}）`)
    downloadText(await resp.text(), 'remote.conf.template')
  } catch (cause) {
    message.error(cause.message || '下载配置模板失败')
  }
}
function downloadOnboardingBundle() {
  if (!onboardingDeviceId.value) return
  downloadDeviceFile(onboardingDeviceId.value, 'bundle')
}
function downloadOnboardingRealConfig() {
  if (!onboardingDeviceId.value) return
  downloadConfig({ device_id: onboardingDeviceId.value })
}

const JOB_FILTER_OPTIONS = [
  { label: '全部任务', value: 'all' },
  { label: '进行中', value: 'active' },
  { label: '失败', value: 'failed' },
  { label: '已完成', value: 'done' },
]
const jobFilterOptions = JOB_FILTER_OPTIONS
function setJobFilter(deviceId, value) {
  jobFilter.value = { ...jobFilter.value, [deviceId]: value || 'all' }
}
function hasOpenJobTimeline(deviceId) {
  return jobsOf(deviceId).some((job) => jobTimelineOpen.value[job.id])
}
function toggleDeviceDetail(kind, deviceId) {
  if (kind === 'jobs') jobsExpanded.value = { ...jobsExpanded.value, [deviceId]: !jobsExpanded.value[deviceId] }
  else activityExpanded.value = { ...activityExpanded.value, [deviceId]: !activityExpanded.value[deviceId] }
}
function scrollToDevice(deviceId) {
  document.getElementById(`device-${deviceId}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
async function openOps(focusId = 'ops-panel') {
  opsOpen.value = true
  await nextTick()
  document.getElementById(focusId)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// 管理员全权；ACL 分级身份按设备授权。设备级写入口（传输/安装/危险）按权限显隐，
// 设备新增/删除/Token 重置/ACL 管理/配置下载仍仅管理员。
const isAdmin = computed(() => permissionState.allDevices)
function permsOf(devId) {
  if (permissionState.allDevices) return ['view', 'transfer', 'install', 'danger']
  return permissionState.devices[devId] || []
}
function canPerm(devId, perm) {
  return canDevice(devId, perm)
}

const assets = ref([])
const assetsHint = ref('')

const stats = ref(null)
const statsLoading = ref(false)

// E4 可观测性：指标聚合 / 告警状态 / 失败任务明细 / 事件时间线筛选
const metrics = ref(null)
const metricsLoading = ref(false)
const alerts = ref(null)
const failedTasks = ref({})
const timelineFilter = ref('all')
const timelineRange = ref('all')
const retryingId = ref(null)
const TIMELINE_FILTERS = {
  all: [],
  offline: ['device_offline'],
  online: ['device_online'],
  crash: ['device_crash', 'device_crash_parse_failed'],
}
const timelineOptions = [
  { label: '全部类型', value: 'all' },
  { label: '离线', value: 'offline' },
  { label: '上线', value: 'online' },
  { label: '崩溃', value: 'crash' },
]
const timelineRangeOptions = [
  { label: '全部时间', value: 'all' },
  { label: '近 24 小时', value: '24h' },
  { label: '近 7 天', value: '7d' },
]

const OFFLINE_REASON_LABELS = {
  heartbeat_timeout: '心跳超时',
  unknown: '未知',
}
const TRANSFER_STATE_LABELS = {
  done: '成功',
  failed: '失败',
  canceled: '取消',
  queued: '排队中',
  downloading: '下载中',
  uploading: '上传中',
}
function reasonLabel(key) {
  return OFFLINE_REASON_LABELS[key] || key
}
function stateCount(state) {
  return stats.value?.transfers?.by_state?.[state]?.count || 0
}
const reasonEntries = computed(() =>
  Object.entries(stats.value?.offline_reasons || {}).map(([key, count]) => ({ key, count }))
)

const alertEntries = computed(() => Object.entries(alerts.value?.active || {}))
const timelineItems = computed(() => {
  const items = metrics.value?.timeline?.items || []
  const types = TIMELINE_FILTERS[timelineFilter.value] || []
  const cutoff =
    timelineRange.value === '24h'
      ? Date.now() / 1000 - 86400
      : timelineRange.value === '7d'
        ? Date.now() / 1000 - 7 * 86400
        : 0
  return items.filter((item) => {
    if (types.length && !types.includes(item.event_type)) return false
    if (cutoff && Number(item.created_at) < cutoff) return false
    return true
  })
})
const visibleTimelineItems = computed(() =>
  showAllTimeline.value ? timelineItems.value : timelineItems.value.slice(0, 8)
)
// 后端消息常以事件中文名开头，与前置 tag 重复；仅去掉一次重复前缀，不改写实质内容
function cleanEventMessage(item) {
  const text = String(item?.message || '')
  const prefix = eventLabel(item?.event_type)
  return prefix && text.startsWith(`${prefix} `) ? text.slice(prefix.length + 1) : text
}
const storagePoints = computed(() => metrics.value?.storage?.points || [])
const storageDaily = computed(() => metrics.value?.storage?.daily || [])
const transferSamples = computed(() => metrics.value?.transfers?.samples || [])
// 过滤掉没有任何速率采样的空行，只展示有信息量的快照
const sampledTransfers = computed(() =>
  transferSamples.value.filter((s) => latestRate(s) !== null).slice(0, 5)
)
const failureReasons = computed(() => metrics.value?.tasks?.failure_reasons || [])
const jobFailureReasons = computed(() => metrics.value?.download_jobs?.failure_reasons || [])
const maxReasonCount = computed(() =>
  Math.max(1, ...failureReasons.value.map((r) => r.count), ...jobFailureReasons.value.map((r) => r.count))
)
function alertType(level) {
  if (level === 'critical') return 'error'
  if (level === 'warning') return 'warning'
  return 'info'
}
function failedTasksOf(deviceId) {
  return failedTasks.value[deviceId] || []
}
function failedJobsOf(deviceId) {
  return jobsOf(deviceId).filter((job) => job.state === 'failed')
}
const retryItems = computed(() => {
  const out = []
  for (const dev of devices.value) {
    for (const task of failedTasksOf(dev.device_id)) {
      if (canPerm(dev.device_id, 'install')) {
        out.push({
          key: `task:${task.id}`,
          label: `${dev.display_name} · 任务 #${task.id}（${task.action}）`,
          run: () => retryTask(dev.device_id, task),
        })
      }
    }
    for (const job of failedJobsOf(dev.device_id)) {
      if (canPerm(job.device_id, 'install')) {
        out.push({
          key: `job:${job.id}`,
          label: `${dev.display_name} · Job #${job.id}（${job.file_name || job.title || ''}）`,
          run: () => retryJob(job),
        })
      }
    }
  }
  return out
})
const retryableCount = computed(() => retryItems.value.length)
const hasRetryableItems = computed(() => retryItems.value.length > 0)
const visibleRetryItems = computed(() =>
  showAllRetry.value ? retryItems.value : retryItems.value.slice(0, 6)
)
const storagePath = computed(() => {
  const raw = storagePoints.value
  const pts = raw.length ? raw : storageDaily.value.map((d) => ({ sd_free: d.free_avg }))
  if (pts.length < 2) return ''
  const frees = pts.map((p) => p.sd_free ?? 0)
  const max = Math.max(1, ...frees)
  const stepX = 300 / (pts.length - 1)
  return pts
    .map((p, i) => `${(10 + i * stepX).toFixed(1)},${(86 - ((p.sd_free ?? 0) / max) * 72).toFixed(1)}`)
    .join(' ')
})
const storageLatest = computed(() => {
  if (storagePoints.value.length) return storagePoints.value[storagePoints.value.length - 1]
  const daily = storageDaily.value
  return daily.length ? { sd_free: daily[daily.length - 1].free_avg, sd_total: daily[daily.length - 1].sd_total } : null
})
function latestRate(sample) {
  const points = sample.points || []
  for (let i = points.length - 1; i >= 0; i -= 1) {
    if (points[i].rate_bps !== null && points[i].rate_bps !== undefined) return points[i].rate_bps
  }
  return null
}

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

// E5 ACL：单设备授权管理（仅管理员可见入口）
const aclShow = ref(false)
const aclTarget = ref(null)
const aclEntries = ref([])
const aclActorKey = ref('')
const aclPerms = ref({ view: true, transfer: false, install: false, danger: false })
const aclSaving = ref(false)
const ACL_PERMISSION_LABELS = {
  view: '查看',
  transfer: '文件传输',
  install: '安装下发',
  danger: '危险操作',
}
function aclPermLabel(perm) {
  return ACL_PERMISSION_LABELS[perm] || perm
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
const jobStateLabel = (state) => jobLabels[state] || state
const jobStateType = (state) => jobTypes[state] || 'default'

const EVENT_LABELS = {
  install_done: '安装完成',
  install_failed: '安装失败',
  device_online: '设备上线',
  device_offline: '设备离线',
  transfer_done: '传输完成',
  transfer_failed: '传输失败',
  screenshot_failed: '截图失败',
  auto_action: '自动动作',
  notify_test: '测试通知',
  device_crash: '设备崩溃',
  device_crash_parse_failed: '崩溃解析失败',
  device_alert: '设备告警',
}
const EVENT_TYPES = {
  install_done: 'success',
  install_failed: 'error',
  device_online: 'success',
  device_offline: 'warning',
  transfer_done: 'success',
  transfer_failed: 'warning',
  screenshot_failed: 'warning',
  auto_action: 'info',
  device_crash: 'error',
  device_crash_parse_failed: 'warning',
  device_alert: 'warning',
}
const DELIVERY_LABELS = {
  sent: '已推送',
  failed: '推送失败',
  skipped: '未订阅',
  disabled: '通知关闭',
  unconfigured: '未配置',
  deduped: '重复去重',
  rate_limited: '限流',
  pending: '待投递',
}
const eventLabel = (type) => EVENT_LABELS[type] || type
const eventType = (type) => EVENT_TYPES[type] || 'default'
const deliveryLabel = (state) => DELIVERY_LABELS[state] || state

function toggleActivity(id) {
  const next = new Set(expandedActivity.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedActivity.value = next
}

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
function sdSpace(dev) {
  if (dev.sd_free !== null && dev.sd_free !== undefined) return dev.sd_free
  return dev.storage_free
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

function jobsOf(deviceId) {
  return jobMap.value[deviceId] || []
}

function activeJobsOf(deviceId) {
  return jobsOf(deviceId).filter((job) => !['done', 'failed', 'canceled'].includes(job.state))
}

// P3：终态任务不再画满宽进度条（百分比已在文本里），只给在途任务画，降低折叠面板视觉噪音
function jobInFlight(state) {
  return ['downloading', 'converting', 'dispatching', 'dispatched'].includes(String(state || ''))
}

function filteredJobsOf(deviceId) {
  const jobs = jobsOf(deviceId)
  const filter = jobFilter.value[deviceId] || 'all'
  if (filter === 'active') return jobs.filter((job) => !['done', 'failed', 'canceled'].includes(job.state))
  if (filter === 'failed') return jobs.filter((job) => job.state === 'failed')
  if (filter === 'done') return jobs.filter((job) => job.state === 'done')
  return jobs
}

function visibleJobsOf(deviceId) {
  const jobs = filteredJobsOf(deviceId)
  return showAllJobs.value[deviceId] ? jobs : jobs.slice(0, 5)
}

function activityOf(deviceId) {
  return activityMap.value[deviceId] || []
}

function visibleActivityOf(deviceId) {
  const events = activityOf(deviceId)
  return showAllActivity.value[deviceId] ? events : events.slice(0, 8)
}

async function load({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    const data = await apiGet('/api/devices')
    devices.value = data.items || []
    await Promise.all(
      devices.value.flatMap((dev) => [loadJobs(dev.device_id), loadActivity(dev.device_id), loadTasks(dev.device_id)])
    )
    lastUpdatedAt.value = Date.now()
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设备失败')
  } finally {
    if (!silent) loading.value = false
  }
  loadStats().catch(() => {})
  loadMetrics().catch(() => {})
  loadChannelHealth().catch(() => {})
}

async function loadMetrics() {
  metricsLoading.value = true
  try {
    const [metricData, alertData] = await Promise.all([apiGet('/api/devices/metrics'), apiGet('/api/devices/alerts')])
    metrics.value = metricData
    alerts.value = alertData
  } catch {
    metrics.value = null
    alerts.value = null
  } finally {
    metricsLoading.value = false
  }
}

async function loadTasks(deviceId) {
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId)}/tasks`)
    failedTasks.value = {
      ...failedTasks.value,
      [deviceId]: (data.items || []).filter((task) => task.state === 'failed'),
    }
  } catch {
    failedTasks.value = { ...failedTasks.value, [deviceId]: [] }
  }
}

async function retryTask(deviceId, task) {
  const confirmed = await dialog.warning({
    title: '重试失败任务？',
    content: `将重试任务 #${task.id}（${task.action}）；确定性失败（票据失效/权限/参数等）不会重复下发，删除/卸载/关机类危险动作不可一键重试。`,
    positiveText: '确认重试',
    negativeText: '取消',
  })
  if (!confirmed) return
  retryingId.value = `task:${task.id}`
  try {
    await apiPost(`/api/devices/${encodeURIComponent(deviceId)}/tasks/${task.id}/retry`, { confirmed: true })
    message.success('已重新下发')
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '重试失败')
  } finally {
    retryingId.value = null
  }
}

async function retryJob(job) {
  const confirmed = await dialog.warning({
    title: '重试转换/下载任务？',
    content: `将重试任务 #${job.id}（${job.file_name || job.title || ''}）；仅转换失败项可重试，删除/卸载/关机类危险动作不在此列。`,
    positiveText: '确认重试',
    negativeText: '取消',
  })
  if (!confirmed) return
  retryingId.value = `job:${job.id}`
  try {
    await apiPost(`/api/device-download-jobs/${job.id}/retry`, { confirmed: true })
    message.success('已重新进入转换/下载')
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '重试失败')
  } finally {
    retryingId.value = null
  }
}

async function loadStats() {
  statsLoading.value = true
  try {
    const data = await apiGet('/api/devices/stats')
    stats.value = data.stats || null
  } catch {
    stats.value = null
  } finally {
    statsLoading.value = false
  }
}

// M1 通道健康：设备页只在管理员身份下拉健康面板（只读），取不到/403 一律静默降级为不显示提示
const channelHealth = ref({})

async function loadChannelHealth() {
  if (!isAdmin.value) {
    channelHealth.value = {}
    return
  }
  try {
    const data = await apiGet('/api/health-panel?window_min=30')
    const map = {}
    for (const item of data.channel_health?.devices || []) map[item.device_id] = item
    channelHealth.value = map
  } catch {
    channelHealth.value = {}
  }
}

function channelHint(dev) {
  const item = channelHealth.value?.[dev.device_id]
  if (!item || item.state === 'ok') return null
  return item
}

function channelTagType(state) {
  if (state === 'sleeping') return 'default'
  if (state === 'suspect') return 'warning'
  if (state === 'backlog') return 'error'
  return 'default'
}

function clockOffsetText(value) {
  const num = Number(value)
  if (!Number.isFinite(num)) return '—'
  const sign = num > 0 ? '+' : num < 0 ? '−' : ''
  return `${sign}${Math.abs(num).toFixed(1)}s`
}

function channelLabel(state) {
  if (state === 'sleeping') return '休眠中'
  if (state === 'suspect') return '通道可疑'
  if (state === 'backlog') return '回包积压'
  return '正常'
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

async function loadJobs(deviceId) {
  try {
    const data = await apiGet(`/api/device-download-jobs?device_id=${encodeURIComponent(deviceId)}`)
    jobMap.value = { ...jobMap.value, [deviceId]: data.items || [] }
  } catch {
    jobMap.value = { ...jobMap.value, [deviceId]: [] }
  }
}

// I1 任务阶段时间线（只读）：展开时按需拉取；失败任务重试复用既有 retryJob（INSTALL 门禁 + confirmed）。
const jobTimelines = ref({})
const jobTimelineOpen = ref({})
const jobTimelineLoading = ref({})
const JOB_STAGE_STATUS_LABELS = { ok: '完成', failed: '失败', running: '进行中', skipped: '未执行' }
const JOB_STAGE_TAG_TYPE = { ok: 'success', failed: 'error', running: 'warning', skipped: 'default' }

async function loadJobTimeline(jobId) {
  jobTimelineLoading.value = { ...jobTimelineLoading.value, [jobId]: true }
  try {
    const data = await apiGet(`/api/device-download-jobs/${jobId}/timeline`)
    jobTimelines.value = { ...jobTimelines.value, [jobId]: data }
  } catch {
    // 保留空态，面板内展示加载失败提示；不抛错打断列表
  } finally {
    jobTimelineLoading.value = { ...jobTimelineLoading.value, [jobId]: false }
  }
}

async function toggleJobTimeline(job) {
  const open = !jobTimelineOpen.value[job.id]
  jobTimelineOpen.value = { ...jobTimelineOpen.value, [job.id]: open }
  if (open && !jobTimelines.value[job.id]) {
    await loadJobTimeline(job.id)
  }
}

function stageTagType(status) {
  return JOB_STAGE_TAG_TYPE[status] || 'default'
}
function stageStatusText(stage) {
  return JOB_STAGE_STATUS_LABELS[stage.status] || stage.status
}
function fmtStageTime(ts) {
  return ts ? fmtTime(ts) : '—'
}
function fmtRate(bps) {
  return `${fmtBytes(bps)}/s`
}

async function loadActivity(deviceId) {
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId)}/activity?limit=20`)
    activityMap.value = { ...activityMap.value, [deviceId]: data.items || [] }
  } catch {
    activityMap.value = { ...activityMap.value, [deviceId]: [] }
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

// F1 设备一键诊断包：管理员/写权限可见，只读隐藏；导出脱敏 ZIP，失败态提示。
async function downloadDiagnosticPack(dev) {
  diagPackId.value = dev.device_id
  try {
    const blob = await apiFetchBlob(`/api/devices/${encodeURIComponent(dev.device_id)}/diagnostic-pack`)
    saveBlob(blob, `tsb-diag-${dev.device_id}.zip`)
  } catch (cause) {
    message.error(cause.message || '导出诊断包失败')
  } finally {
    diagPackId.value = null
  }
}

// G1 收口：后台异步刷新设备 sys25.log 脱敏缓存；等待态/计时/结果/失败重试展示在设备卡片。
function setDiagState(deviceId, patch) {
  diagLogState.value = { ...diagLogState.value, [deviceId]: patch }
  if (patch.waiting && !diagElapsedTimer) {
    diagElapsedTimer = setInterval(() => {
      let anyWaiting = false
      const next = { ...diagLogState.value }
      for (const [id, s] of Object.entries(next)) {
        if (s.waiting) {
          next[id] = { ...s, elapsed: s.elapsed + 1 }
          anyWaiting = true
        }
      }
      diagLogState.value = next
      if (!anyWaiting && diagElapsedTimer) {
        clearInterval(diagElapsedTimer)
        diagElapsedTimer = null
      }
    }, 1000)
  }
}

function stopDiagPoll(deviceId) {
  const timer = diagPollTimers[deviceId]
  if (timer) {
    clearTimeout(timer)
    delete diagPollTimers[deviceId]
  }
}

function stopAllDiagPoll() {
  Object.values(diagPollTimers).forEach((timer) => clearTimeout(timer))
  for (const key of Object.keys(diagPollTimers)) delete diagPollTimers[key]
  if (diagElapsedTimer) {
    clearInterval(diagElapsedTimer)
    diagElapsedTimer = null
  }
}

function waitDiagSnapshot(deviceId, base) {
  return new Promise((resolve) => {
    const deadline = Date.now() + 70_000
    const tick = async () => {
      try {
        const snapshot = await apiGet(base)
        if (snapshot.status === 'success' || snapshot.status === 'failed') {
          stopDiagPoll(deviceId)
          resolve(snapshot)
          return
        }
      } catch {
        // 单次读取失败不中止轮询，等下一拍或到 deadline
      }
      if (Date.now() >= deadline) {
        stopDiagPoll(deviceId)
        resolve({ status: 'pending' })
        return
      }
      diagPollTimers[deviceId] = setTimeout(tick, 1500)
    }
    tick()
  })
}

async function refreshDiagnosticLog(dev) {
  const deviceId = dev.device_id
  stopDiagPoll(deviceId)
  diagLogRefreshId.value = deviceId
  setDiagState(deviceId, { status: 'pending', waiting: true, elapsed: 0, result: null, reason: '', message: '' })
  const base = `/api/devices/${encodeURIComponent(deviceId)}/diagnostic-pack/log-refresh`
  try {
    try {
      await apiPost(base, {})
    } catch (cause) {
      // 409 pending = 任务在途，按在途继续轮询；其余错误直接失败收口
      if (cause.status !== 409) throw cause
    }
    const snapshot = await waitDiagSnapshot(deviceId, base)
    const current = diagLogState.value[deviceId] || {}
    if (snapshot.status === 'success') {
      const result = snapshot.result || {}
      const lines = Array.isArray(result.tail_lines) ? result.tail_lines.length : 0
      const summary = {
        lines,
        tail_bytes: result.tail_bytes || 0,
        elapsed_ms: result.elapsed_ms || null,
        truncated: Boolean(result.truncated),
        fetched_at: snapshot.fetched_at || null,
        stale: Boolean(snapshot.stale),
      }
      setDiagState(deviceId, { status: 'success', waiting: false, elapsed: current.elapsed, result: summary, reason: '', message: '' })
      message.success(`日志已刷新：${lines} 行 / ${fmtBytes(result.tail_bytes || 0)}`)
    } else if (snapshot.status === 'failed') {
      const result = snapshot.result || {}
      setDiagState(deviceId, {
        status: 'failed',
        waiting: false,
        elapsed: current.elapsed,
        result: { elapsed_ms: result.elapsed_ms || null },
        reason: result.reason || '未知原因',
        message: result.message || '',
      })
      message.warning(`日志刷新失败：${result.reason || '未知原因'}`)
    } else {
      setDiagState(deviceId, {
        status: 'pending',
        waiting: false,
        elapsed: current.elapsed,
        result: null,
        reason: '',
        message: '日志刷新仍在后台进行，稍后可导出诊断包查看',
      })
      message.warning('日志刷新仍在后台进行，稍后可导出诊断包查看')
    }
  } catch (cause) {
    setDiagState(deviceId, {
      status: 'failed',
      waiting: false,
      elapsed: (diagLogState.value[deviceId] || {}).elapsed || 0,
      result: null,
      reason: '请求失败',
      message: cause.message || '',
    })
    message.error(cause.message || '刷新诊断日志失败')
  } finally {
    diagLogRefreshId.value = null
  }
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
        const result = await apiPost(
          `/api/devices/${encodeURIComponent(dev.device_id)}/token/rotate`,
          { confirmed: true }
        )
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

async function openAcl(dev) {
  aclTarget.value = dev
  aclActorKey.value = ''
  aclPerms.value = { view: true, transfer: false, install: false, danger: false }
  aclShow.value = true
  await loadAcl()
}

async function loadAcl() {
  if (!aclTarget.value) return
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(aclTarget.value.device_id)}/acl`)
    aclEntries.value = data.items || []
  } catch (cause) {
    message.error(cause.message || '加载授权列表失败')
  }
}

async function saveAcl() {
  const key = aclActorKey.value.trim()
  if (!key) {
    message.warning('请填写授权对象邮箱')
    return
  }
  const permissions = Object.keys(aclPerms.value).filter((p) => aclPerms.value[p])
  if (!permissions.includes('view')) permissions.push('view')
  aclSaving.value = true
  try {
    await apiPut(`/api/devices/${encodeURIComponent(aclTarget.value.device_id)}/acl`, {
      actor_kind: 'email',
      actor_key: key,
      permissions,
    })
    message.success('授权已保存')
    aclActorKey.value = ''
    aclPerms.value = { view: true, transfer: false, install: false, danger: false }
    await loadAcl()
  } catch (cause) {
    message.error(cause.message || '保存授权失败')
  } finally {
    aclSaving.value = false
  }
}

async function revokeAcl(entry) {
  dialog.warning({
    title: '撤销授权',
    content: `撤销 ${entry.actor_key} 对「${aclTarget.value.display_name}」的授权？`,
    positiveText: '撤销',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiDelete(`/api/devices/${encodeURIComponent(aclTarget.value.device_id)}/acl/${entry.id}`)
        message.success('授权已撤销')
        await loadAcl()
      } catch (cause) {
        message.error(cause.message || '撤销失败')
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

let pollTimer = null

onMounted(() => {
  load()
  loadAssets()
  pollTimer = setInterval(() => {
    if (!autoRefresh.value || document.visibilityState !== 'visible') return
    load({ silent: true })
  }, 8000)
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
  stopAllDiagPoll()
  stopOnboardingPoll()
})
</script>

<style scoped>
.device-card {
  scroll-margin-top: 16px;
}
.device-status-row {
  gap: 6px 14px;
  padding: 7px 10px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.02);
}
.device-refresh-bar {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin: -6px 0 10px;
}
.device-alert-strip {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 12px;
  margin-bottom: 12px;
  border: 1px solid rgba(240, 179, 90, 0.32);
  border-radius: 10px;
  background: rgba(240, 179, 90, 0.08);
}
.alert-strip-text {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 13px;
  color: #f3d5a4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.alert-strip-actions {
  display: flex;
  gap: 6px;
  margin-left: auto;
}
.device-nav {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.device-nav-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--panel);
  color: var(--text);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.device-nav-chip:hover {
  border-color: #4f8cff;
  background: rgba(79, 140, 255, 0.1);
}
.nav-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #738294;
}
.nav-dot.online {
  background: #55d187;
  box-shadow: 0 0 0 3px rgba(85, 209, 135, 0.15);
}
.nav-dot.pending {
  background: #f0bf6a;
}
.device-actions-grouped {
  gap: 10px;
  align-items: center;
}
.device-action-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.device-action-group + .device-action-group {
  padding-left: 10px;
  border-left: 1px solid var(--border);
}
.device-danger-btn {
  margin-left: auto;
}
.device-subpanel {
  margin-top: 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.015);
  overflow: hidden;
}
.device-subpanel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  cursor: pointer;
}
.device-subpanel-head:hover {
  background: rgba(255, 255, 255, 0.025);
}
.device-subpanel-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.device-subpanel-title .panel-title {
  margin: 0;
}
.device-subpanel-body {
  padding: 0 12px 10px;
  border-top: 1px solid rgba(255, 255, 255, 0.05);
}
.device-subpanel-filter {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 0 4px;
}
.device-log-scroll {
  max-height: 260px;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.18) transparent;
  padding-right: 4px;
}
.device-log-scroll.timeline-open {
  max-height: min(70vh, 720px);
}
.device-log-scroll::-webkit-scrollbar {
  width: 6px;
}
.device-log-scroll::-webkit-scrollbar-thumb {
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.18);
}
.job-row {
  padding: 7px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
}
.job-row:first-child {
  border-top: none;
}
/* P3：任务行两段式排版——标题行走状态/标题/文件，第二行只放进度与时间，窄屏不挤成一行 */
.job-row-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}
.job-row-head > * {
  flex: none;
}
.job-row-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}
.job-row-file {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
  color: var(--muted, #888);
}
.job-row-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 2px;
  font-size: 12px;
}
.job-row-meta > span:last-child {
  margin-left: auto;
}
.job-timeline-actions {
  margin-top: 4px;
}
.job-timeline {
  margin-top: 6px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.job-timeline-stage {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.stage-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-top: 6px;
  flex: none;
  background: var(--muted, #888);
}
.stage-dot.stage-ok {
  background: #36ad6a;
}
.stage-dot.stage-failed {
  background: #d03050;
}
.stage-dot.stage-running {
  background: #f0a020;
}
.stage-dot.stage-skipped {
  background: #666;
}
.stage-body {
  flex: 1;
  min-width: 0;
}
.stage-reason {
  color: #d03050;
}
.job-timeline-totals {
  padding-top: 4px;
  border-top: 1px dashed var(--border);
}
.show-more-btn {
  display: block;
  width: 100%;
  margin-top: 6px;
  padding: 6px 0;
  border: 1px dashed var(--border);
  border-radius: 8px;
  background: transparent;
  color: #8fb8ff;
  font-size: 12px;
  cursor: pointer;
}
.show-more-btn:hover {
  border-color: #4f8cff;
  background: rgba(79, 140, 255, 0.08);
}
.ops-drawer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.ops-drawer-summary {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.ops-drawer-summary .panel-title {
  margin: 0;
}
.obs-controls {
  display: flex;
  gap: 6px;
  align-items: center;
}
.storage-trend {
  height: 96px;
}
@media (max-width: 820px) {
  .device-action-group + .device-action-group {
    padding-left: 0;
    border-left: none;
  }
  .device-danger-btn {
    margin-left: 0;
  }
}
.acl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
}
.acl-row:first-child {
  border-top: none;
}
.acl-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}
.diag-log-status {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--muted);
}
.diag-log-status.pending {
  color: #8fb8ff;
}
.diag-log-status.success {
  color: #9de8bd;
}
.diag-log-status.failed {
  color: #ffb3b3;
}

/* I3 接入新设备向导 */
.onb-steps {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 0 0 16px;
}
.onb-step-chip {
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  color: var(--muted);
  border: 1px solid var(--border);
}
.onb-step-chip.active {
  color: var(--text);
  border-color: #8fb8ff;
  background: rgba(143, 184, 255, 0.12);
}
.onb-step-chip.done {
  color: #9de8bd;
}
.onb-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.onb-pre {
  margin: 8px  0 0;
  padding: 10px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.04);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-x: auto;
}
.onb-file-row {
  flex-wrap: wrap;
  gap: 4px 12px;
  padding: 6px 0;
}
.onb-reason {
  font-size: 13px;
  color: var(--text);
}
.onb-trouble {
  padding: 8px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
}
.onb-trouble:first-of-type {
  border-top: none;
}
</style>
