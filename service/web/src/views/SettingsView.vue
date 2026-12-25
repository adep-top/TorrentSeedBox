<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">设置</h1>
        <p class="page-sub">可热生效设置：全局限速、做种开关、公共 tracker、磁盘阈值、并发上限、目录同步间隔与分享默认项</p>
      </div>
      <div class="toolbar">
        <n-button secondary :loading="loading" @click="load">重新读取</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：以下配置仅可查看，不能修改或保存；如需调整请联系管理员。" />

    <div class="ux-sticky-bar">
      <div class="ux-anchor-row">
        <a v-for="sec in sections" :key="sec.id" class="ux-anchor" :href="`#${sec.id}`" @click.prevent="scrollToSection(sec.id)">
          {{ sec.label }}
        </a>
      </div>
      <div class="ux-save-row">
        <span :class="dirtyCount ? 'ux-dirty' : 'ux-clean'">
          {{ !canWrite ? '只读模式 · 仅可查看' : dirtyCount ? `有 ${dirtyCount} 项未保存更改` : '设置已同步' }}
        </span>
        <n-button v-if="canWrite && dirtyCount" size="small" tertiary @click="discardChanges">放弃修改</n-button>
        <n-button v-if="canWrite" type="primary" size="small" :loading="saving" @click="save">保存设置</n-button>
      </div>
    </div>

    <div v-if="health" id="settings-health" class="panel ux-section health-panel">
      <h2 class="panel-title">平台与设备健康</h2>
      <p class="muted" style="margin-top: 4px">只读聚合：版本 / 迁移 / 在线率 / 任务成功率 / 转换耗时与内存 / 通道延迟 / 存储与日志趋势；无写操作入口。</p>

      <div class="stats-grid">
        <div class="stat-item">
          <span class="stat-label">服务版本</span>
          <span class="stat-value">{{ health.version.version }}</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">镜像 Ref</span>
          <span class="stat-value ux-hash">{{ health.version.build.ref }}</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">Commit</span>
          <span class="stat-value ux-hash">{{ health.version.build.commit }}</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">构建时间</span>
          <span class="stat-value">{{ dash(health.version.build.time) }}</span>
        </div>
      </div>

      <div class="meta-row" style="margin-top: 12px; flex-wrap: wrap; gap: 8px">
        <span>迁移：已应用 {{ health.migrations.applied_count }} 条 / 代码 {{ health.migrations.code_count }} 条</span>
        <span class="reason-chip" :class="migrationChipClass(health.migrations.status)">{{ migrationStatusLabel(health.migrations.status) }}</span>
        <span v-if="health.migrations.latest_applied" class="muted">最新：{{ health.migrations.latest_applied }}</span>
        <span v-if="health.migrations.reason" class="muted">{{ health.migrations.reason }}</span>
      </div>
      <div v-if="health.migrations.missing_in_db.length" class="meta-row muted">
        未应用：{{ health.migrations.missing_in_db.join('、') }}
      </div>
      <div v-if="health.migrations.extra_in_db.length" class="meta-row muted">
        库内多余：{{ health.migrations.extra_in_db.join('、') }}
      </div>

      <div class="stats-grid">
        <div class="stat-item">
          <span class="stat-label">设备在线率</span>
          <span class="stat-value">{{ fmtRatePct(health.devices.online_rate) }}</span>
          <span class="muted">{{ health.devices.online }}/{{ health.devices.total }} 在线 · {{ health.devices.offline }} 离线</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">任务成功率（{{ health.window_hours }}h）</span>
          <span class="stat-value">{{ fmtRatePct(health.tasks.success_rate) }}</span>
          <span class="muted">{{ health.tasks.done }}/{{ health.tasks.success_rate_denominator }} 终态 · 失败 {{ health.tasks.failed }}</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">Job 成功率（{{ health.window_hours }}h）</span>
          <span class="stat-value">{{ fmtRatePct(health.download_jobs.success_rate) }}</span>
          <span class="muted">{{ health.download_jobs.done }}/{{ health.download_jobs.success_rate_denominator }} 终态 · 失败 {{ health.download_jobs.failed }}</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">平均转换耗时</span>
          <span class="stat-value">{{ health.conversion.avg_duration_sec == null ? '—' : fmtDuration(health.conversion.avg_duration_sec) }}</span>
          <span class="muted">
            样本 {{ health.conversion.sample_count }} ·
            峰值内存 {{ health.conversion.peak_memory_rss == null ? '暂无采样' : fmtBytes(health.conversion.peak_memory_rss) }}
          </span>
        </div>
      </div>

      <div class="muted" style="margin-top: 8px">
        设备健康口径：设备离线（device_offline 心跳超时通知）≠ 链路故障——主机休眠时心跳停了会先记为离线并走既有离线通知（冷却期内不重复），
        通道健康再按最近轮询间隔区分「休眠中（正常，唤醒自恢复）」与「可疑（心跳过期且无停摆证据）」；
        通道健康结论只对卡片标题写的窗口成立，告警固定用 30 分钟窗口，窗口放大后看到的历史间隔升高不代表当前故障；
        设备时钟偏差（time_sync）只是 Switch RTC 与服务器的差值，平台已按 device_now 折算，不影响延迟统计。
      </div>

      <div class="meta-row" style="margin-top: 12px; flex-wrap: wrap; gap: 8px">
        <span>转换中位 {{ health.conversion.median_duration_sec == null ? '—' : fmtDuration(health.conversion.median_duration_sec) }}</span>
        <span>最长 {{ health.conversion.max_duration_sec == null ? '—' : fmtDuration(health.conversion.max_duration_sec) }}</span>
        <span>转换中 {{ health.conversion.in_flight }} · 转换失败 {{ health.conversion.convert_failed }}</span>
      </div>

      <template v-if="health.device_latency">
        <div class="meta-row" style="margin-top: 12px; flex-wrap: wrap; gap: 8px">
          <span>设备通道延迟（近 {{ health.device_latency.window_min }} 分钟 · {{ health.device_latency.samples }} 个终态任务）</span>
        </div>
        <div v-if="!health.device_latency.samples" class="muted" style="margin-top: 4px">
          {{ health.device_latency.note }}
        </div>
        <div v-else class="stats-grid" style="margin-top: 8px">
          <div class="stat-item">
            <span class="stat-label">派发→拾取</span>
            <span class="stat-value">{{ latencyP50(health.device_latency.phases.dispatch_to_pickup) }}</span>
            <span class="muted">
              p95 {{ latencyField(health.device_latency.phases.dispatch_to_pickup, 'p95_sec') }} ·
              最长 {{ latencyField(health.device_latency.phases.dispatch_to_pickup, 'max_sec') }} ·
              样本 {{ health.device_latency.phases.dispatch_to_pickup?.sample_count ?? 0 }}
              （真实 {{ health.device_latency.phases.dispatch_to_pickup?.real_anchor_count ?? 0 }} /
              代理 {{ health.device_latency.phases.dispatch_to_pickup?.proxy_anchor_count ?? 0 }}）
            </span>
            <span v-if="latencyHasBothAnchors(health.device_latency.phases.dispatch_to_pickup)" class="muted">
              真实锚点 p50 {{ latencyField(health.device_latency.phases.dispatch_to_pickup, 'real_p50_sec') }} ·
              代理锚点 p50 {{ latencyField(health.device_latency.phases.dispatch_to_pickup, 'proxy_p50_sec') }}
            </span>
          </div>
          <div class="stat-item">
            <span class="stat-label">拾取→回包</span>
            <span class="stat-value">{{ latencyP50(health.device_latency.phases.pickup_to_report) }}</span>
            <span class="muted">
              p95 {{ latencyField(health.device_latency.phases.pickup_to_report, 'p95_sec') }} ·
              最长 {{ latencyField(health.device_latency.phases.pickup_to_report, 'max_sec') }} ·
              样本 {{ health.device_latency.phases.pickup_to_report?.sample_count ?? 0 }}
              （真实 {{ health.device_latency.phases.pickup_to_report?.real_anchor_count ?? 0 }} /
              代理 {{ health.device_latency.phases.pickup_to_report?.proxy_anchor_count ?? 0 }}）
            </span>
            <span v-if="latencyHasBothAnchors(health.device_latency.phases.pickup_to_report)" class="muted">
              真实锚点 p50 {{ latencyField(health.device_latency.phases.pickup_to_report, 'real_p50_sec') }} ·
              代理锚点 p50 {{ latencyField(health.device_latency.phases.pickup_to_report, 'proxy_p50_sec') }}
            </span>
          </div>
          <div class="stat-item">
            <span class="stat-label">任务总耗时</span>
            <span class="stat-value">{{ latencyP50(health.device_latency.phases.total) }}</span>
            <span class="muted">
              p95 {{ latencyField(health.device_latency.phases.total, 'p95_sec') }} ·
              最长 {{ latencyField(health.device_latency.phases.total, 'max_sec') }} ·
              样本 {{ health.device_latency.phases.total?.sample_count ?? 0 }}
            </span>
          </div>
        </div>
        <div
          v-if="health.device_latency.poll_gap && health.device_latency.poll_gap.sample_count"
          class="meta-row"
          style="margin-top: 8px; flex-wrap: wrap; gap: 8px"
        >
          <span>
            轮询间隔 poll_gap p50 {{ latencyField(health.device_latency.poll_gap, 'p50_sec') }} ·
            p95 {{ latencyField(health.device_latency.poll_gap, 'p95_sec') }} ·
            样本 {{ health.device_latency.poll_gap.sample_count }}
          </span>
        </div>
        <div class="meta-row" style="margin-top: 8px; flex-wrap: wrap; gap: 8px">
          <span v-if="!latencyFirmwareGroups.length">当前固件 {{ health.device_latency.current_firmware || '—' }}</span>
          <template v-for="g in latencyFirmwareGroups" :key="g.key">
            <span class="latency-firmware-group" :data-firmware-key="g.key">
              {{ g.label }} · 样本 {{ g.samples }} · 派发→拾取 {{ latencyP50(g.phases.dispatch_to_pickup) }} ·
              拾取→回包 {{ latencyP50(g.phases.pickup_to_report) }} · 总耗时 {{ latencyP50(g.phases.total) }}
            </span>
          </template>
        </div>
        <div class="meta-row" style="margin-top: 8px; flex-wrap: wrap; gap: 8px">
          <span>设备时钟偏差</span>
          <template v-if="health.device_latency.time_sync">
            <n-tag :type="clockTagType(health.device_latency.time_sync.status)" size="small" :bordered="false">
              {{ clockStatusLabel(health.device_latency.time_sync.status) }}
            </n-tag>
            <span>{{ clockOffsetText(health.device_latency.time_sync) }}</span>
            <span class="muted">
              样本 {{ health.device_latency.time_sync.sample_count }} ·
              单样本绝对值最大 {{ health.device_latency.time_sync.abs_max_sec }}s
              <template v-if="health.device_latency.time_sync.last_at">
                · 最近 {{ fmtTime(health.device_latency.time_sync.last_at) }}
              </template>
            </span>
            <span class="muted">{{ clockExplain(health.device_latency.time_sync) }}</span>
          </template>
          <span v-else class="muted">{{ health.device_latency.time_sync_note || '暂无设备时钟偏差样本。' }}</span>
        </div>
        <div v-if="health.device_latency.by_firmware?.unknown?.note" class="muted" style="margin-top: 4px">
          {{ health.device_latency.by_firmware.unknown.note }}
        </div>
        <div v-if="health.device_latency.note" class="muted" style="margin-top: 4px">
          {{ health.device_latency.note }}
        </div>
      </template>

      <template v-if="health.channel_health">
        <div class="meta-row" style="margin-top: 14px; flex-wrap: wrap; gap: 8px">
          <span>通道健康（近 {{ health.channel_health.window_min }} 分钟 · 预算 {{ health.channel_health.thresholds?.gap_budget_sec ?? '—' }}s）</span>
          <span class="muted">
            正常 {{ health.channel_health.summary?.ok ?? 0 }} ·
            休眠 {{ health.channel_health.summary?.sleeping ?? 0 }} ·
            可疑 {{ health.channel_health.summary?.suspect ?? 0 }} ·
            积压 {{ health.channel_health.summary?.backlog ?? 0 }}
          </span>
        </div>
        <div v-if="health.channel_health.window_note" class="muted channel-window-note">
          {{ health.channel_health.window_note }}
        </div>
        <div v-if="health.channel_health.baseline" class="muted channel-window-note">
          {{ health.channel_health.baseline.note }}
        </div>
        <div v-if="!channelDevices.length" class="muted" style="margin-top: 4px">暂无设备通道样本。</div>
        <div v-else class="channel-health-list">
          <div
            v-for="d in channelDevices"
            :key="d.device_id"
            class="channel-health-item"
            :data-device-id="d.device_id"
            :data-state="d.state"
          >
            <div class="channel-health-head">
              <n-tag :type="channelTagType(d.state)" size="small" :bordered="false">{{ channelStateLabel(d.state) }}</n-tag>
              <code>{{ d.device_id }}</code>
              <span class="muted">{{ d.firmware || '—' }} · 心跳 {{ d.last_seen_age_sec == null ? '未知' : `${d.last_seen_age_sec}s 前` }}</span>
            </div>
            <div class="channel-health-body">{{ d.reason }}</div>
            <div class="muted channel-health-meta">
              轮询 p50 {{ d.poll_gap?.p50_sec ?? '—' }}s · 最长 {{ d.poll_gap?.max_sec ?? '—' }}s ·
              样本 {{ d.poll_gap?.sample_count ?? 0 }} · 连续超预算 {{ d.consecutive_anomalies ?? 0 }}
              <template v-if="!d.poll_gap?.sample_count && d.poll_gap?.recent_max_sec != null">
                · 窗口外最近一次 {{ d.poll_gap.recent_max_sec }}s
              </template>
              <template v-if="d.suggestion"> · 建议：{{ d.suggestion }}</template>
            </div>
          </div>
        </div>
        <div v-if="health.channel_health.note" class="muted" style="margin-top: 4px">
          {{ health.channel_health.note }}
        </div>
      </template>

      <template v-if="health.channel_trend">
        <div class="meta-row" style="margin-top: 14px; flex-wrap: wrap; gap: 8px">
          <span>通道健康趋势（近 {{ health.channel_trend.days }} 天 · {{ health.channel_trend.timezone }}）</span>
          <span v-if="trendBuckets.length" class="muted">
            正常 {{ trendStateTotal('ok') }} · 休眠 {{ trendStateTotal('sleeping') }} ·
            可疑 {{ trendStateTotal('suspect') }} · 积压 {{ trendStateTotal('backlog') }}
          </span>
        </div>
        <div v-if="!trendBuckets.length" class="muted channel-trend-empty">{{ health.channel_trend.note }}</div>
        <div v-else class="channel-trend-scroll">
          <div class="channel-trend">
            <div v-for="b in trendBuckets" :key="b.day" class="channel-trend-day" :data-day="b.day">
              <div class="channel-trend-bar" :title="trendBarTitle(b)">
                <div
                  v-for="seg in trendSegments(b)"
                  :key="seg.key"
                  class="trend-seg"
                  :class="`trend-${seg.key}`"
                  :style="{ flexGrow: seg.value }"
                ></div>
              </div>
              <div class="channel-trend-day-label">{{ b.day.slice(5) }}</div>
            </div>
          </div>
          <svg class="channel-trend-spark" viewBox="0 0 100 24" preserveAspectRatio="none" aria-label="时钟偏差趋势">
            <polyline
              v-if="trendSpark.points.length > 1"
              :points="trendSpark.polyline"
              fill="none"
              stroke="var(--accent)"
              stroke-width="1.5"
              vector-effect="non-scaling-stroke"
            />
            <circle
              v-for="(p, idx) in trendSpark.points"
              :key="idx"
              :cx="p[0]"
              :cy="p[1]"
              r="1.6"
              fill="var(--accent)"
            />
          </svg>
        </div>
        <div v-if="health.channel_trend.note" class="muted channel-window-note">{{ health.channel_trend.note }}</div>
      </template>

      <div class="ux-scroll-head" style="margin-top: 12px">
        <span class="muted">设备存储趋势{{ health.storage.daily.length ? `（日聚合，最近 ${health.storage.daily.length} 天）` : "（日聚合尚未生成）" }}</span>
      </div>
      <div v-if="!health.storage.daily.length && health.storage.points.length" class="muted" style="margin-top: 4px">
        原始快照 {{ health.storage.points.length }} 点 ·
        最新 {{ health.storage.latest ? fmtTime(health.storage.latest.captured_at) : '—' }} ·
        剩余 {{ health.storage.latest && health.storage.latest.sd_free != null ? fmtBytes(health.storage.latest.sd_free) : '—' }}
        / 总 {{ health.storage.latest && health.storage.latest.sd_total != null ? fmtBytes(health.storage.latest.sd_total) : '—' }}；
        日聚合在原始快照超过保留期后生成。
      </div>
      <div v-else-if="!health.storage.daily.length" class="empty-inline">暂无存储快照样本。</div>
      <table v-else class="ux-health-table">
        <thead>
          <tr><th>日期</th><th>剩余均值</th><th>剩余下限</th><th>快照点</th></tr>
        </thead>
        <tbody>
          <tr v-for="day in health.storage.daily.slice(-14)" :key="day.day">
            <td>{{ day.day }}</td>
            <td>{{ day.free_avg == null ? '—' : fmtBytes(day.free_avg) }}</td>
            <td>{{ day.free_min == null ? '—' : fmtBytes(day.free_min) }}</td>
            <td>{{ day.point_count }}</td>
          </tr>
        </tbody>
      </table>

      <div class="meta-row" style="margin-top: 12px; flex-wrap: wrap; gap: 8px">
        <span>日志缓存：{{ health.logs.cached_devices }} 台 · 成功 {{ health.logs.available }} · 失败 {{ health.logs.failed }}</span>
        <span v-if="health.logs.total_tail_bytes != null">合计尾部 {{ fmtBytes(health.logs.total_tail_bytes) }} / {{ health.logs.total_tail_lines }} 行</span>
        <span v-if="health.logs.reason" class="muted">{{ health.logs.reason }}</span>
      </div>
    </div>

    <div id="settings-download" class="panel ux-section">
      <h2 class="panel-title">下载 / 做种与存储</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">全局下载限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.downloadKiB" :min="0" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">全局上传限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.uploadKiB" :min="0" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">数据卷最小剩余空间（GB，低于阈值暂停新任务）</span>
          <n-input-number v-model:value="form.minFreeGb" :min="0" :max="1000000" :show-button="false" placeholder="如 50"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">新任务自动做种</span>
          <n-switch v-model:value="form.seedAfter"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">最大活跃下载任务数（0 = 不限，超出自动排队等待）</span>
          <n-input-number v-model:value="form.maxActiveDownloads" :min="0" :max="1000" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">并发档位（当前容器 1 GiB 内存，建议 1–3，不建议拉满）</span>
          <div class="actions-row" style="margin-top: 0">
            <n-button
              v-for="preset in concurrencyPresets"
              :key="preset.value"
              size="small"
              :type="form.maxActiveDownloads === preset.value ? 'primary' : 'default'"
              secondary
              :disabled="!canWrite"
              @click="form.maxActiveDownloads = preset.value"
            >
              {{ preset.label }}
            </n-button>
          </div>
        </div>
        <div class="form-row">
          <span class="form-label">慢元数据降级阈值（小时，0 = 关闭；超时仍未拿到元数据则暂停并让出槽位，需手动恢复）</span>
          <n-input-number v-model:value="form.slowSkipHours" :min="0" :max="720" :show-button="false" placeholder="0 = 关闭"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">最大活跃做种数（0 = 不限，超出自动暂停并排队等待槽位）</span>
          <n-input-number v-model:value="form.maxActiveSeeds" :min="0" :max="10000" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">做种分享率上限（0 = 不限制；达到后自动暂停，需手动恢复或调高）</span>
          <n-input-number v-model:value="form.seedRatioLimit" :min="0" :max="100" :step="0.1" :show-button="false" placeholder="0 = 不限制"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">做种时长上限（小时，0 = 不限制；达到后自动暂停）</span>
          <n-input-number v-model:value="form.seedTimeLimitHours" :min="0" :max="100000" :show-button="false" placeholder="0 = 不限制"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">始终为磁力追加公共 tracker（关闭后仅在磁力无 tr= 或 DHT 关闭时追加）</span>
          <n-switch v-model:value="form.autoPublicTrackers"  :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">公共 tracker 列表（每行一个，http/https/udp/ws/wss，最多 20 个；追加到新任务并热补加到现有任务）</span>
          <n-input
            v-model:value="form.extraTrackersText"
            type="textarea"
            :autosize="{ minRows: 5, maxRows: 12 }"
            placeholder="https://tracker.example.org:443/announce"
           :disabled="!canWrite" />
        </div>
      </div>
    </div>

    <div id="settings-sync" class="panel ux-section">
      <h2 class="panel-title">目录同步与分享默认项</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">目录自动同步间隔（小时）</span>
          <n-input-number v-model:value="form.syncIntervalHours" :min="1" :max="720" :show-button="false" placeholder="如 12"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">分享默认有效期（天，0 = 永久）</span>
          <n-input-number v-model:value="form.shareDefaultExpireDays" :min="0" :max="3650" :show-button="false" placeholder="0 = 永久"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">分享全局下载限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.shareLimitKiB" :min="0" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">分享全局同时下载人数上限（0 = 不限）</span>
          <n-input-number v-model:value="form.shareMaxConcurrent" :min="0" :max="1000" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">目录发布历史保留版本数（1–20）</span>
          <n-input-number v-model:value="form.keepReleases" :min="1" :max="20" :show-button="false" placeholder="如 5"  :disabled="!canWrite" />
        </div>
      </div>
    </div>

    <div id="settings-alerts" class="panel ux-section">
      <h2 class="panel-title">运行告警（飞书机器人）</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用告警评估与通知</span>
          <n-switch v-model:value="form.alertEnabled"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">同类告警冷却/重复提醒间隔（分钟）</span>
          <n-input-number v-model:value="form.alertCooldownMinutes" :min="1" :max="1440" :show-button="false" placeholder="如 15"  :disabled="!canWrite" />
        </div>
      </div>
      <div class="meta-row" style="margin-top: 12px">
        <span>Webhook：{{ alertsStatus.webhook_configured ? '已配置（环境变量 TSB_FEISHU_WEBHOOK 或 config.toml [alert].feishu_webhook）' : '未配置（仅在事件记录中标记 unconfigured，不会外发）' }}</span>
        <span>活跃告警：{{ alertsStatus.active_count ?? 0 }}</span>
        <span v-if="alertsStatus.last_check">最近检查：{{ fmtTime(alertsStatus.last_check) }}</span>
      </div>
      <div v-if="alertsStatus.active && Object.keys(alertsStatus.active).length" class="error-text" style="margin-top: 8px">
        <div v-for="(issue, key) in alertsStatus.active" :key="key">· [{{ issue.level }}] {{ key }}：{{ issue.message }}</div>
      </div>
      <div v-if="alertsStatus.events && alertsStatus.events.length" style="margin-top: 10px">
        <div class="ux-scroll-head">
          <span class="muted">最近告警事件（{{ alertsStatus.events.length }} 条）</span>
          <n-button size="tiny" quaternary @click="alertsEventsOpen = !alertsEventsOpen">
            {{ alertsEventsOpen ? '收起告警事件' : '展开告警事件' }}
          </n-button>
        </div>
        <div v-show="alertsEventsOpen" class="ux-log-scroll meta-row" style="flex-direction: column; align-items: flex-start; gap: 4px">
          <span v-for="ev in alertsStatus.events.slice(0, 20)" :key="ev.created_at + ev.key + ev.kind" class="muted">
            {{ fmtTime(ev.created_at) }} · {{ ev.kind }} · {{ ev.key }} · {{ ev.delivery }} · {{ ev.message }}
          </span>
        </div>
      </div>
      <div class="actions-row" style="margin-top: 12px">
        <n-button v-if="canWrite" size="small" secondary :loading="checkingAlerts" @click="checkAlerts">立即检查并通知</n-button>
      </div>
      <div class="actions-row" style="margin-top: 14px">
        <span class="muted">限速与下载/做种并发上限会立即应用到当前会话/任务槽位（调低时较新任务自动暂停排队，槽位释放或调高后按加入顺序恢复）；做种开关与磁盘阈值对后续新任务生效；监听端口等需在部署配置中修改。</span>
      </div>
    </div>

    <div id="settings-notify" class="panel ux-section">
      <h2 class="panel-title">通知与自动化</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用事件通知推送</span>
          <n-switch v-model:value="form.notifyEnabled" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">安装完成 / 失败通知</span>
          <n-switch v-model:value="form.notifyOnInstall" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">设备上线 / 离线通知</span>
          <n-switch v-model:value="form.notifyOnDeviceState" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">文件传输完成通知</span>
          <n-switch v-model:value="form.notifyOnTransfer" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">截图失败通知</span>
          <n-switch v-model:value="form.notifyOnScreenshotFail" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">每分钟推送上限（条）</span>
          <n-input-number v-model:value="form.notifyRateLimit" :min="1" :max="600" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">重复事件去重窗口（秒）</span>
          <n-input-number v-model:value="form.notifyDedupWindow" :min="10" :max="3600" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">设备离线通知冷却（分钟，30–10080；冷却期内重复离线/离线提醒不再推送）</span>
          <n-input-number v-model:value="form.notifyOfflineCooldown" :min="30" :max="10080" :show-button="false" placeholder="360" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">失败任务自动重试（危险开关，默认关闭）</span>
          <n-switch v-model:value="form.autoRetryFailed" :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <n-alert type="warning" :show-icon="true" style="margin-top: 4px">
            自动重试仅在限定范围内生效：仅设备 / 动作白名单内、瞬时错误（超时、离线、连接中断类）的任务；
            不会回放开启本开关之前已经失败的历史任务；在途并发重试与总重试次数均有上限。
            install 安装、reboot / shutdown 开关机、应用卸载、文件删除 / 移动等动作，以及票据失效、
            内存不足（nomem）、权限 / 参数错误等确定性失败，不会自动重派。
          </n-alert>
        </div>
        <div class="form-row">
          <span class="form-label">最大自动重试次数（0–5）</span>
          <n-input-number v-model:value="form.autoMaxRetries" :min="0" :max="5" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">在途重试并发上限（1–20）</span>
          <n-input-number v-model:value="form.autoRetryMaxConcurrent" :min="1" :max="20" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">重试时间窗（秒，0 = 仅开启策略后新失败的任务）</span>
          <n-input-number v-model:value="form.autoRetryWindowSec" :min="0" :max="86400" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">重试动作白名单（留空 = 默认仅只读 / 截图类安全动作；开关机、卸载、删除、安装不在内）</span>
          <n-select
            v-model:value="form.autoRetryActions"
            multiple
            :disabled="!canWrite"
            :options="retryActionOptions"
            placeholder="默认安全动作"
          />
        </div>
        <div class="form-row full">
          <span class="form-label">重试设备白名单（逗号分隔设备 ID，留空 = 全部设备）</span>
          <n-input
            v-model:value="form.autoRetryDevicesText"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            placeholder="switch-a, switch-b"
            :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">超时任务清理阈值（秒，0 = 关闭）</span>
          <n-input-number v-model:value="form.autoTimeoutCleanupSec" :min="0" :max="86400" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">安装成功后自动动作（危险动作，默认关闭）</span>
          <n-select
            v-model:value="form.autoInstallDoneAction"
            :disabled="!canWrite"
            :options="[
              { label: '不动作', value: 'none' },
              { label: '自动关机 / 休眠', value: 'shutdown' },
            ]"
          />
        </div>
      </div>

      <div class="meta-row" style="margin-top: 12px; align-items: center">
        <n-tooltip>
          <template #trigger>
            <span class="help-dot" title="通知配置说明">?</span>
          </template>
          <span>Webhook 地址与机器人 token 只走环境变量 TSB_FEISHU_WEBHOOK 或 config.toml [alert].feishu_webhook，不入库、界面不回显完整地址、不写入日志。申请方式：飞书群 → 设置 → 群机器人 → 添加自定义机器人，复制 Webhook 填入部署配置。</span>
        </n-tooltip>
        <span>Webhook：{{ notifyConfig.webhook_configured ? '已配置（仅状态回显，不显示完整地址）' : '未配置（事件仅标记 unconfigured，不外发）' }}</span>
        <a href="https://open.feishu.cn/" target="_blank" rel="noopener noreferrer">飞书开放平台</a>
      </div>
      <div class="actions-row" style="margin-top: 12px">
        <n-button v-if="canWrite" size="small" secondary :loading="testingNotify" @click="testNotify">测试发送</n-button>
      </div>
    </div>

    <div id="settings-maintenance" class="panel ux-section">
      <h2 class="panel-title">定时维护与存储巡检</h2>
      <n-alert type="info" :show-icon="true" style="margin-bottom: 12px">
        维护清理仅作用于平台白名单暂存目录中的终态 / 过期临时产物；种子源、用户正式游戏、在途任务与发布产物不在清理范围。默认 dry-run 预演，真实删除须管理员二次确认。
      </n-alert>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用定期清理</span>
          <n-switch v-model:value="form.mCleanupEnabled" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">dry-run 预演模式（只出报告，不删除）</span>
          <n-switch v-model:value="form.mDryRun" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">产物保留天数（超过才进入候选）</span>
          <n-input-number v-model:value="form.mRetentionDays" :min="1" :max="3650" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">清理范围白名单</span>
          <n-select
            v-model:value="form.mCleanupScopes"
            multiple
            :disabled="!canWrite"
            :options="cleanupScopeOptions"
            placeholder="选择可清理范围"
          />
        </div>
        <div class="form-row">
          <span class="form-label">启用存储水位巡检</span>
          <n-switch v-model:value="form.mStorageEnabled" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">SD 剩余阈值（MiB，0 = 关闭）</span>
          <n-input-number v-model:value="form.mStorageFreeMb" :min="0" :max="1000000" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">SD 剩余百分比阈值（%，0 = 关闭）</span>
          <n-input-number v-model:value="form.mStorageFreePct" :min="0" :max="100" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">启用离线巡检</span>
          <n-switch v-model:value="form.mOfflineEnabled" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">离线判定阈值（秒）</span>
          <n-input-number v-model:value="form.mOfflineAfterSec" :min="30" :max="3600" :show-button="false" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">同类巡检告警冷却（分钟）</span>
          <n-input-number v-model:value="form.mAlertCooldownMinutes" :min="1" :max="1440" :show-button="false" :disabled="!canWrite" />
        </div>
      </div>

      <div class="meta-row" style="margin-top: 12px">
        <span v-if="maintenanceStatus.last_cleanup">
          最近清理：{{ fmtTime(maintenanceStatus.last_cleanup.finished_at) }} ·
          {{ maintenanceStatus.last_cleanup.mode === 'dry_run' ? 'dry-run' : 'execute' }} ·
          候选 {{ maintenanceStatus.last_cleanup.summary.eligible }} 项 ·
          删除 {{ maintenanceStatus.last_cleanup.summary.deleted || 0 }} 项 /
          {{ maintenanceStatus.last_cleanup.summary.bytes_freed || 0 }} B
        </span>
        <span v-else>最近清理：暂无记录</span>
        <span v-if="maintenanceStatus.inspection && maintenanceStatus.inspection.last_check">
          最近巡检：{{ fmtTime(maintenanceStatus.inspection.last_check) }} · 活跃 {{ maintenanceStatus.inspection.active_count || 0 }}
        </span>
      </div>
      <div v-if="maintenanceStatus.inspection && maintenanceStatus.inspection.active && Object.keys(maintenanceStatus.inspection.active).length" class="error-text" style="margin-top: 8px">
        <div v-for="(issue, key) in maintenanceStatus.inspection.active" :key="key">· [{{ issue.level }}] {{ issue.message }}</div>
      </div>

      <div v-if="maintenanceReport" style="margin-top: 10px">
        <div class="ux-scroll-head">
          <span class="muted">
            预演报告（{{ maintenanceReport.mode }}）：候选 {{ maintenanceReport.summary.eligible }} 项 /
            {{ maintenanceReport.summary.bytes_eligible }} B，跳过 {{ maintenanceReport.summary.skipped }} 项
          </span>
          <n-button
            v-if="(maintenanceReport.items || []).length"
            size="tiny"
            quaternary
            @click="maintenanceReportOpen = !maintenanceReportOpen"
          >
            {{ maintenanceReportOpen ? '收起维护报告' : '展开维护报告' }}
          </n-button>
        </div>
        <div v-show="maintenanceReportOpen" class="ux-log-scroll meta-row" style="flex-direction: column; align-items: flex-start; gap: 4px">
          <div v-for="item in (maintenanceReport.items || []).slice(0, 40)" :key="item.rel_path" class="muted">
            · {{ item.status === 'eligible' ? '候选' : '跳过' }} · {{ item.rel_path }} · {{ item.size_bytes }} B · {{ item.reason }}
          </div>
        </div>
      </div>

      <div class="actions-row" style="margin-top: 12px">
        <n-button v-if="canWrite" size="small" secondary :loading="previewingCleanup" @click="previewCleanup">dry-run 预览清理</n-button>
        <n-button v-if="canWrite" size="small" :loading="runningCleanup" @click="runCleanup">执行清理</n-button>
        <n-button v-if="canWrite" size="small" secondary :loading="checkingInspection" @click="refreshInspection">立即巡检</n-button>
      </div>
    </div>

    <div id="settings-backup" class="panel ux-section">
      <h2 class="panel-title">数据备份（§S）</h2>
      <n-alert type="info" :show-icon="true" style="margin-bottom: 12px">
        用 SQLite 在线备份 API 逐页复制当前库（WAL 安全、不阻塞写），写完即做完整性校验并记录迁移数；
        默认关闭。恢复为手工运维步骤（停服务 → 取备份 → 校验 → 替换 → 起服务），见 docs/06 备份 runbook；
        本面板不提供在线覆盖 / 恢复入口。
      </n-alert>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用定期备份（默认关闭）</span>
          <n-switch v-model:value="form.bEnabled" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">备份间隔（分钟，5–10080，默认 1440）</span>
          <n-input-number v-model:value="form.bIntervalMinutes" :min="5" :max="10080" :show-button="false" placeholder="1440" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">备份保留天数（1–3650，默认 7）</span>
          <n-input-number v-model:value="form.bKeepDays" :min="1" :max="3650" :show-button="false" placeholder="7" :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">备份目录（留空 = 库所在目录 backups/，可填外部绝对路径）</span>
          <n-input v-model:value="form.bDir" placeholder="留空 = 默认 backups/" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">失败告警冷却（分钟，1–1440，默认 30）</span>
          <n-input-number v-model:value="form.bAlertCooldownMinutes" :min="1" :max="1440" :show-button="false" placeholder="30" :disabled="!canWrite" />
        </div>
      </div>

      <div v-if="health && health.backup" class="meta-row" style="margin-top: 12px; flex-wrap: wrap; gap: 8px; align-items: center">
        <n-tag :type="backupTagType(health.backup.status)" size="small" :bordered="false">
          {{ backupStatusLabel(health.backup.status) }}
        </n-tag>
        <span class="muted">{{ health.backup.note }}</span>
      </div>

      <div class="meta-row" style="margin-top: 12px; flex-wrap: wrap; gap: 4px 12px">
        <span v-if="backupStatus.last_success_at">
          最近备份：{{ fmtTime(backupStatus.last_success_at) }}
        </span>
        <span v-else>最近备份：暂无记录</span>
        <span v-if="backupStatus.last_file">
          文件：{{ backupStatus.last_file }} · {{ fmtBytes(backupStatus.last_size_bytes) }}
        </span>
        <span v-if="backupStatus.last_integrity">
          校验：{{ backupStatus.last_integrity === 'ok' ? '通过' : backupStatus.last_integrity }}
          <template v-if="backupStatus.last_migrations != null">· 迁移 {{ backupStatus.last_migrations }}</template>
        </span>
        <span v-if="backupStatus.next_run_at">下次预计：{{ fmtTime(backupStatus.next_run_at) }}</span>
        <span>已保留：{{ backupStatus.retained_count || 0 }} 份 · {{ fmtBytes(backupStatus.retained_bytes) }}</span>
      </div>
      <div v-if="backupStatus.last_error" class="error-text" style="margin-top: 8px">
        最近失败：{{ backupStatus.last_error }}
      </div>

      <div class="actions-row" style="margin-top: 12px">
        <n-button v-if="canWrite" size="small" secondary :loading="runningBackup" @click="runBackupNow">立即备份</n-button>
      </div>
    </div>

    <div id="settings-media-auto-sync" class="panel ux-section">
      <h2 class="panel-title">定时相册同步（J1）</h2>
      <n-alert type="info" :show-icon="true" style="margin-bottom: 12px">
        按固定间隔自动触发既有相册素材增量同步；复用既有游标去重与死目录跳过，只下载平台归档，
        不写、不删设备原文件。默认关闭；开启后到点才触发，在途同步不会叠加新一轮。
      </n-alert>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用定时相册同步（默认关闭）</span>
          <n-switch v-model:value="form.mAutoSyncEnabled" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">同步间隔（分钟，5–1440，默认 360）</span>
          <n-input-number v-model:value="form.mAutoSyncIntervalMinutes" :min="5" :max="1440" :show-button="false" placeholder="360" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">相册子目录（留空 = 相册根；如 2024/10）</span>
          <n-input v-model:value="form.mAutoSyncSubdir" placeholder="留空 = 相册根" :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">单轮同步文件数上限（0 = 不限，1–50）</span>
          <n-input-number v-model:value="form.mAutoSyncLimit" :min="0" :max="50" :show-button="false" placeholder="0 = 不限" :disabled="!canWrite" />
        </div>
      </div>

      <div class="meta-row" style="margin-top: 12px">
        <span v-if="autoSyncStatus.last_run_at">
          上次触发：{{ fmtTime(autoSyncStatus.last_run_at) }} ·
          {{ autoSyncResultLabel }}
        </span>
        <span v-else>上次触发：暂无记录</span>
        <span v-if="autoSyncStatus.next_due_at">下次预计：{{ fmtTime(autoSyncStatus.next_due_at) }}</span>
        <span v-if="autoSyncStatus.last_reason">原因：{{ autoSyncReasonLabel(autoSyncStatus.last_reason) }}</span>
      </div>
      <div v-if="Object.keys(autoSyncStatus.devices || {}).length" class="meta-row" style="margin-top: 8px; flex-direction: column; align-items: flex-start; gap: 4px">
        <div v-for="(item, deviceId) in autoSyncStatus.devices" :key="deviceId" class="muted">
          · {{ deviceId }}：{{ autoSyncDeviceStatusLabel(item) }}<span v-if="item.reason">（{{ autoSyncReasonLabel(item.reason) }}）</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import {
  apiGet,
  apiPost,
  apiPut,
  fmtBytes,
  fmtDuration,
  fmtPct,
  fmtTime,
  getMaintenanceStatus,
  previewMaintenanceCleanup,
  runMaintenanceCleanup,
  checkMaintenanceInspection,
  getMediaAutoSyncStatus,
  getBackupStatus,
  runBackupNow as apiRunBackup,
} from '../api'
import { message, dialog } from '../ui'
import { canWrite } from '../auth'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'

const loading = ref(false)
const saving = ref(false)
const alertsEventsOpen = ref(false)
const maintenanceReportOpen = ref(false)
const savedFormJson = ref('')
const sections = [
  { id: 'settings-health', label: '健康面板' },
  { id: 'settings-download', label: '下载与存储' },
  { id: 'settings-sync', label: '目录与分享' },
  { id: 'settings-alerts', label: '运行告警' },
  { id: 'settings-notify', label: '通知与自动化' },
  { id: 'settings-maintenance', label: '定时维护' },
  { id: 'settings-backup', label: '数据备份' },
  { id: 'settings-media-auto-sync', label: '定时相册同步' },
]

function dash(value) {
  return value === null || value === undefined ? '—' : value
}

function latencyField(phase, key) {
  if (!phase || phase[key] === null || phase[key] === undefined) return '—'
  return fmtDuration(phase[key])
}

function latencyP50(phase) {
  return latencyField(phase, 'p50_sec')
}

// L1：真实 picked_at 锚点与 updated_at 代理锚点分别计数（v49+ 为真实；旧固件为代理）
function latencyHasBothAnchors(phase) {
  if (!phase) return false
  return (phase.real_anchor_count ?? 0) > 0 && (phase.proxy_anchor_count ?? 0) > 0
}

// K1：设备通道延迟按固件分组（迁移 034 起任务派发时快照固件；旧行 unknown 单列不回填）
const latencyFirmwareGroups = computed(() => {
  const by = health.value?.device_latency?.by_firmware || {}
  return Object.entries(by)
    .map(([key, g]) => ({
      key,
      label:
        key === 'unknown'
          ? '历史未知固件（无快照）'
          : g?.is_current
            ? `${key}（当前固件）`
            : key,
      samples: g?.samples ?? 0,
      phases: g?.phases || {},
    }))
    .sort((a, b) => {
      if (a.key === 'unknown') return 1
      if (b.key === 'unknown') return -1
      const aCur = a.label.includes('当前固件')
      const bCur = b.label.includes('当前固件')
      if (aCur !== bCur) return aCur ? -1 : 1
      return a.key.localeCompare(b.key)
    })
})

function fmtRatePct(value) {
  return value === null || value === undefined ? '—' : fmtPct(value)
}

// M1 通道健康：sleeping/suspect/backlog 分类与一句话解释；异常设备置顶（易耗现场对齐 Devices 页告警条）
const CHANNEL_STATE_ORDER = { suspect: 0, backlog: 1, sleeping: 2, ok: 3 }
const channelDevices = computed(() =>
  [...(health.value?.channel_health?.devices || [])].sort((a, b) => {
    const oa = CHANNEL_STATE_ORDER[a.state] ?? 9
    const ob = CHANNEL_STATE_ORDER[b.state] ?? 9
    if (oa !== ob) return oa - ob
    return String(a.device_id || '').localeCompare(String(b.device_id || ''))
  }),
)

const CHANNEL_STATE_LABELS = {
  ok: '正常',
  sleeping: '休眠中',
  suspect: '可疑',
  backlog: '积压',
}

// Q2 通道健康趋势：每日四色堆叠份额 + 时钟偏差 sparkline（数据来自 channel_trend 接口）
const TREND_STATE_KEYS = ['ok', 'sleeping', 'suspect', 'backlog']
const trendBuckets = computed(() => health.value?.channel_trend?.buckets || [])

function trendSegments(bucket) {
  const shares = bucket.shares || {}
  const segs = TREND_STATE_KEYS.map((key) => ({ key, value: Number(shares[key] ?? 0) }))
  const total = segs.reduce((sum, s) => sum + s.value, 0)
  if (total <= 0) return [{ key: 'none', value: 1 }]
  return segs.filter((s) => s.value > 0)
}

function trendStateTotal(key) {
  return trendBuckets.value.reduce((sum, b) => sum + (b.state_counts?.[key] ?? 0), 0)
}

function trendBarTitle(bucket) {
  const parts = TREND_STATE_KEYS.map((key) => `${channelStateLabel(key)} ${bucket.state_counts?.[key] ?? 0}`)
  const sync = bucket.time_sync?.offset_sec == null ? '无时钟样本' : `偏差 ${bucket.time_sync.offset_sec}s`
  return `${bucket.day} · ${parts.join(' / ')} · ${sync}`
}

const trendSpark = computed(() => {
  const buckets = trendBuckets.value
  const sampled = buckets
    .map((b, i) => ({ b, i, offset: b.time_sync?.offset_sec }))
    .filter((p) => p.offset != null)
  if (!sampled.length) return { points: [], polyline: '' }
  const offsets = sampled.map((p) => p.offset)
  const min = Math.min(...offsets)
  const max = Math.max(...offsets)
  const range = max - min || 1
  const w = 100
  const h = 24
  const pad = 3
  const last = Math.max(1, buckets.length - 1)
  const points = sampled.map(({ b, i, offset }) => {
    const x = (i / last) * w
    const y = pad + (1 - (offset - min) / range) * (h - pad * 2)
    return [Number(x.toFixed(2)), Number(y.toFixed(2)), b.day]
  })
  return { points, polyline: points.map((p) => `${p[0]},${p[1]}`).join(' ') }
})

function channelStateLabel(state) {
  return CHANNEL_STATE_LABELS[state] || state || '未知'
}

// N1 设备时钟偏差（server now − device_now）：带符号秒数 + 等级标签 + 一句人话
const CLOCK_STATUS_LABELS = { ok: '正常', notice: '留意', warn: '偏差过大' }

function clockStatusLabel(status) {
  return CLOCK_STATUS_LABELS[status] || status || '未知'
}

function clockTagType(status) {
  if (status === 'ok') return 'success'
  if (status === 'notice') return 'warning'
  if (status === 'warn') return 'error'
  return 'default'
}

function clockOffsetText(ts) {
  if (!ts || ts.offset_sec === null || ts.offset_sec === undefined) return '—'
  const value = Number(ts.offset_sec)
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  return `${sign}${Math.abs(value).toFixed(1)}s`
}

function clockExplain(ts) {
  if (!ts || ts.offset_sec === null || ts.offset_sec === undefined) return ''
  const value = Number(ts.offset_sec)
  const abs = Math.abs(value).toFixed(1)
  if (Math.abs(value) < 0.05) return '设备时钟与服务器一致，平台按回包时刻折算延迟，不影响统计'
  const side = value > 0 ? `比服务器慢 ${abs}s` : `比服务器快 ${abs}s`
  const tail = ts.status === 'warn' ? '偏差已超告警阈值，建议校时' : '平台已按回包时刻折算延迟，不影响统计'
  return `Switch 时钟${side}，${tail}`
}

function channelTagType(state) {
  if (state === 'ok') return 'success'
  if (state === 'sleeping') return 'default'
  if (state === 'suspect') return 'warning'
  if (state === 'backlog') return 'error'
  return 'default'
}

// T3 备份健康状态（数据来自 /api/health-panel 的 backup 小节；只读，不触发备份）
const BACKUP_STATUS_LABELS = { ok: '备份正常', stale: '备份滞后', failed: '备份失败', disabled: '未开启' }

function backupStatusLabel(status) {
  return BACKUP_STATUS_LABELS[status] || '暂无记录'
}

function backupTagType(status) {
  if (status === 'ok') return 'success'
  if (status === 'stale') return 'warning'
  if (status === 'failed') return 'error'
  if (status === 'disabled') return 'default'
  return 'default'
}

function migrationStatusLabel(status) {
  if (status === 'ok') return '已对齐'
  if (status === 'behind') return '落后'
  if (status === 'ahead') return '超前'
  return status || '未知'
}

function migrationChipClass(status) {
  return status === 'ok' ? 'reason-chip-ok' : 'reason-chip-warn'
}

function scrollToSection(id) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
const checkingAlerts = ref(false)
const testingNotify = ref(false)
const alertsStatus = ref({})
const health = ref(null)
const healthLoading = ref(false)
const notifyConfig = ref({})
const loadedSettings = ref({})
const maintenanceStatus = ref({})
const maintenanceReport = ref(null)
const previewingCleanup = ref(false)
const runningCleanup = ref(false)
const checkingInspection = ref(false)
const backupStatus = ref({})
const runningBackup = ref(false)
const autoSyncStatus = ref({})
const cleanupScopeOptions = [
  { label: '转换产物目录（data/convert 终态过期产物）', value: 'convert_products' },
  { label: '缓存临时残留（cache 残留 .tmp/.part 文件）', value: 'cache_temp' },
]
const retryActionOptions = [
  { label: '电量查询 power_info', value: 'power_info' },
  { label: '应用列表 app_list', value: 'app_list' },
  { label: '目录列表 fs_list', value: 'fs_list' },
  { label: '目录树 fs_tree', value: 'fs_tree' },
  { label: '相册列表 album_list', value: 'album_list' },
  { label: '截图 screenshot', value: 'screenshot' },
  { label: '新建目录 fs_mkdir', value: 'fs_mkdir' },
]
const concurrencyPresets = [
  { label: '省资源 1', value: 1 },
  { label: '均衡 2', value: 2 },
  { label: '推荐 3', value: 3 },
  { label: '激进 5', value: 5 },
  { label: '不限 0', value: 0 },
]
const form = reactive({
  downloadKiB: 0,
  uploadKiB: 0,
  minFreeGb: 50,
  seedAfter: true,
  maxActiveDownloads: 3,
  maxActiveSeeds: 0,
  slowSkipHours: 6,
  seedRatioLimit: 0,
  seedTimeLimitHours: 0,
  keepReleases: 5,
  alertEnabled: true,
  alertCooldownMinutes: 15,
  autoPublicTrackers: true,
  extraTrackersText: '',
  syncIntervalHours: 12,
  shareDefaultExpireDays: 0,
  shareLimitKiB: 0,
  shareMaxConcurrent: 0,
  notifyEnabled: true,
  notifyOnInstall: true,
  notifyOnDeviceState: true,
  notifyOnTransfer: true,
  notifyOnScreenshotFail: true,
  notifyRateLimit: 20,
  notifyDedupWindow: 600,
  notifyOfflineCooldown: 360,
  autoRetryFailed: false,
  autoMaxRetries: 1,
  autoTimeoutCleanupSec: 1800,
  autoInstallDoneAction: 'none',
  autoRetryMaxConcurrent: 2,
  autoRetryWindowSec: 0,
  autoRetryActions: [],
  autoRetryDevicesText: '',
  mCleanupEnabled: false,
  mDryRun: true,
  mRetentionDays: 14,
  mCleanupScopes: ['convert_products'],
  mStorageEnabled: false,
  mStorageFreeMb: 2048,
  mStorageFreePct: 10,
  mOfflineEnabled: false,
  mOfflineAfterSec: 90,
  mAlertCooldownMinutes: 30,
  mAutoSyncEnabled: false,
  mAutoSyncIntervalMinutes: 360,
  mAutoSyncSubdir: '',
  mAutoSyncLimit: 0,
  bEnabled: false,
  bIntervalMinutes: 1440,
  bKeepDays: 7,
  bDir: '',
  bAlertCooldownMinutes: 30,
})

function apply(settings) {
  form.downloadKiB = Math.round((settings['bt.global_download_limit'] || 0) / 1024)
  form.uploadKiB = Math.round((settings['bt.global_upload_limit'] || 0) / 1024)
  form.minFreeGb = Number(settings['bt.min_free_space_gb'] ?? 50)
  form.seedAfter = Boolean(settings['bt.seed_after_download'])
  form.maxActiveDownloads = Number(settings['bt.max_active_downloads'] ?? 3)
  form.maxActiveSeeds = Number(settings['bt.max_active_seeds'] ?? 0)
  form.slowSkipHours = Number(settings['bt.slow_skip_hours'] ?? 6)
  form.seedRatioLimit = Number(settings['bt.seed_ratio_limit'] ?? 0)
  form.seedTimeLimitHours = Number(settings['bt.seed_time_limit_hours'] ?? 0)
  form.keepReleases = Number(settings['publish.keep_releases'] ?? 5)
  form.alertEnabled = settings['alert.enabled'] !== false
  form.alertCooldownMinutes = Number(settings['alert.cooldown_minutes'] ?? 15)
  form.autoPublicTrackers = settings['bt.auto_public_trackers'] !== false
  form.extraTrackersText = Array.isArray(settings['bt.extra_trackers'])
    ? settings['bt.extra_trackers'].join('\n')
    : ''
  form.syncIntervalHours = Number(settings['catalog.sync_interval_hours'] ?? 12)
  form.shareDefaultExpireDays = Number(settings['share.default_expire_days'] ?? 0)
  form.shareLimitKiB = Math.round((settings['share.global_download_limit'] || 0) / 1024)
  form.shareMaxConcurrent = Number(settings['share.max_concurrent_downloads'] ?? 0)
  form.notifyEnabled = settings['notify.enabled'] !== false
  form.notifyOnInstall = settings['notify.on_install'] !== false
  form.notifyOnDeviceState = settings['notify.on_device_state'] !== false
  form.notifyOnTransfer = settings['notify.on_transfer'] !== false
  form.notifyOnScreenshotFail = settings['notify.on_screenshot_fail'] !== false
  form.notifyRateLimit = Number(settings['notify.rate_limit_per_minute'] ?? 20)
  form.notifyDedupWindow = Number(settings['notify.dedup_window_sec'] ?? 600)
  form.notifyOfflineCooldown = Number(settings['notify.device_offline_cooldown_minutes'] ?? 360)
  form.autoRetryFailed = Boolean(settings['automation.retry_failed'])
  form.autoMaxRetries = Number(settings['automation.max_retries'] ?? 1)
  form.autoTimeoutCleanupSec = Number(settings['automation.timeout_cleanup_sec'] ?? 1800)
  form.autoInstallDoneAction = settings['automation.on_install_done_action'] || 'none'
  form.autoRetryMaxConcurrent = Number(settings['automation.retry_max_concurrent'] ?? 2)
  form.autoRetryWindowSec = Number(settings['automation.retry_window_sec'] ?? 0)
  form.autoRetryActions = Array.isArray(settings['automation.retry_actions'])
    ? settings['automation.retry_actions']
    : []
  form.autoRetryDevicesText = Array.isArray(settings['automation.retry_devices'])
    ? settings['automation.retry_devices'].join(', ')
    : ''
  form.mCleanupEnabled = Boolean(settings['maintenance.cleanup_enabled'])
  form.mDryRun = settings['maintenance.dry_run'] !== false
  form.mRetentionDays = Number(settings['maintenance.retention_days'] ?? 14)
  form.mCleanupScopes = Array.isArray(settings['maintenance.cleanup_scopes'])
    ? settings['maintenance.cleanup_scopes']
    : ['convert_products']
  form.mStorageEnabled = Boolean(settings['maintenance.storage_enabled'])
  form.mStorageFreeMb = Number(settings['maintenance.storage_free_mb'] ?? 2048)
  form.mStorageFreePct = Number(settings['maintenance.storage_free_pct'] ?? 10)
  form.mOfflineEnabled = Boolean(settings['maintenance.offline_enabled'])
  form.mOfflineAfterSec = Number(settings['maintenance.offline_after_sec'] ?? 90)
  form.mAlertCooldownMinutes = Number(settings['maintenance.alert_cooldown_minutes'] ?? 30)
  form.mAutoSyncEnabled = Boolean(settings['media.auto_sync_enabled'])
  form.mAutoSyncIntervalMinutes = Number(settings['media.auto_sync_interval_minutes'] ?? 360)
  form.mAutoSyncSubdir = String(settings['media.auto_sync_subdir'] || '')
  form.mAutoSyncLimit = Number(settings['media.auto_sync_limit'] ?? 0)
  form.bEnabled = Boolean(settings['backup.enabled'])
  form.bIntervalMinutes = Number(settings['backup.interval_minutes'] ?? 1440)
  form.bKeepDays = Number(settings['backup.keep_days'] ?? 7)
  form.bDir = String(settings['backup.dir'] || '')
  form.bAlertCooldownMinutes = Number(settings['backup.alert_cooldown_minutes'] ?? 30)
  loadedSettings.value = settings
  savedFormJson.value = JSON.stringify(form)
}

const dirtyCount = computed(() => {
  if (!savedFormJson.value) return 0
  const saved = JSON.parse(savedFormJson.value)
  return Object.keys(form).filter((key) => JSON.stringify(form[key]) !== JSON.stringify(saved[key])).length
})

function discardChanges() {
  if (savedFormJson.value) Object.assign(form, JSON.parse(savedFormJson.value))
}

async function loadAlerts() {
  try {
    alertsStatus.value = await apiGet('/api/system/alerts?limit=20')
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载告警状态失败')
  }
}

async function loadNotify() {
  try {
    notifyConfig.value = (await apiGet('/api/settings/notify')).config || {}
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载通知配置失败')
  }
}

async function loadHealth() {
  healthLoading.value = true
  try {
    health.value = await apiGet('/api/health-panel')
  } catch (cause) {
    // 401/403：匿名或只读身份无权访问健康面板，面板整体隐藏，不弹错误打扰
    if (cause.status !== 401 && cause.status !== 403) {
      message.error(cause.message || '加载健康面板失败')
    }
    health.value = null
  } finally {
    healthLoading.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const data = await apiGet('/api/settings')
    apply(data.settings || {})
    await Promise.all([loadAlerts(), loadNotify(), loadMaintenance(), loadHealth(), loadMediaAutoSync(), loadBackupStatus()])
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设置失败')
  } finally {
    loading.value = false
  }
}

async function loadMaintenance() {
  try {
    maintenanceStatus.value = await getMaintenanceStatus()
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载维护巡检状态失败')
  }
}

async function loadMediaAutoSync() {
  try {
    autoSyncStatus.value = await getMediaAutoSyncStatus()
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载定时相册同步状态失败')
  }
}

async function loadBackupStatus() {
  try {
    backupStatus.value = await getBackupStatus()
  } catch (cause) {
    // 401/403：匿名或只读身份无权访问备份状态，面板留空不打扰
    if (cause.status !== 401 && cause.status !== 403) {
      message.error(cause.message || '加载备份状态失败')
    }
  }
}

const autoSyncResultLabel = computed(() => {
  const map = { ok: '已触发', failed: '存在失败', skipped: '本轮跳过' }
  return map[autoSyncStatus.value.last_result] || (autoSyncStatus.value.last_result || '—')
})

function autoSyncReasonLabel(reason) {
  const map = {
    disabled: '未开启',
    not_due: '未到间隔',
    offline: '设备离线',
    in_progress: '已有同步在途',
  }
  return map[reason] || reason || '—'
}

function autoSyncDeviceStatusLabel(item) {
  const map = { triggered: '已触发', skipped: '跳过', failed: '失败' }
  return map[(item && item.status) || ''] || (item && item.status) || '—'
}

async function save() {
  if (!canWrite.value) return
  const wasRetryOn = Boolean(loadedSettings.value['automation.retry_failed'])
  const wasShutdown = loadedSettings.value['automation.on_install_done_action'] === 'shutdown'
  const retryTurningOn = !wasRetryOn && form.autoRetryFailed
  const shutdownTurningOn = !wasShutdown && form.autoInstallDoneAction === 'shutdown'
  const scopeChanged =
    wasRetryOn &&
    (Number(form.autoRetryMaxConcurrent) !== Number(loadedSettings.value['automation.retry_max_concurrent'] ?? 2) ||
      Number(form.autoRetryWindowSec) !== Number(loadedSettings.value['automation.retry_window_sec'] ?? 0) ||
      (form.autoRetryActions || []).join(',') !== (loadedSettings.value['automation.retry_actions'] || []).join(',') ||
      form.autoRetryDevicesText.trim() !== (loadedSettings.value['automation.retry_devices'] || []).join(', '))
  const wasAutoSyncOn = Boolean(loadedSettings.value['media.auto_sync_enabled'])
  const autoSyncTurningOn = !wasAutoSyncOn && form.mAutoSyncEnabled
  let confirmed = false
  if (retryTurningOn || shutdownTurningOn || scopeChanged || autoSyncTurningOn) {
    const approved = await new Promise((resolve) => {
      dialog.warning({
        title: '确认修改危险自动化开关',
        content: retryTurningOn
          ? '即将开启失败任务自动重试：仅限定设备 / 动作白名单内的瞬时错误任务会被重派，且不回放开启前的历史失败任务。确定开启？'
          : shutdownTurningOn
            ? '即将开启安装完成后自动关机：设备安装成功后会自动下发关机指令。确定开启？'
            : autoSyncTurningOn
              ? '即将开启定时相册自动同步：到点会自动拉取在线设备的相册素材到平台归档，不删设备原文件。确定开启？'
              : '即将调整失败任务自动重试的范围（设备 / 动作 / 时间窗 / 并发）。确定保存？',
        positiveText: '确认保存',
        negativeText: '取消',
        onPositiveClick: () => resolve(true),
        onNegativeClick: () => resolve(false),
        onClose: () => resolve(false),
      })
    })
    if (!approved) return
    confirmed = true
  }
  saving.value = true
  try {
    const payload = {
      confirmed,
      settings: {
        'bt.global_download_limit': Math.max(0, Math.round(Number(form.downloadKiB || 0) * 1024)),
        'bt.global_upload_limit': Math.max(0, Math.round(Number(form.uploadKiB || 0) * 1024)),
        'bt.min_free_space_gb': Math.max(0, Math.round(Number(form.minFreeGb || 0))),
        'bt.seed_after_download': Boolean(form.seedAfter),
        'bt.max_active_downloads': Math.max(0, Math.round(Number(form.maxActiveDownloads || 0))),
        'bt.max_active_seeds': Math.max(0, Math.round(Number(form.maxActiveSeeds || 0))),
        'bt.slow_skip_hours': Math.max(0, Math.round(Number(form.slowSkipHours || 0))),
        'bt.seed_ratio_limit': Math.max(0, Number(form.seedRatioLimit || 0)),
        'bt.seed_time_limit_hours': Math.max(0, Math.round(Number(form.seedTimeLimitHours || 0))),
        'bt.auto_public_trackers': Boolean(form.autoPublicTrackers),
        'bt.extra_trackers': String(form.extraTrackersText || '')
          .split('\n')
          .map((line) => line.trim())
          .filter((line) => line.length > 0),
        'catalog.sync_interval_hours': Math.max(1, Math.round(Number(form.syncIntervalHours || 12))),
        'share.default_expire_days': Math.max(0, Math.round(Number(form.shareDefaultExpireDays || 0))),
        'share.global_download_limit': Math.max(0, Math.round(Number(form.shareLimitKiB || 0) * 1024)),
        'share.max_concurrent_downloads': Math.max(0, Math.round(Number(form.shareMaxConcurrent || 0))),
        'publish.keep_releases': Math.max(1, Math.round(Number(form.keepReleases || 5))),
        'alert.enabled': Boolean(form.alertEnabled),
        'alert.cooldown_minutes': Math.max(1, Math.round(Number(form.alertCooldownMinutes || 15))),
        'notify.enabled': Boolean(form.notifyEnabled),
        'notify.on_install': Boolean(form.notifyOnInstall),
        'notify.on_device_state': Boolean(form.notifyOnDeviceState),
        'notify.on_transfer': Boolean(form.notifyOnTransfer),
        'notify.on_screenshot_fail': Boolean(form.notifyOnScreenshotFail),
        'notify.rate_limit_per_minute': Math.min(600, Math.max(1, Math.round(Number(form.notifyRateLimit || 20)))),
        'notify.dedup_window_sec': Math.min(3600, Math.max(10, Math.round(Number(form.notifyDedupWindow || 600)))),
        'notify.device_offline_cooldown_minutes': Math.min(10080, Math.max(30, Math.round(Number(form.notifyOfflineCooldown || 360)))),
        'automation.retry_failed': Boolean(form.autoRetryFailed),
        'automation.max_retries': Math.min(5, Math.max(0, Math.round(Number(form.autoMaxRetries || 0)))),
        'automation.timeout_cleanup_sec': Math.min(86400, Math.max(0, Math.round(Number(form.autoTimeoutCleanupSec || 0)))),
        'automation.on_install_done_action': form.autoInstallDoneAction,
        'automation.retry_devices': String(form.autoRetryDevicesText || '')
          .split(/[,，\s]+/)
          .map((item) => item.trim())
          .filter(Boolean),
        'automation.retry_actions': form.autoRetryActions || [],
        'automation.retry_window_sec': Math.min(86400, Math.max(0, Math.round(Number(form.autoRetryWindowSec || 0)))),
        'automation.retry_max_concurrent': Math.min(20, Math.max(1, Math.round(Number(form.autoRetryMaxConcurrent || 2)))),
        'maintenance.cleanup_enabled': Boolean(form.mCleanupEnabled),
        'maintenance.dry_run': Boolean(form.mDryRun),
        'maintenance.retention_days': Math.min(3650, Math.max(1, Math.round(Number(form.mRetentionDays || 14)))),
        'maintenance.cleanup_scopes': form.mCleanupScopes || [],
        'maintenance.storage_enabled': Boolean(form.mStorageEnabled),
        'maintenance.storage_free_mb': Math.min(10**6, Math.max(0, Math.round(Number(form.mStorageFreeMb || 0)))),
        'maintenance.storage_free_pct': Math.min(100, Math.max(0, Math.round(Number(form.mStorageFreePct || 0)))),
        'maintenance.offline_enabled': Boolean(form.mOfflineEnabled),
        'maintenance.offline_after_sec': Math.min(3600, Math.max(30, Math.round(Number(form.mOfflineAfterSec || 90)))),
        'maintenance.alert_cooldown_minutes': Math.min(1440, Math.max(1, Math.round(Number(form.mAlertCooldownMinutes || 30)))),
        'media.auto_sync_enabled': Boolean(form.mAutoSyncEnabled),
        'media.auto_sync_interval_minutes': Math.min(1440, Math.max(5, Math.round(Number(form.mAutoSyncIntervalMinutes || 360)))),
        'media.auto_sync_subdir': String(form.mAutoSyncSubdir || '').trim(),
        'media.auto_sync_limit': Math.min(50, Math.max(0, Math.round(Number(form.mAutoSyncLimit || 0)))),
        'backup.enabled': Boolean(form.bEnabled),
        'backup.interval_minutes': Math.min(10080, Math.max(5, Math.round(Number(form.bIntervalMinutes || 1440)))),
        'backup.keep_days': Math.min(3650, Math.max(1, Math.round(Number(form.bKeepDays || 7)))),
        'backup.dir': String(form.bDir || '').trim(),
        'backup.alert_cooldown_minutes': Math.min(1440, Math.max(1, Math.round(Number(form.bAlertCooldownMinutes || 30)))),
      },
    }
    const data = await apiPut('/api/settings', payload)
    apply(data.settings || {})
    await Promise.all([loadAlerts(), loadMaintenance(), loadMediaAutoSync(), loadBackupStatus()])
    message.success('设置已保存并应用')
  } catch (cause) {
    message.error(cause.message || '保存设置失败')
  } finally {
    saving.value = false
  }
}

async function checkAlerts() {
  if (!canWrite.value) return
  checkingAlerts.value = true
  try {
    const data = await apiPost('/api/system/alerts/check', {})
    alertsStatus.value = data.status || {}
    message.success('已完成告警检查')
  } catch (cause) {
    message.error(cause.message || '告警检查失败')
  } finally {
    checkingAlerts.value = false
  }
}

async function testNotify() {
  if (!canWrite.value) return
  testingNotify.value = true
  try {
    const data = await apiPost('/api/settings/notify/test', {})
    if (data.ok) message.success(data.message || '测试通知已发送')
    else message.warning(data.message || '测试通知未发送')
  } catch (cause) {
    message.error(cause.message || '测试通知失败')
  } finally {
    testingNotify.value = false
  }
}

async function previewCleanup() {
  if (!canWrite.value) return
  previewingCleanup.value = true
  try {
    maintenanceReport.value = await previewMaintenanceCleanup()
    message.success('dry-run 预演完成（未删除任何文件）')
  } catch (cause) {
    message.error(cause.message || '清理预演失败')
  } finally {
    previewingCleanup.value = false
  }
}

async function runCleanup() {
  if (!canWrite.value) return
  const approved = await new Promise((resolve) => {
    dialog.warning({
      title: '确认执行临时产物清理',
      content: '仅清理白名单内、已终态且超过保留期的临时产物；种子源、用户正式游戏与在途任务文件不会被删除。确认执行？',
      positiveText: '确认执行',
      negativeText: '取消',
      onPositiveClick: () => resolve(true),
      onNegativeClick: () => resolve(false),
      onClose: () => resolve(false),
    })
  })
  if (!approved) return
  runningCleanup.value = true
  try {
    const data = await runMaintenanceCleanup({ confirmed: true, dry_run: false })
    maintenanceReport.value = data
    await loadMaintenance()
    const summary = (data.last_run && data.last_run.summary) || {}
    message.success(`清理完成：删除 ${summary.deleted || 0} 项 / ${summary.bytes_freed || 0} B`)
  } catch (cause) {
    message.error(cause.message || '清理执行失败')
  } finally {
    runningCleanup.value = false
  }
}

async function refreshInspection() {
  if (!canWrite.value) return
  checkingInspection.value = true
  try {
    await checkMaintenanceInspection()
    await loadMaintenance()
    message.success('巡检完成')
  } catch (cause) {
    message.error(cause.message || '巡检失败')
  } finally {
    checkingInspection.value = false
  }
}

async function runBackupNow() {
  if (!canWrite.value) return
  const approved = await new Promise((resolve) => {
    dialog.warning({
      title: '确认立即备份',
      content: '将用 SQLite 在线备份 API 复制当前库到备份目录并做完整性校验；不覆盖、不恢复现有库。确认执行？',
      positiveText: '确认备份',
      negativeText: '取消',
      onPositiveClick: () => resolve(true),
      onNegativeClick: () => resolve(false),
      onClose: () => resolve(false),
    })
  })
  if (!approved) return
  runningBackup.value = true
  try {
    const data = await apiRunBackup({ confirmed: true })
    await loadBackupStatus()
    if (data.ok) message.success(`备份完成：${data.file} · ${fmtBytes(data.size_bytes)} · 校验通过`)
    else message.error(data.error || '备份失败')
  } catch (cause) {
    message.error(cause.message || '备份失败')
  } finally {
    runningBackup.value = false
  }
}

onMounted(load)
</script>
