<template>
  <section class="rc-panel">
    <div class="rc-panel-head">
      <div>
        <div class="rc-panel-title-row">
          <h2 class="panel-title">远程控制台</h2>
          <span class="rc-live-chip" :class="{ offline: !online }">
            <i></i>{{ online ? '在线 · 实时控制' : '离线 · 指令将排队' }}
          </span>
        </div>
        <p class="rc-panel-sub">每个功能都有独立工作台；指令下发后由 Switch 自动拉取执行并回传结果。</p>
      </div>
    </div>

    <div class="rc-tile-grid">
      <button
        v-for="tile in visibleTiles"
        :key="tile.id"
        type="button"
        class="rc-tile"
        :class="{ offline: !online }"
        :style="{ '--tile-color': tile.color, '--tile-soft': tile.soft }"
        :title="online ? tile.desc : `${tile.desc}（设备离线，指令将排队执行）`"
        @click="openTile(tile.id)"
      >
        <span class="rc-tile-icon">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path :d="tile.icon" />
          </svg>
        </span>
        <span class="rc-tile-text">
          <strong>{{ tile.label }}</strong>
          <small>{{ tileMeta(tile) }}</small>
        </span>
        <svg class="rc-tile-arrow" viewBox="0 0 24 24" aria-hidden="true">
          <path d="m9 6 6 6-6 6" />
        </svg>
      </button>
    </div>
  </section>

  <!-- 设备状态 / 电量 -->
  <n-modal
    v-model:show="statusShow"
    preset="card"
    :bordered="false"
    :title="`设备状态 · ${dev.display_name}`"
    :mask-closable="false"
    style="width: 860px; max-width: 95vw"
  >
    <div class="rc-modal">
      <div class="rc-toolbar">
        <div class="rc-toolbar-info">
          <span class="rc-snapshot">{{ statusFreshText }}</span>
        </div>
        <div class="rc-toolbar-actions">
          <n-button size="small" secondary :loading="statusLoading" @click="loadStatus(true)">刷新状态</n-button>
        </div>
      </div>

      <div v-if="statusError" class="rc-alert warn">{{ statusError }}</div>

      <div class="status-hero">
        <div class="battery-orb" :class="{ charging: statusParsed.charging }" :style="batteryOrbStyle">
          <div class="battery-orb-inner">
            <strong>{{ statusBatteryText }}</strong>
            <span>{{ statusParsed.charging ? '充电中' : '电池电量' }}</span>
          </div>
        </div>
        <div class="status-hero-main">
          <div class="status-hero-title">
            <strong>{{ dev.display_name }}</strong>
            <n-tag :type="online ? 'success' : 'default'" size="small" :bordered="false">
              {{ online ? '已连接' : '离线' }}
            </n-tag>
            <n-tag :type="machineTagType" size="small" :bordered="false">{{ machineText }}</n-tag>
          </div>
          <div class="status-metrics">
            <div class="status-metric">
              <span>固件版本</span>
              <strong>{{ dev.firmware || '—' }}</strong>
            </div>
            <div class="status-metric">
              <span>已运行</span>
              <strong>{{ fmtDuration(dev.uptime_s) }}</strong>
            </div>
            <div class="status-metric">
              <span>最近心跳</span>
              <strong>{{ relTime(dev.last_seen_at) }}</strong>
            </div>
            <div class="status-metric">
              <span>前台内容</span>
              <strong class="ellipsis" :title="foregroundText">{{ foregroundText }}</strong>
            </div>
          </div>
        </div>
      </div>

      <div class="status-grid">
        <div class="rc-card">
          <div class="rc-card-head">
            <span class="rc-card-icon blue">⌁</span>
            <div>
              <strong>网络信息</strong>
              <span>局域网地址</span>
            </div>
          </div>
          <div class="rc-kv">
            <span>IP 地址</span>
            <code>{{ statusParsed.ip || '—' }}</code>
          </div>
          <div class="rc-kv">
            <span>设备状态</span>
            <span>{{ machineText }}</span>
          </div>
        </div>

        <div class="rc-card">
          <div class="rc-card-head">
            <span class="rc-card-icon green">▤</span>
            <div>
              <strong>SD 卡存储</strong>
              <span>{{ storageSummary }}</span>
            </div>
          </div>
          <div class="rc-progress">
            <div class="rc-progress-bar" :style="{ width: `${storagePercent}%` }"></div>
          </div>
          <div class="rc-kv">
            <span>已使用 {{ storagePercent }}%</span>
            <span>剩余 {{ fmtBytes(storageFree) }}</span>
          </div>
          <div class="rc-kv">
            <span>总容量</span>
            <span>{{ storageTotal ? fmtBytes(storageTotal) : '—' }}</span>
          </div>
        </div>

        <div class="rc-card">
          <div class="rc-card-head">
            <span class="rc-card-icon amber">◉</span>
            <div>
              <strong>温度</strong>
              <span>实时传感器读数</span>
            </div>
          </div>
          <div class="temp-row">
            <div>
              <strong>{{ formatTemp(statusParsed.pcb) }}</strong>
              <span>核心 / PCB</span>
            </div>
            <div>
              <strong>{{ formatTemp(statusParsed.soc) }}</strong>
              <span>外壳 / SOC</span>
            </div>
          </div>
        </div>

        <div class="rc-card">
          <div class="rc-card-head">
            <span class="rc-card-icon violet">⌘</span>
            <div>
              <strong>电源详情</strong>
              <span>供电与充电状态</span>
            </div>
          </div>
          <div class="rc-kv">
            <span>充电状态</span>
            <span>{{ chargerText }}</span>
          </div>
          <div class="rc-kv">
            <span>原始电量</span>
            <span>{{ statusParsed.raw >= 0 ? `${statusParsed.raw.toFixed(2)}%` : '—' }}</span>
          </div>
        </div>
      </div>

      <details v-if="statusSnap && statusSnap.msg" class="rc-details">
        <summary>查看设备原始回传</summary>
        <pre>{{ statusSnap.msg }}</pre>
      </details>
    </div>
  </n-modal>

  <!-- 应用管理 -->
  <n-modal
    v-model:show="appsShow"
    preset="card"
    :bordered="false"
    :title="`应用管理 · ${dev.display_name}`"
    :mask-closable="false"
    style="width: 900px; max-width: 95vw"
  >
    <div class="rc-modal">
      <div class="rc-toolbar">
        <div class="rc-toolbar-info">
          <span class="rc-snapshot">
            {{ appSnap ? `共 ${appsParsed.items.length} 个条目 · 更新于 ${relTime(appSnap.updated_at)}` : '尚未读取应用列表' }}
          </span>
        </div>
        <div class="rc-toolbar-actions">
          <n-button
            v-if="canDanger"
            size="small"
            type="warning"
            secondary
            :loading="appExitBusy"
            :disabled="!online"
            @click="confirmExitApp"
          >
            退出当前游戏
          </n-button>
          <n-button size="small" secondary :loading="exportingApps === 'json'" @click="exportApps('json')">导出 JSON</n-button>
          <n-button size="small" secondary :loading="exportingApps === 'csv'" @click="exportApps('csv')">导出 CSV</n-button>
          <n-button size="small" secondary :loading="appsLoading" @click="loadApps(true)">刷新列表</n-button>
        </div>
      </div>

      <div v-if="appsError" class="rc-alert warn">{{ appsError }}</div>

      <div v-if="appsMeta.data_limits && appsMeta.data_limits.length" class="rc-alert warn">
        <div v-for="(limit, idx) in appsMeta.data_limits" :key="idx">· {{ limit }}</div>
      </div>

      <div v-if="appsActionResult" class="rc-alert" :class="appsActionResult.type">
        <strong>{{ appsActionResult.title }}</strong>
        <pre v-if="appsActionResult.msg" class="apps-action-msg">{{ appsActionResult.msg }}</pre>
      </div>

      <div class="apps-summary">
        <div class="apps-stat">
          <span>已安装条目</span>
          <strong>{{ appsParsed.items.length }}</strong>
        </div>
        <div class="apps-stat">
          <span>SD 卡</span>
          <strong>{{ appsParsed.sdCount }}</strong>
        </div>
        <div class="apps-stat">
          <span>机身存储</span>
          <strong>{{ appsParsed.nandCount }}</strong>
        </div>
        <div class="apps-stat">
          <span>本体应用</span>
          <strong>{{ appsParsed.appCount }}</strong>
        </div>
      </div>

      <div class="apps-controls">
        <div class="rc-seg">
          <button
            v-for="tab in appTabs"
            :key="tab.value"
            type="button"
            class="rc-seg-btn"
            :class="{ active: appFilter === tab.value }"
            @click="appFilter = tab.value"
          >
            {{ tab.label }}
          </button>
        </div>
        <div class="rc-seg">
          <button
            v-for="tab in appTypeTabs"
            :key="tab.value"
            type="button"
            class="rc-seg-btn"
            :class="{ active: appTypeFilter === tab.value }"
            @click="appTypeFilter = tab.value"
          >
            {{ tab.label }}
          </button>
        </div>
        <n-select
          v-model:value="appSort"
          size="small"
          :options="appSortOptions"
          style="max-width: 130px"
        />
        <n-input
          v-model:value="appQuery"
          size="small"
          clearable
          placeholder="搜索 TitleID / 名称 / 版本…"
          style="max-width: 240px"
        />
      </div>

      <div v-if="filteredApps.length === 0" class="rc-empty">
        <div class="rc-empty-icon">◌</div>
        <strong>{{ appsSnap ? '没有匹配的应用条目' : '还没有应用列表数据' }}</strong>
        <span>{{ online ? '点击「刷新列表」从 Switch 读取。' : '设备离线，连接后可读取。' }}</span>
      </div>

      <div v-else class="app-list">
        <div v-for="app in filteredApps" :key="app.title_id" class="app-row">
          <div class="app-cover" :class="app.storage">
            <img
              v-if="coverSrc(app)"
              :src="coverSrc(app)"
              :alt="app.name || app.title_id"
              loading="lazy"
              decoding="async"
              referrerpolicy="no-referrer"
              @error="onCoverError(app)"
            />
            <span v-else class="app-cover-fallback">{{ appTypeShort(app.type) }}</span>
          </div>
          <div class="app-main">
            <div class="app-title-line">
              <strong class="ellipsis">{{ app.name || formatTitleId(app.title_id) }}</strong>
              <span class="app-version">v{{ app.version }}</span>
              <span v-if="app.patch_status === 'has_patch'" class="app-pill" title="快照内存在配对补丁">含补丁</span>
              <span v-else-if="app.patch_status === 'missing_patch'" class="app-pill muted" title="快照内未发现配对补丁">未发现补丁</span>
            </div>
            <div class="app-sub">
              <span class="app-pill" :class="app.storage">{{ app.storage === 'sd' ? 'SD 卡' : '机身存储' }}</span>
              <span>{{ app.type_label }}</span>
              <span class="app-pill muted">{{ app.source_label || '未知来源' }}</span>
              <span v-if="!app.matched" class="app-pill muted">未收录</span>
              <span class="app-size">{{ app.size_bytes != null ? fmtBytes(app.size_bytes) : '大小未知' }}</span>
            </div>
            <div class="app-tid mono">{{ formatTitleId(app.title_id) }}</div>
            <div v-if="app.update_reason" class="app-hint">{{ app.update_reason }}</div>
          </div>
          <div class="app-actions">
            <n-button size="tiny" quaternary @click="copyText(app.title_id)">复制 ID</n-button>
            <n-button
              v-if="canDanger"
              size="tiny"
              type="error"
              secondary
              :loading="uninstalling === app.title_id"
              @click="confirmUninstall(app)"
            >
              卸载
            </n-button>
          </div>
        </div>
      </div>

      <div v-if="appsParsed.truncated" class="rc-alert warn">
        回传内容较长，列表可能被平台截断；可多次刷新查看。
      </div>

      <details v-if="appSnap && appSnap.msg" class="rc-details">
        <summary>查看设备原始回传</summary>
        <pre>{{ appSnap.msg }}</pre>
      </details>
    </div>
  </n-modal>

  <!-- 相册 / SD 卡文件浏览器 -->
  <n-modal
    v-model:show="fileShow"
    preset="card"
    :bordered="false"
    :title="`${fileMode === 'album' ? '相册管理' : 'SD 卡文件'} · ${dev.display_name}`"
    :mask-closable="false"
    style="width: 960px; max-width: 96vw"
  >
    <div class="rc-modal">
      <div class="rc-toolbar rc-toolbar-stack">
        <div class="fm-path-row">
          <n-button size="small" secondary :disabled="filePath === '/'" @click="goParent">上一级</n-button>
          <div class="fm-crumbs">
            <template v-for="(crumb, index) in breadcrumbs" :key="crumb.path">
              <span v-if="index > 0" class="fm-crumb-sep">/</span>
              <button type="button" class="fm-crumb" :class="{ current: index === breadcrumbs.length - 1 }" @click="loadFileList(crumb.path)">
                {{ crumb.name }}
              </button>
            </template>
          </div>
          <n-button size="small" secondary :loading="fileLoading" @click="loadFileList(filePath)">刷新</n-button>
          <n-button v-if="canTransfer" size="small" type="primary" secondary :loading="transferBusy" @click="pickUpload">上传到 SD</n-button>
          <n-button
            v-if="fileMode === 'album' && checkedNames.size"
            size="small"
            secondary
            :loading="transferBusy"
            @click="downloadChecked"
          >
            下载所选（{{ checkedNames.size }}）
          </n-button>
          <n-button v-if="canTransfer" size="small" type="primary" secondary @click="startMkdir">新建文件夹</n-button>
          <input ref="fileInput" type="file" class="fm-file-input" @change="onPickFile" />
        </div>
        <div class="fm-filter-row">
          <div class="rc-seg">
            <button
              v-for="tab in fileTabs"
              :key="tab.value"
              type="button"
              class="rc-seg-btn"
              :class="{ active: fileKind === tab.value }"
              @click="fileKind = tab.value"
            >
              {{ tab.label }}
            </button>
          </div>
          <n-input
            v-model:value="fileQuery"
            size="small"
            clearable
            :placeholder="fileMode === 'album' ? '搜索相册文件…' : '搜索当前目录…'"
            style="max-width: 240px"
          />
        </div>
      </div>

      <div v-if="fileNotice" class="rc-alert" :class="fileNotice.type">{{ fileNotice.text }}</div>
      <div v-if="fileError" class="rc-alert warn">{{ fileError }}</div>

      <section v-if="transfers.length" class="transfer-panel">
        <div class="transfer-head">
          <div class="transfer-head-title">
            <strong>文件任务</strong>
            <span v-if="activeTransferCount" class="transfer-chip active">进行中 {{ activeTransferCount }}</span>
            <span v-if="finishedTransferCount" class="transfer-chip">已结束 {{ finishedTransferCount }}</span>
          </div>
          <button
            v-if="canDanger"
            type="button"
            class="transfer-clear-btn"
            :disabled="!finishedTransferCount || transferClearing"
            :title="finishedTransferCount ? '清空已完成 / 失败 / 已取消的任务' : '暂无已结束任务'"
            @click="confirmClearFinished"
          >
            {{ transferClearing ? '清空中…' : '清空已结束' }}
          </button>
        </div>
        <div class="transfer-scroll">
          <div
            v-for="t in sortedTransfers"
            :key="t.id"
            class="transfer-item"
            :class="t.state"
          >
            <div class="transfer-main">
              <strong :title="t.device_path">{{ t.file_name || t.device_path }}</strong>
              <span class="transfer-state" :class="t.state">{{ transferStateLabel(t.state) }}</span>
              <span class="transfer-dir">{{ t.direction === 'upload' ? '设备 → 平台' : '平台 → 设备' }}</span>
            </div>
            <div class="transfer-progress">
              <div class="transfer-bar" :style="{ width: transferPct(t) }"></div>
            </div>
            <div class="transfer-actions">
              <span class="transfer-size">{{ fmtBytes(t.progress) }} / {{ fmtBytes(t.size) }}</span>
              <button
                v-if="canTransfer && isTransferActive(t)"
                type="button"
                class="danger"
                title="取消传输"
                @click="cancelTransfer(t)"
              >
                取消
              </button>
            </div>
            <div v-if="t.state === 'failed' && t.error" class="transfer-error">{{ t.error }}</div>
          </div>
        </div>
      </section>

      <div v-if="fileAction" class="fm-action-bar">
        <div class="fm-action-label">
          {{ fileAction === 'mkdir' ? '新建文件夹' : `重命名「${fileActionTarget?.name || ''}」` }}
          <span class="muted">{{ fileAction === 'mkdir' ? `${filePath.replace(/\/+$/, '')}/` : joinPath(filePath, fileActionTarget?.name || '') }}</span>
        </div>
        <n-input
          v-model:value="fileActionValue"
          size="small"
          :placeholder="fileAction === 'mkdir' ? '输入文件夹名称' : '输入新名称'"
          style="flex: 1; min-width: 180px"
          @keyup.enter="submitFileAction"
        />
        <n-button size="small" type="primary" :loading="fileActionBusy" @click="submitFileAction">确认</n-button>
        <n-button size="small" secondary @click="cancelFileAction">取消</n-button>
      </div>

      <div v-if="fileLoading && !fileEntries.length" class="rc-empty">
        <div class="rc-skeleton-line"></div>
        <div class="rc-skeleton-line short"></div>
        <span>正在从 Switch 读取目录…</span>
      </div>

      <div v-else-if="filteredEntries.length === 0" class="rc-empty">
        <div class="rc-empty-icon">{{ fileMode === 'album' ? '▧' : '▢' }}</div>
        <strong>{{ fileParsed.error ? '目录无法访问' : '当前目录没有内容' }}</strong>
        <span>{{ fileParsed.error || (online ? '可返回上一级或刷新重试。' : '设备当前离线，稍后重试。') }}</span>
      </div>

      <!-- 相册网格 -->
      <div v-else-if="fileMode === 'album'" class="album-grid">
        <article
          v-for="entry in filteredEntries"
          :key="entry.name"
          class="album-card"
          :class="{ selected: checkedNames.has(entry.name) }"
          @click="entry.kind === 'dir' ? enterEntry(entry) : openPreview(entry)"
        >
          <label v-if="entry.kind !== 'dir'" class="album-check" @click.stop>
            <input type="checkbox" :checked="checkedNames.has(entry.name)" @change="toggleCheck(entry)" />
          </label>
          <div class="album-thumb" :class="entry.kind === 'dir' ? 'folder' : entry.kind">
            <span v-if="entry.kind === 'dir'">📁</span>
            <span v-else>{{ entry.ext || 'FILE' }}</span>
            <small v-if="entry.kind !== 'dir'">{{ fmtBytes(entry.size) }}</small>
          </div>
          <div class="album-card-body">
            <strong :title="entry.name">{{ entry.name }}</strong>
            <div class="album-card-meta">
              <span v-if="entry.kind === 'dir'">文件夹</span>
              <span v-else>{{ entry.kind === 'image' ? '图片' : entry.kind === 'video' ? '视频' : '文件' }} · {{ fmtBytes(entry.size) }}</span>
            </div>
          </div>
          <div class="album-card-actions" @click.stop>
            <button v-if="entry.kind !== 'dir'" type="button" title="下载到本机" @click="downloadEntry(entry)">⤓</button>
            <button v-if="canDanger" type="button" title="重命名" @click="startRename(entry)">✎</button>
            <button v-if="canDanger && entry.kind !== 'dir'" type="button" class="danger" title="删除" @click="confirmDelete(entry)">✕</button>
          </div>
        </article>
      </div>

      <!-- 文件列表 -->
      <div v-else class="fm-list">
        <div class="fm-list-head">
          <span>名称</span>
          <span>类型</span>
          <span>大小</span>
          <span>操作</span>
        </div>
        <div
          v-for="entry in filteredEntries"
          :key="entry.name"
          class="fm-row"
          :class="{ selected: selectedEntry?.name === entry.name }"
          @click="selectEntry(entry)"
        >
          <div class="fm-name">
            <span class="fm-entry-icon" :class="entry.kind === 'dir' ? 'folder' : entry.kind">
              {{ entry.kind === 'dir' ? '▸' : entry.ext ? entry.ext.slice(0, 2) : '·' }}
            </span>
            <span :title="entry.name">{{ entry.name }}</span>
          </div>
          <span class="fm-type">{{ entry.kind === 'dir' ? '文件夹' : entry.kind === 'image' ? '图片' : entry.kind === 'video' ? '视频' : '文件' }}</span>
          <span class="fm-size">{{ entry.kind === 'dir' ? '—' : fmtBytes(entry.size) }}</span>
          <div class="fm-row-actions" @click.stop>
            <n-button v-if="entry.kind === 'dir'" size="tiny" tertiary @click="enterEntry(entry)">打开</n-button>
            <template v-else>
              <n-button size="tiny" tertiary @click="downloadEntry(entry)">下载</n-button>
              <n-button v-if="canDanger" size="tiny" tertiary @click="startRename(entry)">重命名</n-button>
              <n-button v-if="canDanger" size="tiny" tertiary type="error" @click="confirmDelete(entry)">删除</n-button>
            </template>
          </div>
        </div>
      </div>

      <div v-if="selectedEntry" class="fm-selection">
        <div>
          <span class="muted">已选择</span>
          <strong>{{ selectedEntry.name }}</strong>
          <code>{{ joinPath(filePath, selectedEntry.name) }}</code>
        </div>
        <div class="fm-selection-actions">
          <n-button size="tiny" secondary @click="copyText(joinPath(filePath, selectedEntry.name))">复制路径</n-button>
          <n-button v-if="selectedEntry.kind === 'dir'" size="tiny" secondary @click="enterEntry(selectedEntry)">打开目录</n-button>
        </div>
      </div>

      <div class="fm-foot">
        <span>{{ fileSnap ? `共 ${fileEntries.length} 项 · 更新于 ${relTime(fileSnap.updated_at)}` : '暂无目录快照' }}</span>
        <span v-if="fileParsed.truncated" class="warn-text">列表可能被截断，请进入子目录查看</span>
      </div>

      <details v-if="fileSnap && fileSnap.msg" class="rc-details">
        <summary>查看设备原始回传</summary>
        <pre>{{ fileSnap.msg }}</pre>
      </details>
    </div>
  </n-modal>

  <!-- 相册大图预览 -->
  <n-modal
    v-model:show="previewShow"
    preset="card"
    :bordered="false"
    :title="`预览 · ${previewEntry?.name || ''}`"
    :mask-closable="false"
    style="width: 880px; max-width: 95vw"
  >
    <div class="preview-body">
      <div v-if="previewLoading" class="rc-empty">正在从 Switch 拉取文件…</div>
      <video
        v-else-if="previewUrl && previewEntry?.kind === 'video'"
        :src="previewUrl"
        controls
        class="preview-img"
      />
      <img v-else-if="previewUrl" :src="previewUrl" :alt="previewEntry?.name" class="preview-img" />
      <div v-else class="rc-empty">文件暂不可预览</div>
      <div class="preview-actions">
        <n-button size="small" secondary @click="previewShow = false">关闭</n-button>
        <n-button size="small" type="primary" :disabled="!previewUrl" @click="downloadEntry(previewEntry)">下载原图</n-button>
      </div>
    </div>
  </n-modal>

  <!-- 安装 NSP -->
  <n-modal
    v-model:show="installShow"
    preset="card"
    :bordered="false"
    :title="`安装 NSP · ${dev.display_name}`"
    :mask-closable="!installBusy"
    style="width: 680px; max-width: 95vw"
  >
    <div class="rc-modal">
      <div class="install-intro">
        <span class="install-icon">⇩</span>
        <div>
          <strong>从 NSP 直链下载并安装到 Switch</strong>
          <p>适用于平台已发布链接、远程文件或自建直链；sysmodule 会负责下载与安装。</p>
        </div>
      </div>

      <div class="rc-form">
        <label>
          <span>NSP 直链 <em>*</em></span>
          <n-input
            v-model:value="installForm.url"
            placeholder="https://box.adep.top/s/{token}/{path}.nsp"
            :disabled="installBusy"
          />
        </label>
        <div class="rc-form-row">
          <label>
            <span>TitleID（可选）</span>
            <n-input
              v-model:value="installForm.title_id"
              placeholder="16 位十六进制，如 010081a00ee62000"
              :disabled="installBusy"
            />
          </label>
          <label>
            <span>显示名称（可选）</span>
            <n-input v-model:value="installForm.title" placeholder="游戏名，便于辨识" :disabled="installBusy" />
          </label>
        </div>
      </div>

      <div v-if="installError" class="rc-alert warn">{{ installError }}</div>

      <div v-if="installTask" class="install-status" :class="installTask.state">
        <div class="install-status-head">
          <span class="install-spinner" v-if="installBusy"></span>
          <strong>{{ installStateLabel(installTask.state) }}</strong>
          <span class="muted">任务 #{{ installTask.id }} · {{ relTime(installTask.updated_at) }}</span>
        </div>
        <div v-if="installBusy" class="install-progress"><i></i></div>
        <pre v-if="installTask.result_msg" class="install-log">{{ installTask.result_msg }}</pre>
      </div>

      <div v-if="!installBusy && installTask?.state === 'done'" class="rc-alert ok">安装完成，可在「应用管理」中确认已安装条目。</div>

      <div class="rc-modal-foot">
        <n-button
          type="primary"
          :loading="installBusy"
          :disabled="!online || !canInstall"
          @click="submitInstall"
        >
          {{ installBusy ? '正在安装…' : '开始下载并安装' }}
        </n-button>
        <n-button secondary :disabled="installBusy" @click="installShow = false">关闭</n-button>
        <span v-if="!online" class="muted">设备当前离线，无法执行安装。</span>
      </div>
    </div>
  </n-modal>

  <!-- 合集安装 -->
  <n-modal
    v-model:show="bundlesShow"
    preset="card"
    :bordered="false"
    :title="`合集安装 · ${dev.display_name}`"
    :mask-closable="!bundleBusy"
    style="width: 880px; max-width: 95vw"
  >
    <div class="rc-modal">
      <template v-if="canInstall">
        <div class="install-intro">
          <span class="install-icon">⇩</span>
          <div>
            <strong>本体 + 补丁 + DLC 一键编排</strong>
            <p>解析合集内 NSP/NSZ 的 ContentMeta，按本体 → 最高版本补丁 → DLC 顺序逐项安装；单项失败隔离，不影响其他项。</p>
          </div>
        </div>

        <div class="rc-form">
          <label>
            <span>磁力链（magnet:?）<em>*</em></span>
            <n-input
              v-model:value="bundleForm.magnet"
              placeholder="magnet:?xt=urn:btih:…"
              :disabled="bundleBusy"
            />
          </label>
          <div class="rc-form-row">
            <label>
              <span>合集名称（可选）</span>
              <n-input v-model:value="bundleForm.title" placeholder="游戏名，便于辨识" :disabled="bundleBusy" />
            </label>
            <label>
              <span>TitleID（可选）</span>
              <n-input
                v-model:value="bundleForm.title_id"
                placeholder="16 位十六进制，如 010081a00ee62000"
                :disabled="bundleBusy"
              />
            </label>
          </div>
        </div>

        <div v-if="bundleError" class="rc-alert warn">{{ bundleError }}</div>

        <div v-if="bundlePlan" class="bundle-plan">
          <div class="rc-toolbar">
            <div class="rc-toolbar-info">
              <span class="rc-snapshot">解析计划 · {{ bundlePlan.source_file_count }} 个源文件 / {{ bundlePlan.items.length }} 项</span>
            </div>
          </div>
          <div v-if="bundlePlan.issues.length" class="rc-alert warn">
            <div v-for="(issue, i) in bundlePlan.issues" :key="i">· {{ issue }}</div>
          </div>
          <div v-for="item in bundlePlan.items" :key="`preview-${item.position}-${item.file_name}`" class="bundle-item">
            <n-tag size="tiny" :bordered="false" :type="itemTypeTagType(item.content_type)">{{ itemTypeLabel(item.content_type) }}</n-tag>
            <span class="mono">{{ item.title_id || '未识别' }}</span>
            <span v-if="item.version" class="muted">v{{ item.version }}</span>
            <span class="bundle-item-name">{{ item.file_name }}</span>
            <n-tag size="tiny" :bordered="false" :type="bundleItemTagType(item.status)">{{ bundleItemLabel(item.status) }}</n-tag>
            <span v-if="item.reason" class="muted">{{ item.reason }}</span>
          </div>
        </div>

        <div class="rc-modal-foot">
          <n-button secondary :loading="bundlePreviewing" :disabled="bundleBusy || !online" @click="previewBundle">解析合集</n-button>
          <n-button
            type="primary"
            :loading="bundleCreating"
            :disabled="bundleBusy || !online || !bundlePlan"
            @click="submitBundleCreate"
          >
            创建并开始安装
          </n-button>
          <n-button secondary :disabled="bundleBusy" @click="bundlesShow = false">关闭</n-button>
          <span v-if="!online" class="muted">设备当前离线，无法执行安装。</span>
        </div>
      </template>
      <div v-else class="rc-alert">
        当前为只读身份：可浏览下方合集计划、进度与复核阻塞原因；创建、重试、取消与复核放行需安装权限。
      </div>

      <NDivider />

      <div class="rc-toolbar">
        <div class="rc-toolbar-info">
          <span class="rc-snapshot">历史合集（{{ bundleList.length }}）</span>
        </div>
        <div class="rc-toolbar-actions">
          <n-button size="small" secondary :loading="bundleLoading" @click="loadBundles">刷新</n-button>
        </div>
      </div>

      <div v-if="!bundleList.length" class="muted" style="padding: 8px 0">暂无合集安装记录。</div>

      <div v-for="bundle in bundleList" :key="bundle.id" class="bundle-record">
        <div class="install-status-head">
          <n-tag size="small" :bordered="false" :type="bundleTagType(bundle.state)">{{ bundleStateLabel(bundle.state) }}</n-tag>
          <strong>{{ bundle.name || `合集 #${bundle.id}` }}</strong>
          <span class="muted">任务 #{{ bundle.torrent_task_id }} · {{ relTime(bundle.updated_at) }}</span>
          <span v-if="bundle.summary && bundle.summary.total !== undefined" class="muted">
            共 {{ bundle.summary.total }} 项 · 完成 {{ bundleDoneCount(bundle) }} · 跳过 {{ bundle.summary.skipped || 0 }}
            <template v-if="bundleFailedCount(bundle)"> · 失败 {{ bundleFailedCount(bundle) }}</template>
          </span>
          <span class="bundle-record-actions">
            <n-button
              v-if="canInstall && bundle.state === 'failed'"
              size="tiny"
              secondary
              @click="retryBundle(bundle)"
            >
              重试失败项
            </n-button>
            <n-button
              v-if="canDanger && ['queued', 'installing'].includes(bundle.state)"
              size="tiny"
              type="error"
              secondary
              @click="cancelBundle(bundle)"
            >
              取消
            </n-button>
          </span>
        </div>
        <div v-if="bundle.error" class="rc-alert warn">{{ bundle.error }}</div>
        <div v-for="item in bundle.items" :key="item.id" class="bundle-item">
          <n-tag size="tiny" :bordered="false" :type="itemTypeTagType(item.content_type)">{{ itemTypeLabel(item.content_type) }}</n-tag>
          <span class="mono">{{ item.title_id || '未识别' }}</span>
          <span v-if="item.version" class="muted">v{{ item.version }}</span>
          <span class="bundle-item-name">{{ item.file_name }}</span>
          <n-tag size="tiny" :bordered="false" :type="bundleItemTagType(item.state)">{{ bundleItemLabel(item.state) }}</n-tag>
          <span v-if="item.result_msg" class="muted">{{ item.result_msg }}</span>
          <span v-if="item.skip_reason" class="muted">{{ item.skip_reason }}</span>
          <n-button
            v-if="canInstall && item.state === 'failed'"
            size="tiny"
            tertiary
            @click="retryBundle(bundle, item)"
          >
            重试该项
          </n-button>
          <template v-if="canInstall && item.state === 'needs_review'">
            <n-button
              size="tiny"
              tertiary
              type="primary"
              @click="reviewBundleItem(bundle, item, 'approve')"
            >
              放行安装
            </n-button>
            <n-button
              size="tiny"
              tertiary
              @click="reviewBundleItem(bundle, item, 'mark_installed')"
            >
              标记已装
            </n-button>
          </template>
        </div>
        <div v-if="bundle.timeline && bundle.timeline.length" class="bundle-timeline">
          <div v-for="event in bundle.timeline" :key="event.id" class="bundle-timeline-item">
            <span class="muted">{{ relTime(event.created_at) }}</span>
            <n-tag size="tiny" :bordered="false" :type="event.level === 'warning' ? 'warning' : 'info'">
              {{ event.event_type }}
            </n-tag>
            <span>{{ event.message }}</span>
          </div>
        </div>
      </div>
    </div>
  </n-modal>

  <!-- 系统控制 -->
  <n-modal
    v-model:show="systemShow"
    preset="card"
    :bordered="false"
    :title="`系统控制 · ${dev.display_name}`"
    :mask-closable="false"
    style="width: 760px; max-width: 95vw"
  >
    <div class="rc-modal">
      <div class="sys-summary">
        <div class="sys-summary-item">
          <span>连接状态</span>
          <strong :class="online ? 'ok-text' : 'warn-text'">{{ online ? '已连接' : '离线' }}</strong>
        </div>
        <div class="sys-summary-item">
          <span>机器状态</span>
          <strong>{{ machineText }}</strong>
        </div>
        <div class="sys-summary-item">
          <span>固件</span>
          <strong>{{ dev.firmware || '—' }}</strong>
        </div>
        <div class="sys-summary-item">
          <span>运行时长</span>
          <strong>{{ fmtDuration(dev.uptime_s) }}</strong>
        </div>
      </div>

      <div class="sys-action-grid">
        <div class="sys-action-card blue">
          <div class="sys-action-icon">▣</div>
          <strong>素材采集（方案 C）</strong>
          <p>程序主动截屏在当前架构不可达：sysmodule 上下文无 applet 会话，探针返回 <code>applet_rc=0x1159</code>、<code>capssu_init=0x66cce</code>，无法写入相册。请用手柄截图 / 录制键把画面落到相册，再到「相册管理」浏览、下载与批量搬运。</p>
        </div>
        <div class="sys-action-card amber">
          <div class="sys-action-icon">↻</div>
          <strong>重启 Switch</strong>
          <p>设备立即重启，约 1 分钟后重新上线；未保存的游戏进度可能丢失。</p>
          <n-button
            size="small"
            type="warning"
            secondary
            :disabled="!canDanger"
            :loading="sysBusy === 'reboot'"
            @click="sysConfirm = 'reboot'"
          >重启设备</n-button>
        </div>
        <div class="sys-action-card red">
          <div class="sys-action-icon">⏻</div>
          <strong>关闭 Switch</strong>
          <p>设备将进入关机状态，需要手动按电源键重新开机。</p>
          <n-button
            size="small"
            type="error"
            secondary
            :disabled="!canDanger"
            :loading="sysBusy === 'shutdown'"
            @click="sysConfirm = 'shutdown'"
          >关机</n-button>
        </div>
      </div>

      <div v-if="sysConfirm" class="sys-confirm">
        <div>
          <strong>{{ sysConfirm === 'reboot' ? '确认重启 Switch？' : '确认关闭 Switch？' }}</strong>
          <p v-if="sysConfirm === 'reboot'">「{{ dev.display_name }}」将立即重启并短暂离线，在线任务会被中断。</p>
          <p v-else>「{{ dev.display_name }}」将关机并离线，之后只能手动开机。</p>
        </div>
        <div class="sys-confirm-actions">
          <n-button size="small" type="warning" :loading="sysBusy === sysConfirm" @click="executePowerAction(sysConfirm)">确认执行</n-button>
          <n-button size="small" secondary @click="sysConfirm = ''">取消</n-button>
        </div>
      </div>

      <div v-if="sysResult" class="sys-result" :class="sysResult.type">
        <div class="sys-result-title">
          <strong>{{ sysResult.title }}</strong>
          <span class="muted">{{ relTime(sysResult.updated_at) }}</span>
        </div>
        <pre v-if="sysResult.msg">{{ sysResult.msg }}</pre>
      </div>
    </div>
  </n-modal>

  <!-- G3 设备媒体素材增量同步（平台归档；只读可查看/下载，写与清理按权限隐藏） -->
  <n-modal
    v-model:show="mediaShow"
    preset="card"
    :bordered="false"
    :title="`素材同步 · ${dev.display_name}`"
    :mask-closable="false"
    style="width: 960px; max-width: 96vw"
  >
    <div class="rc-modal">
      <div v-if="canTransfer" class="rc-toolbar rc-toolbar-stack">
        <n-input
          v-model:value="mediaSubdir"
          size="small"
          placeholder="子目录（可选，如 2026/12；留空枚举相册根做全量分片同步）"
          class="media-param"
        />
        <n-input-number v-model:value="mediaLimit" :min="1" :max="50" size="small" placeholder="单轮上限" class="media-param" />
        <span class="rc-snapshot">留空子目录 = 全量分片同步；单轮上限只约束本轮批次，后台自动续跑。</span>
      </div>
      <div class="rc-toolbar rc-toolbar-stack">
        <div class="rc-toolbar-info">
          <span class="rc-snapshot">{{ mediaStateText }}</span>
          <span v-if="mediaStatus.last_sync_at" class="rc-snapshot">最近完成 {{ relTime(mediaStatus.last_sync_at) }}</span>
          <span v-if="mediaStatus.total_bytes" class="rc-snapshot">已归档 {{ fmtBytes(mediaStatus.total_bytes) }}</span>
        </div>
        <div class="rc-toolbar-actions">
          <n-button size="small" secondary :loading="mediaLoading" :disabled="mediaRunning" @click="loadMediaSync">手动刷新</n-button>
          <n-button
            v-if="canTransfer"
            size="small"
            type="primary"
            secondary
            :loading="mediaBusy"
            :disabled="mediaRunning"
            @click="runMediaSync"
          >{{ mediaBusy ? '正在发起…' : '拉取新相册素材 / 增量同步' }}</n-button>
          <n-button
            v-if="canTransfer"
            size="small"
            tertiary
            type="error"
            :disabled="!mediaItems.length || mediaCleaning"
            @click="cleanMediaSync"
          >清理平台副本</n-button>
        </div>
      </div>

      <div v-if="mediaError" class="rc-alert warn">{{ mediaError }}</div>
      <div v-if="mediaStatus.state === 'failed'" class="rc-alert warn">
        <div>同步未完成：{{ mediaStatus.error || '未知原因' }}（未伪造素材，可重试）</div>
        <n-button v-if="canTransfer" size="tiny" secondary class="media-retry" @click="runMediaSync">重试（同参数）</n-button>
      </div>

      <div v-if="mediaRunning" class="media-progress">
        <div class="media-progress-head">
          <span class="media-stage">{{ mediaStageText }}</span>
          <span class="rc-snapshot">已用时 {{ fmtDuration(mediaProgress.elapsed_sec) }}</span>
        </div>
        <div class="media-progress-grid">
          <span>已枚举目录 <b>{{ mediaProgress.dirs_enumerated || 0 }}</b></span>
          <span>待展开队列 <b>{{ mediaProgress.dirs_queued || 0 }}</b></span>
          <span>已发现文件 <b>{{ mediaProgress.files_seen || 0 }}</b></span>
          <span>已拉文件 <b>{{ mediaProgress.files_pulled || 0 }}</b></span>
          <span>已拉字节 <b>{{ fmtBytes(mediaProgress.bytes_pulled) }}</b></span>
          <span v-if="mediaProgress.current_subdir" class="media-progress-subdir">当前子目录 <b>{{ mediaProgress.current_subdir }}</b></span>
          <span v-if="mediaProgress.dead_dirs" class="rc-snapshot">空目录跳过 {{ mediaProgress.dead_dirs }}</span>
          <span v-if="mediaProgress.failed_dirs" class="rc-snapshot">失败目录 {{ mediaProgress.failed_dirs }}</span>
        </div>
        <div class="rc-snapshot">游标 #{{ mediaProgress.cursor || 0 }}（分片续跑，中断后下次继续）</div>
      </div>

      <div v-if="mediaLoading && !mediaItems.length" class="rc-empty">
        <div class="rc-skeleton-line"></div>
        <div class="rc-skeleton-line short"></div>
        <span>正在读取同步状态…</span>
      </div>
      <div v-else-if="!mediaItems.length" class="rc-empty">
        <div class="rc-empty-icon">▤</div>
        <strong>{{ mediaStatus.state === 'cleared' ? '平台归档已清理' : '暂无已归档素材' }}</strong>
        <span>{{ canTransfer ? '点击「拉取新相册素材 / 增量同步」把相册新素材归档到平台。' : '当前为只读身份，可查看管理员归档的素材。' }}</span>
      </div>

      <div v-else class="media-list">
        <div v-for="item in mediaItems" :key="item.id" class="media-item" :class="item.state">
          <div class="media-main">
            <strong :title="item.source_path">{{ item.file_name }}</strong>
            <span class="muted">{{ item.source_path }}</span>
          </div>
          <div class="media-meta">
            <span class="media-state" :class="item.state">{{ mediaItemStateText(item.state) }}</span>
            <span>{{ fmtBytes(item.size) }}</span>
            <span v-if="item.sha256" class="muted" :title="item.sha256">{{ item.sha256.slice(0, 10) }}</span>
            <span v-if="item.sync_at" class="muted">{{ relTime(item.sync_at) }}</span>
          </div>
          <div class="media-actions">
            <button v-if="item.state === 'synced'" type="button" title="下载到本机" @click="downloadMediaItem(item)">⤓</button>
            <span v-if="item.state === 'failed' && item.error" class="media-error">{{ item.error }}</span>
            <span v-if="item.state === 'skipped' && item.error" class="muted">{{ mediaSkipReason(item.error) }}</span>
          </div>
        </div>
      </div>
    </div>
  </n-modal>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  apiFetchBlob,
  apiGet,
  apiPost,
  apiPutRaw,
  copyText,
  fmtBytes,
  fmtDuration,
  fmtTime,
  mediaUrl,
  saveBlob,
} from '../api'
import { dialog, message } from '../ui'

const props = defineProps({
  dev: { type: Object, required: true },
  // 当前账号对该设备的权限分级：view / transfer / install / danger；admin 由调用方传全量。
  permissions: { type: Array, default: () => [] },
})
const emit = defineEmits(['updated'])

const deviceId = computed(() => props.dev.device_id || '')
const online = computed(() => props.dev.link_state === 'online')

const canView = computed(() => props.permissions.includes('view'))
const canTransfer = computed(() => props.permissions.includes('transfer'))
const canInstall = computed(() => props.permissions.includes('install'))
const canDanger = computed(() => props.permissions.includes('danger'))

function relTime(ts) {
  if (!ts) return '—'
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - Number(ts))
  if (diff < 60) return `${diff} 秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  return fmtTime(ts)
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function cacheKey(key) {
  return `tsb.remote.${deviceId.value}.${key}`
}
function saveSnapshot(key, task) {
  if (!task || !task.result_msg) return
  try {
    localStorage.setItem(
      cacheKey(key),
      JSON.stringify({
        id: task.id,
        msg: task.result_msg,
        state: task.state,
        rc: task.result_code,
        updated_at: task.updated_at,
      })
    )
  } catch {
    /* storage 不可用时忽略 */
  }
}
function readSnapshot(key) {
  try {
    const raw = localStorage.getItem(cacheKey(key))
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

async function runTask(action, params = {}, options = {}) {
  const { confirmed = false, timeout = 16000, key = '', extra = {}, onTask = null } = options
  const body = { action, params: params || {}, ...extra }
  if (confirmed) body.confirmed = true
  const resp = await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/dispatch`, body)
  let task = resp.task || null
  if (onTask) onTask(task)
  const deadline = Date.now() + timeout
  while (task && !['done', 'failed'].includes(task.state) && Date.now() < deadline) {
    await sleep(1000)
    try {
      const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId.value)}/tasks`)
      const found = (data.items || []).find((item) => item.id === task.id)
      if (found) {
        task = found
        if (onTask) onTask(found)
      }
    } catch {
      /* 继续等待设备上报 */
    }
  }
  if (key && task && task.state === 'done') saveSnapshot(key, task)
  emit('updated')
  return task
}

const machineText = computed(() => {
  const dev = props.dev
  if (dev.machine_state === 'in_game') return `游戏中${dev.foreground_title ? ` · ${dev.foreground_title}` : ''}`
  if (dev.machine_state === 'installing') return '安装中'
  if (dev.machine_state === 'idle') return '空闲'
  if (dev.machine_state === 'sleeping') return '休眠中'
  return '状态未知'
})
const machineTagType = computed(() => {
  const s = props.dev.machine_state
  if (s === 'idle') return 'success'
  if (s === 'in_game') return 'info'
  if (s === 'installing') return 'warning'
  return 'default'
})
const foregroundText = computed(() => {
  if (props.dev.foreground_title) return props.dev.foreground_title
  if (props.dev.foreground_title_id) return props.dev.foreground_title_id
  return '主界面'
})

const allTiles = [
  { id: 'status', label: '设备状态', desc: '电量、温度与存储', color: '#5aa7ff', soft: 'rgba(68,145,255,.16)', icon: 'M4 7h13a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2Zm17 3v4M7 10v4m3-4v4' },
  { id: 'apps', label: '应用管理', desc: '查看与卸载软件', color: '#6fd6a4', soft: 'rgba(75,196,134,.15)', icon: 'M4 4h6v6H4V4Zm10 0h6v6h-6V4ZM4 14h6v6H4v-6Zm10 0h6v6h-6v-6Z' },
  { id: 'album', label: '相册管理', desc: '浏览相册文件', color: '#f0bf6a', soft: 'rgba(240,179,90,.15)', icon: 'M4 5h16v14H4V5Zm3 10 3.5-4 3 3 2-2 2.5 3M8.5 9h.01' },
  { id: 'media', label: '素材同步', desc: '相册素材增量归档', color: '#8fd0c8', soft: 'rgba(111,206,194,.15)', icon: 'M12 3v12m0 0 4-4m-4 4-4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2' },
  { id: 'files', label: 'SD 卡文件', desc: '目录、新建与整理', color: '#b79bff', soft: 'rgba(155,124,255,.16)', icon: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z' },
  { id: 'install', label: '安装 NSP', desc: '直链下载并安装', color: '#ff9f7a', soft: 'rgba(255,147,105,.15)', icon: 'M12 3v11m0 0 4-4m-4 4-4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2' },
  { id: 'bundles', label: '合集安装', desc: '本体 + 补丁 + DLC 一键编排', color: '#7ac7ff', soft: 'rgba(102,180,255,.15)', icon: 'M4 5h16v4H4V5Zm0 5h10v4H4v-4Zm0 5h16v4H4v-4Z' },
  { id: 'system', label: '系统控制', desc: '重启、关机与素材采集说明', color: '#ff8d9e', soft: 'rgba(255,120,143,.15)', icon: 'M12 3v8M7.5 6.5a7.5 7.5 0 1 0 9 0' },
]

// 只读瓦片（状态/应用/相册/文件/合集浏览）需 view；安装瓦片需 install；系统控制需 danger。
// 合集历史/计划/进度对只读身份开放浏览，写操作（创建/预览/重试/取消/复核放行）仍按 install/danger 隐藏。
const VIEW_TILES = new Set(['status', 'apps', 'album', 'files', 'bundles', 'media'])
const INSTALL_TILES = new Set(['install'])
const visibleTiles = computed(() =>
  allTiles.filter((tile) => {
    if (VIEW_TILES.has(tile.id)) return canView.value
    if (INSTALL_TILES.has(tile.id)) return canInstall.value
    if (tile.id === 'system') return canDanger.value
    return true
  }),
)

function tileMeta(tile) {
  if (tile.id === 'status') {
    const battery = props.dev.battery
    if (battery !== null && battery !== undefined) {
      return `电量 ${battery}%${props.dev.charging ? ' · 充电中' : ''}`
    }
    return online.value ? '实时读取电量与温度' : '连接后读取设备状态'
  }
  if (tile.id === 'apps') return '查看已安装应用与卸载'
  if (tile.id === 'album') return '相册目录浏览与整理'
  if (tile.id === 'media') return canTransfer.value ? '增量拉取相册素材到平台归档' : '查看已归档素材清单与状态'
  if (tile.id === 'files') return '浏览 SD 卡、新建与删除'
  if (tile.id === 'install') return '通过 NSP 直链远程安装'
  if (tile.id === 'bundles') return canInstall.value ? '按本体 → 补丁 → DLC 顺序逐项安装' : '浏览合集计划、进度与复核阻塞原因'
  return '重启、关闭设备，查看素材采集方案说明'
}

// ---------- 设备状态 ----------
const statusShow = ref(false)
const statusLoading = ref(false)
const statusError = ref('')
const statusSnap = ref(null)

function parsePower(msg) {
  const out = { battery: -1, raw: -1, charger: -1, charging: false, pcb: NaN, soc: NaN, sdTotal: 0, sdFree: 0, ip: '' }
  const line = String(msg || '')
    .split('\n')
    .find((item) => item.startsWith('PWR '))
  if (!line) return out
  const kv = {}
  for (const match of line.matchAll(/([a-zA-Z_]+)=([^\s]+)/g)) kv[match[1]] = match[2]
  const num = (value) => {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : NaN
  }
  out.battery = num(kv.battery)
  out.raw = num(kv.raw)
  out.charger = num(kv.charger)
  out.charging = kv.chg_en === '1'
  const tempC = (value) => {
    const milli = num(value)
    return Number.isFinite(milli) && milli > -500 ? milli / 1000 : NaN
  }
  out.pcb = tempC(kv.pcb_mc)
  out.soc = tempC(kv.soc_mc)
  out.sdTotal = num(kv.sd_total)
  out.sdFree = num(kv.sd_free)
  out.ip = kv.ip || ''
  return out
}

const statusParsed = computed(() => parsePower(statusSnap.value?.msg))
const statusBattery = computed(() => {
  const value = statusParsed.value.battery
  if (Number.isFinite(value) && value >= 0) return value
  if (props.dev.battery !== null && props.dev.battery !== undefined) return Number(props.dev.battery)
  return null
})
const statusBatteryText = computed(() =>
  statusBattery.value === null ? '—' : `${Math.round(statusBattery.value)}%`
)
const batteryOrbStyle = computed(() => {
  const pct = statusBattery.value === null ? 0 : Math.max(0, Math.min(100, statusBattery.value))
  return {
    background: `conic-gradient(from 180deg, ${props.dev.charging || statusParsed.value.charging ? '#55d187' : '#4f8cff'} ${pct * 3.6}deg, rgba(255,255,255,.08) 0deg)`,
  }
})
const statusFreshText = computed(() => {
  if (statusSnap.value && !online.value) return `缓存于 ${relTime(statusSnap.value.updated_at)} · 设备离线`
  if (statusSnap.value) return `更新于 ${relTime(statusSnap.value.updated_at)}`
  if (statusLoading.value) return '正在读取设备状态…'
  if (!online.value) return '设备离线 · 上线后自动读取'
  return '尚未读取状态'
})
const storageTotal = computed(() => statusParsed.value.sdTotal || null)
const storageFree = computed(() =>
  statusParsed.value.sdFree || props.dev.storage_free || 0
)
const storagePercent = computed(() => {
  if (!storageTotal.value) return 0
  return Math.max(0, Math.min(100, Math.round(((storageTotal.value - storageFree.value) / storageTotal.value) * 100)))
})
const storageSummary = computed(() => {
  if (!storageTotal.value) return '等待设备回传容量信息'
  return `${fmtBytes(storageFree.value)} 可用 / ${fmtBytes(storageTotal.value)}`
})
const chargerText = computed(() => {
  const charger = statusParsed.value.charger
  if (charger < 0) return '—'
  if (statusParsed.value.charging || charger === 1) return statusParsed.value.charging ? '正在充电' : '已连接电源'
  if (charger === 2) return '低功率供电'
  return '未连接充电器'
})
function formatTemp(value) {
  if (!Number.isFinite(value) || value <= -50) return '—'
  return `${value.toFixed(1)} °C`
}

async function loadStatus(manual = false) {
  if (!online.value) {
    statusError.value = statusSnap.value
      ? `设备当前离线，当前显示上次缓存状态（${relTime(statusSnap.value.updated_at)}）。`
      : '设备当前离线，上线后将自动读取实时状态。'
    return
  }
  if (statusLoading.value) return
  statusLoading.value = true
  statusError.value = ''
  try {
    const task = await runTask('power_info', {}, { timeout: 13000, key: 'status' })
    if (task?.state === 'done') {
      statusSnap.value = { msg: task.result_msg, updated_at: task.updated_at, id: task.id, state: task.state }
    } else if (task?.state === 'failed') {
      statusError.value = task.result_msg || '读取状态失败'
    } else {
      statusError.value = manual ? '设备暂未响应，指令可能仍在队列中。' : '等待设备响应中，可点击刷新重试。'
    }
  } catch (cause) {
    statusError.value = cause.message || '读取设备状态失败'
  } finally {
    statusLoading.value = false
  }
}

// ---------- 应用管理 ----------
const appsShow = ref(false)
const appsLoading = ref(false)
const appsError = ref('')
const appSnap = ref(null)
const appQuery = ref('')
const appFilter = ref('all')
const appTypeFilter = ref('all')
const appSort = ref('title_id')
const uninstalling = ref('')
const appExitBusy = ref(false)
const appsActionResult = ref(null)
const appsData = ref({ items: [], updated_at: null })
const appsMeta = ref({ data_limits: [] })
const exportingApps = ref('')
const coverFailed = reactive({})

const APP_TYPE_SHORT = { '128': 'APP', '129': 'UPD', '130': 'DLC' }
const APP_TYPE_KEYS = { base: '128', patch: '129', dlc: '130' }

const appSortOptions = [
  { label: '按 TitleID', value: 'title_id' },
  { label: '按名称', value: 'name' },
  { label: '按类型', value: 'type' },
  { label: '按版本', value: 'version' },
  { label: '按大小', value: 'size_bytes' },
]

function appTypeShort(type) {
  return APP_TYPE_SHORT[type] || 'PKG'
}
function coverSrc(app) {
  if (!app.cover || coverFailed[app.title_id]) return ''
  return mediaUrl(app.cover, 120)
}
function onCoverError(app) {
  coverFailed[app.title_id] = true
}

const appsParsed = computed(() => ({
  items: appsData.value.items,
  sdCount: appsData.value.items.filter((item) => item.storage === 'sd').length,
  nandCount: appsData.value.items.filter((item) => item.storage === 'nand').length,
  appCount: appsData.value.items.filter((item) => item.type === '128').length,
  truncated: String(appSnap.value?.msg || '').length >= 11600,
}))
const appTabs = computed(() => [
  { value: 'all', label: `全部 ${appsParsed.value.items.length}` },
  { value: 'sd', label: `SD 卡 ${appsParsed.value.sdCount}` },
  { value: 'nand', label: `机身 ${appsParsed.value.nandCount}` },
])
const appTypeTabs = computed(() => {
  const counts = { all: appsParsed.value.items.length, base: 0, patch: 0, dlc: 0, unknown: 0 }
  for (const item of appsParsed.value.items) {
    if (item.type === '128') counts.base += 1
    else if (item.type === '129') counts.patch += 1
    else if (item.type === '130') counts.dlc += 1
    else counts.unknown += 1
  }
  return [
    { value: 'all', label: `类型 ${counts.all}` },
    { value: 'base', label: `本体 ${counts.base}` },
    { value: 'patch', label: `补丁 ${counts.patch}` },
    { value: 'dlc', label: `DLC ${counts.dlc}` },
    { value: 'unknown', label: `其他 ${counts.unknown}` },
  ]
})

function _appSortValue(item) {
  switch (appSort.value) {
    case 'name':
      return { text: (item.name || '').toLowerCase() }
    case 'type':
      return { text: `${item.type || ''}|${item.title_id || ''}` }
    case 'version':
      return { num: Number(item.version || 0), text: String(item.title_id || '') }
    case 'size_bytes':
      return { num: item.size_bytes == null ? -1 : item.size_bytes, text: String(item.title_id || '') }
    default:
      return { text: String(item.title_id || '') }
  }
}

const filteredApps = computed(() => {
  const query = appQuery.value.trim().toLowerCase()
  const items = appsParsed.value.items.filter((item) => {
    if (appFilter.value !== 'all' && item.storage !== appFilter.value) return false
    if (appTypeFilter.value !== 'all') {
      if (appTypeFilter.value === 'unknown') {
        if (['128', '129', '130'].includes(item.type)) return false
      } else if (item.type !== APP_TYPE_KEYS[appTypeFilter.value]) {
        return false
      }
    }
    if (!query) return true
    const name = (item.name || '').toLowerCase()
    return (
      item.title_id.includes(query) ||
      String(item.version).includes(query) ||
      item.type_label.toLowerCase().includes(query) ||
      (item.source_label || '').toLowerCase().includes(query) ||
      name.includes(query)
    )
  })
  return [...items].sort((a, b) => {
    const va = _appSortValue(a)
    const vb = _appSortValue(b)
    if (va.num != null && vb.num != null) {
      if (va.num !== vb.num) return va.num - vb.num
      return va.text < vb.text ? -1 : va.text > vb.text ? 1 : 0
    }
    return va.text < vb.text ? -1 : va.text > vb.text ? 1 : 0
  })
})
function formatTitleId(tid) {
  return `${tid.slice(0, 8)}-${tid.slice(8)}`
}

async function refreshApps() {
  const data = await apiGet(
    `/api/devices/${encodeURIComponent(deviceId.value)}/apps/library?page_size=1000`
  )
  appsData.value = { items: data?.items || [], updated_at: data?.updated_at || null }
  appsMeta.value = { data_limits: data?.data_limits || [] }
}

async function exportApps(fmt) {
  if (!deviceId.value) return
  exportingApps.value = fmt
  try {
    const params = new URLSearchParams({ format: fmt })
    if (appTypeFilter.value !== 'all') params.set('type', appTypeFilter.value)
    const query = appQuery.value.trim()
    if (query) params.set('q', query)
    const blob = await apiFetchBlob(
      `/api/devices/${encodeURIComponent(deviceId.value)}/apps/export?${params.toString()}`
    )
    const stamp = new Date().toISOString().slice(0, 10)
    saveBlob(blob, `tsb-apps-${deviceId.value}-${stamp}.${fmt}`)
  } catch (cause) {
    message.error(cause.message || '导出应用清单失败')
  } finally {
    exportingApps.value = ''
  }
}

async function loadApps(manual = false) {
  if (!online.value) {
    appsError.value = '设备当前离线，暂时无法读取应用列表。'
    return
  }
  if (appsLoading.value) return
  appsLoading.value = true
  appsError.value = ''
  appsActionResult.value = null
  try {
    const task = await runTask('app_list', {}, { timeout: 14000, key: 'apps' })
    if (task?.state === 'done') {
      appSnap.value = { msg: task.result_msg, updated_at: task.updated_at, id: task.id, state: task.state }
      await refreshApps()
    } else if (task?.state === 'failed') {
      appsError.value = task.result_msg || '读取应用列表失败'
    } else {
      appsError.value = manual ? '设备暂未响应，请稍后刷新。' : '等待设备响应中，可点击刷新重试。'
    }
  } catch (cause) {
    appsError.value = cause.message || '读取应用列表失败'
  } finally {
    appsLoading.value = false
  }
}

function confirmExitApp() {
  dialog.warning({
    title: '退出当前游戏',
    content:
      '将强制关闭 Switch 前台运行的应用（强杀进程，非干净退出）；系统可能弹出「软件已关闭」错误框，需按 OK 后回桌面。确定继续吗？',
    positiveText: '确认退出',
    negativeText: '取消',
    onPositiveClick: async () => {
      appExitBusy.value = true
      appsActionResult.value = null
      try {
        const task = await runTask('app_exit', {}, { confirmed: true, timeout: 14000 })
        const msg = task?.result_msg || ''
        const status = /status=([a-z_]+)/.exec(msg)?.[1] || ''
        if (task?.state === 'done' && status === 'exited') {
          appsActionResult.value = { type: 'ok', title: '已退出当前应用', msg }
          message.success('已退出当前前台应用')
        } else if (status === 'no_foreground') {
          appsActionResult.value = { type: 'warn', title: '当前无前台应用', msg }
          message.info('当前处于桌面态，没有可退出的应用')
        } else {
          const rc = /rc=0x([0-9a-fA-F]+)/.exec(msg)?.[1] || '?'
          appsActionResult.value = { type: 'error', title: `退出失败（rc=0x${rc}）`, msg }
          message.error(task?.result_msg || '退出失败，请查看设备回传')
        }
        await refreshApps()
      } catch (cause) {
        appsActionResult.value = { type: 'error', title: '退出失败', msg: cause.message || '' }
        message.error(cause.message || '退出失败')
      } finally {
        appExitBusy.value = false
      }
    },
  })
}

function confirmUninstall(app) {
  const label = app.name || formatTitleId(app.title_id)
  dialog.warning({
    title: '卸载应用',
    content: `确定从「${props.dev.display_name}」卸载 ${label}（${app.type_label}）吗？本体、更新补丁与相关内容都会被删除，且不可恢复。`,
    positiveText: '确认卸载',
    negativeText: '取消',
    onPositiveClick: async () => {
      uninstalling.value = app.title_id
      appsActionResult.value = null
      try {
        const task = await runTask('app_uninstall', {}, {
          confirmed: true,
          timeout: 16000,
          extra: { title_id: app.title_id },
        })
        if (task?.state === 'done') {
          const metas = Number(/metas=(\d+)/.exec(task.result_msg || '')?.[1] || 0)
          if (metas > 0) {
            appsActionResult.value = { type: 'ok', title: `已卸载 ${label}`, msg: task.result_msg }
            message.success(`已卸载 ${label}，正在刷新列表`)
          } else {
            appsActionResult.value = { type: 'warn', title: '卸载未删除条目', msg: task.result_msg || '设备未返回删除条目' }
            message.warning('卸载指令已执行，但设备未返回删除条目，请刷新确认')
          }
          await loadApps(true)
        } else {
          appsActionResult.value = { type: 'error', title: '卸载失败', msg: task?.result_msg || '设备回传为空' }
          message.error(task?.result_msg || '卸载失败，请查看设备回传')
        }
      } catch (cause) {
        appsActionResult.value = { type: 'error', title: '卸载失败', msg: cause.message || '' }
        message.error(cause.message || '卸载失败')
      } finally {
        uninstalling.value = ''
      }
    },
  })
}

// ---------- 文件 / 相册 ----------
const fileShow = ref(false)
const fileMode = ref('files')
const filePath = ref('/switch')
const fileLoading = ref(false)
const fileError = ref('')
const fileSnap = ref(null)
const fileQuery = ref('')
const fileKind = ref('all')
const fileAction = ref('')
const fileActionTarget = ref(null)
const fileActionValue = ref('')
const fileActionBusy = ref(false)
const fileNotice = ref(null)
const selectedEntry = ref(null)

// ---------- D1 文件传输（上传到 SD / 下载到本机 / 相册预览与批量下载） ----------
const transfers = ref([])
const transferBusy = ref(false)
const transferClearing = ref(false)
const checkedNames = ref(new Set())
const previewShow = ref(false)
const previewEntry = ref(null)
const previewUrl = ref('')
const previewLoading = ref(false)
const fileInput = ref(null)
const TRANSFER_TERMINAL = ['done', 'failed', 'canceled']

function isTransferActive(t) {
  return !TRANSFER_TERMINAL.includes(t.state)
}

const activeTransferCount = computed(() => transfers.value.filter(isTransferActive).length)
const finishedTransferCount = computed(
  () => transfers.value.filter((t) => TRANSFER_TERMINAL.includes(t.state)).length
)
// 进行中的任务固定排在前面，已结束的按时间倒序排在后面
const sortedTransfers = computed(() => {
  const active = transfers.value.filter(isTransferActive)
  const finished = transfers.value.filter((t) => TRANSFER_TERMINAL.includes(t.state))
  return [...active, ...finished]
})

function transferPath(t) {
  return `/api/devices/${encodeURIComponent(deviceId.value)}/transfers/${t.id}`
}

function transferStateLabel(state) {
  return (
    {
      queued: '排队中',
      downloading: '下载到设备',
      uploading: '上传到平台',
      done: '完成',
      failed: '失败',
      canceled: '已取消',
    }[state] || state
  )
}

function transferPct(t) {
  if (!t.size) return t.state === 'done' ? '100%' : '0%'
  return `${Math.min(100, Math.round((t.progress / t.size) * 100))}%`
}

// 与后端 `_PROTECTED_PATH_PREFIXES` 同口径：密钥/配置/系统模块/boot 目录，触碰须二次确认。
const PROTECTED_PATH_PREFIXES = [
  '/switch/prod.keys',
  '/switch/title.keys',
  '/switch/dev.keys',
  '/switch/agent/remote.conf',
  '/atmosphere/contents/010000000000bda2/exefs.nsp',
  '/bootloader/',
  '/Nintendo/Contents/registered/',
]
function isProtectedPath(p) {
  return PROTECTED_PATH_PREFIXES.some((x) => p === x || p.startsWith(x))
}

async function loadTransfers() {
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId.value)}/transfers`)
    transfers.value = (data.items || []).slice(0, 30)
  } catch {
    /* 传输列表刷新失败不打断工作台 */
  }
}

async function pollTransfer(transferId, { timeoutMs = 120000 } = {}) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    await sleep(1500)
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId.value)}/transfers`)
    const fresh = (data.items || []).find((x) => x.id === transferId)
    if (fresh) {
      const idx = transfers.value.findIndex((x) => x.id === transferId)
      if (idx >= 0) transfers.value[idx] = fresh
      else transfers.value.unshift(fresh)
      if (['done', 'failed', 'canceled'].includes(fresh.state)) return fresh
    }
  }
  return transfers.value.find((x) => x.id === transferId) || null
}

// 从设备拉取文件到平台，返回 Blob；失败返回 null。
async function pullEntry(entry) {
  const devicePath = joinPath(filePath.value, entry.name)
  const created = await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/transfers`, {
    direction: 'upload',
    device_path: devicePath,
    file_name: entry.name,
  })
  const t = created.transfer
  transfers.value.unshift(t)
  const fresh = await pollTransfer(t.id)
  if (fresh?.state !== 'done') {
    message.error(fresh?.error || '拉取失败')
    return null
  }
  return apiFetchBlob(`${transferPath(fresh)}/download`)
}

async function downloadEntry(entry) {
  if (transferBusy.value) {
    message.warning('已有传输进行中，请稍候')
    return
  }
  transferBusy.value = true
  try {
    const blob = await pullEntry(entry)
    if (blob) saveBlob(blob, entry.name)
  } catch (cause) {
    message.error(cause.message || '下载失败')
  } finally {
    transferBusy.value = false
  }
}

async function downloadChecked() {
  const entries = fileEntries.value.filter((e) => checkedNames.value.has(e.name))
  if (!entries.length || transferBusy.value) return
  transferBusy.value = true
  try {
    for (const entry of entries) {
      const blob = await pullEntry(entry)
      if (blob) saveBlob(blob, entry.name)
    }
    checkedNames.value = new Set()
    message.success('批量下载完成')
  } catch (cause) {
    message.error(cause.message || '批量下载失败')
  } finally {
    transferBusy.value = false
  }
}

function toggleCheck(entry) {
  const set = new Set(checkedNames.value)
  if (set.has(entry.name)) set.delete(entry.name)
  else set.add(entry.name)
  checkedNames.value = set
}

function pickUpload() {
  fileInput.value?.click()
}

async function onPickFile(event) {
  const list = event.target.files || []
  if (!list.length) return
  const file = list[0]
  event.target.value = ''
  if (transferBusy.value) {
    message.warning('已有传输进行中，请稍候')
    return
  }
  const devicePath = joinPath(filePath.value, file.name)
  if (isProtectedPath(devicePath)) {
    dialog.warning({
      title: '危险路径确认',
      content: `目标位于受保护路径（密钥/配置/系统模块），覆盖将影响设备运行。确定上传到 ${devicePath} 吗？`,
      positiveText: '确认上传',
      negativeText: '关闭',
      onPositiveClick: () => startUpload(file, devicePath, true),
    })
    return
  }
  startUpload(file, devicePath, false)
}

async function startUpload(file, devicePath, confirmed) {
  transferBusy.value = true
  let t = null
  try {
    const created = await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/transfers`, {
      direction: 'download',
      device_path: devicePath,
      file_name: file.name,
      confirmed,
    })
    t = created.transfer
    transfers.value.unshift(t)
    const CHUNK = 16 * 1024 * 1024
    const arr = await file.arrayBuffer()
    let offset = 0
    while (offset < arr.byteLength) {
      const chunk = arr.slice(offset, Math.min(offset + CHUNK, arr.byteLength))
      await apiPutRaw(`${transferPath(t)}/staging?offset=${offset}`, chunk)
      offset += chunk.byteLength
    }
    await apiPost(`${transferPath(t)}/stage/complete`, {})
    const fresh = await pollTransfer(t.id)
    if (fresh?.state === 'done') message.success(`已上传到 ${devicePath}`)
    else if (fresh?.state === 'failed') message.error(fresh.error || '上传失败')
  } catch (cause) {
    message.error(cause.message || '上传失败')
  } finally {
    transferBusy.value = false
  }
}

function confirmClearFinished() {
  const count = finishedTransferCount.value
  if (!count || transferClearing.value) return
  dialog.warning({
    title: '清空已结束任务',
    content: `将清空 ${count} 条已完成 / 失败 / 已取消的文件任务及其暂存文件，进行中的任务不受影响。此操作不可恢复。`,
    positiveText: '确认清空',
    negativeText: '取消',
    onPositiveClick: async () => {
      transferClearing.value = true
      try {
        const res = await apiPost(
          `/api/devices/${encodeURIComponent(deviceId.value)}/transfers/clear-finished`,
          { confirmed: true }
        )
        await loadTransfers()
        message.success(`已清空 ${res.cleared ?? count} 条已结束任务`)
      } catch (cause) {
        message.error(cause.message || '清空失败')
      } finally {
        transferClearing.value = false
      }
    },
  })
}

function cancelTransfer(t) {
  dialog.warning({
    title: '取消传输',
    content: `确定取消「${t.file_name || t.device_path}」吗？已传输的分片将被清理。`,
    positiveText: '确认取消',
    negativeText: '关闭',
    onPositiveClick: async () => {
      try {
        await apiPost(`${transferPath(t)}/cancel`, { confirmed: true })
        await loadTransfers()
        message.success('已取消传输')
      } catch (cause) {
        message.error(cause.message || '取消失败')
      }
    },
  })
}

async function openPreview(entry) {
  previewEntry.value = entry
  previewShow.value = true
  previewLoading.value = true
  previewUrl.value = ''
  const blob = await pullEntry(entry)
  previewLoading.value = false
  if (blob) previewUrl.value = URL.createObjectURL(blob)
}

const IMAGE_EXT = ['jpg', 'jpeg', 'png', 'bmp', 'webp', 'gif']
const VIDEO_EXT = ['mp4', 'mov', 'mkv', 'avi']

function parseListing(msg) {
  const items = []
  let complete = false
  let error = ''
  for (const rawLine of String(msg || '').split('\n')) {
    const line = rawLine.trim()
    if (line === 'END') {
      complete = true
      continue
    }
    if (line.startsWith('ERR')) {
      error = line
      continue
    }
    const match = /^([DF])\s+(.*?)\s+(-?\d+)$/.exec(line)
    if (!match) continue
    const name = match[2]
    const dot = name.lastIndexOf('.')
    items.push({
      kind: match[1] === 'D' ? 'dir' : 'file',
      name,
      size: Math.max(0, Number(match[3]) || 0),
      ext: dot > 0 ? name.slice(dot + 1).toUpperCase() : '',
    })
  }
  items.sort((a, b) => {
    if (a.kind !== b.kind) return a.kind === 'dir' ? -1 : 1
    return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' })
  })
  return { items, complete, error, truncated: String(msg || '').length >= 11600 }
}
const fileParsed = computed(() => parseListing(fileSnap.value?.msg))
const fileEntries = computed(() =>
  fileParsed.value.items.map((entry) => {
    if (entry.kind === 'dir') return { ...entry, kind: 'dir' }
    if (IMAGE_EXT.includes(entry.ext.toLowerCase())) return { ...entry, kind: 'image' }
    if (VIDEO_EXT.includes(entry.ext.toLowerCase())) return { ...entry, kind: 'video' }
    return { ...entry, kind: 'file' }
  })
)
const fileTabs = computed(() => {
  const all = fileEntries.value.length
  const dirs = fileEntries.value.filter((item) => item.kind === 'dir').length
  const images = fileEntries.value.filter((item) => item.kind === 'image').length
  const videos = fileEntries.value.filter((item) => item.kind === 'video').length
  if (fileMode.value === 'album') {
    return [
      { value: 'all', label: `全部 ${all}` },
      { value: 'image', label: `图片 ${images}` },
      { value: 'video', label: `视频 ${videos}` },
      { value: 'dir', label: `文件夹 ${dirs}` },
    ]
  }
  return [
    { value: 'all', label: `全部 ${all}` },
    { value: 'dir', label: `文件夹 ${dirs}` },
    { value: 'file', label: `文件 ${all - dirs}` },
  ]
})
const filteredEntries = computed(() => {
  const query = fileQuery.value.trim().toLowerCase()
  return fileEntries.value.filter((entry) => {
    if (fileKind.value === 'dir' && entry.kind !== 'dir') return false
    if (fileKind.value === 'image' && entry.kind !== 'image') return false
    if (fileKind.value === 'video' && entry.kind !== 'video') return false
    if (fileKind.value === 'file' && entry.kind === 'dir') return false
    if (!query) return true
    return entry.name.toLowerCase().includes(query)
  })
})
const breadcrumbs = computed(() => {
  const parts = String(filePath.value || '/').split('/').filter(Boolean)
  const crumbs = [{ name: 'SD 卡根目录', path: '/' }]
  parts.forEach((part, index) => {
    crumbs.push({ name: part, path: `/${parts.slice(0, index + 1).join('/')}` })
  })
  return crumbs
})
function joinPath(base, name) {
  const clean = String(base || '/').replace(/\/+$/, '')
  return `${clean || ''}/${name}`
}

async function loadFileList(path, { silent = false } = {}) {
  const targetPath = path || '/'
  filePath.value = targetPath
  fileQuery.value = ''
  fileKind.value = 'all'
  fileAction.value = ''
  selectedEntry.value = null
  checkedNames.value = new Set()
  const key = `files:${fileMode.value}:${targetPath}`
  const cached = readSnapshot(key)
  fileSnap.value = cached || null
  if (!online.value) {
    fileError.value = '设备当前离线，无法读取实时目录。'
    fileLoading.value = false
    return
  }
  fileLoading.value = true
  fileError.value = ''
  fileNotice.value = null
  try {
    const action = fileMode.value === 'album' ? 'album_list' : 'fs_list'
    const task = await runTask(action, { path: targetPath }, { timeout: 14000, key })
    if (task?.state === 'done') {
      fileSnap.value = { msg: task.result_msg, updated_at: task.updated_at, id: task.id, state: task.state }
      const parsed = parseListing(task.result_msg)
      if (parsed.error) fileError.value = `无法打开目录：${parsed.error}`
    } else if (task?.state === 'failed') {
      fileError.value = task.result_msg || '读取目录失败'
    } else {
      fileError.value = '设备暂未响应，请稍后点击刷新。'
    }
  } catch (cause) {
    if (!silent) fileError.value = cause.message || '读取目录失败'
  } finally {
    fileLoading.value = false
  }
}

function goParent() {
  if (filePath.value === '/') return
  const parts = filePath.value.split('/').filter(Boolean)
  parts.pop()
  loadFileList(parts.length ? `/${parts.join('/')}` : '/')
}
function enterEntry(entry) {
  if (entry.kind !== 'dir') return
  loadFileList(joinPath(filePath.value, entry.name))
}
function selectEntry(entry) {
  selectedEntry.value = selectedEntry.value?.name === entry.name ? null : entry
}

function startMkdir() {
  fileAction.value = 'mkdir'
  fileActionTarget.value = null
  fileActionValue.value = ''
  fileNotice.value = null
}
function startRename(entry) {
  fileAction.value = 'rename'
  fileActionTarget.value = entry
  fileActionValue.value = entry.name
  fileNotice.value = null
}
function cancelFileAction() {
  fileAction.value = ''
  fileActionTarget.value = null
  fileActionValue.value = ''
}

function validateName(name) {
  if (!name) {
    message.warning('请输入名称')
    return false
  }
  if (name.includes('/') || /\s/.test(name)) {
    message.warning('名称不能包含斜杠或空格')
    return false
  }
  return true
}

async function submitFileAction() {
  const name = fileActionValue.value.trim()
  if (!validateName(name)) return
  if (fileActionBusy.value) return
  if (fileAction.value === 'mkdir') {
    const target = joinPath(filePath.value, name)
    fileActionBusy.value = true
    try {
      const task = await runTask('fs_mkdir', { path: target }, { timeout: 12000 })
      const ok = task?.state === 'done' && /rc=0x0+\b/.test(task.result_msg || '')
      if (ok) {
        cancelFileAction()
        await loadFileList(filePath.value)
        fileNotice.value = { type: 'ok', text: `已创建文件夹 ${name}` }
      } else {
        fileNotice.value = { type: 'warn', text: task?.result_msg || '新建文件夹失败' }
      }
    } catch (cause) {
      fileNotice.value = { type: 'warn', text: cause.message || '新建文件夹失败' }
    } finally {
      fileActionBusy.value = false
    }
    return
  }
  if (fileAction.value === 'rename' && fileActionTarget.value) {
    const source = joinPath(filePath.value, fileActionTarget.value.name)
    const target = joinPath(filePath.value, name)
    if (source === target) {
      cancelFileAction()
      return
    }
    fileActionBusy.value = true
    try {
      const task = await runTask('fs_move', { source, target }, { timeout: 12000 })
      const ok = task?.state === 'done' && /rc=0x0+\b/.test(task.result_msg || '')
      if (ok) {
        cancelFileAction()
        await loadFileList(filePath.value)
        fileNotice.value = { type: 'ok', text: `已重命名为 ${name}` }
      } else {
        fileNotice.value = { type: 'warn', text: task?.result_msg || '重命名失败' }
      }
    } catch (cause) {
      fileNotice.value = { type: 'warn', text: cause.message || '重命名失败' }
    } finally {
      fileActionBusy.value = false
    }
  }
}

function confirmDelete(entry) {
  const fullPath = joinPath(filePath.value, entry.name)
  dialog.warning({
    title: '删除文件',
    content: `确定从 SD 卡删除 ${fullPath} 吗？删除后不可恢复。`,
    positiveText: '确认删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const task = await runTask('fs_delete', { path: fullPath }, { confirmed: true, timeout: 12000 })
        const ok = task?.state === 'done' && /rc=0x0+\b/.test(task.result_msg || '')
        if (ok) {
          await loadFileList(filePath.value)
          fileNotice.value = { type: 'ok', text: `已删除 ${entry.name}` }
        } else {
          fileNotice.value = { type: 'warn', text: task?.result_msg || '删除失败' }
        }
      } catch (cause) {
        fileNotice.value = { type: 'warn', text: cause.message || '删除失败' }
      }
    },
  })
}

async function openFileBrowser(mode) {
  fileMode.value = mode
  // 相册根优先用媒体同步状态接口透出的探测命中根；打开相册时静默拉一次状态（已有缓存则复用）。
  if (mode === 'album' && !mediaStatus.value?.album_root && deviceId.value) {
    try {
      const st = await apiGet(`/api/devices/${encodeURIComponent(deviceId.value)}/media-sync`)
      if (st) mediaStatus.value = { ...mediaStatus.value, ...st }
    } catch { /* 拉取失败则回落默认根 */ }
  }
  const albumRoot =
    mediaStatus.value?.album_root || (mediaStatus.value?.album_roots || [])[0] || '/Nintendo/Album'
  filePath.value = mode === 'album' ? albumRoot : '/switch'
  fileNotice.value = null
  fileError.value = ''
  fileShow.value = true
  loadFileList(filePath.value)
  loadTransfers()
}

// ---------- 安装 NSP ----------
const installShow = ref(false)
const installBusy = ref(false)
const installError = ref('')
const installTask = ref(null)
const installForm = reactive({ url: '', title: '', title_id: '' })

function installStateLabel(state) {
  if (state === 'done') return '安装完成'
  if (state === 'failed') return '安装失败'
  if (state === 'downloading') return '正在下载…'
  if (state === 'installing') return '正在安装…'
  return '等待 Switch 执行…'
}

async function submitInstall() {
  if (installBusy.value) return
  installError.value = ''
  const url = installForm.url.trim()
  if (!/^https?:\/\//i.test(url)) {
    installError.value = '请填写合法的 http/https NSP 直链。'
    return
  }
  const titleId = installForm.title_id.trim().toLowerCase()
  if (titleId && !/^[0-9a-f]{16}$/.test(titleId)) {
    installError.value = 'TitleID 须为 16 位十六进制字符。'
    return
  }
  installBusy.value = true
  installTask.value = null
  try {
    const task = await runTask(
      'install',
      {},
      {
        timeout: 120000,
        extra: { nsp_url: url, title: installForm.title.trim(), title_id: titleId },
        onTask: (current) => {
          installTask.value = current
        },
      }
    )
    installTask.value = task
    if (task?.state === 'done') message.success('NSP 已安装到 Switch')
    else if (task?.state === 'failed') message.error('安装失败，请查看回传信息')
    else message.warning('任务已下发，Switch 将在后台继续执行')
  } catch (cause) {
    installError.value = cause.message || '下发安装任务失败'
  } finally {
    installBusy.value = false
  }
}

// ---------- 合集安装 ----------
const bundlesShow = ref(false)
const bundleList = ref([])
const bundleLoading = ref(false)
const bundlePreviewing = ref(false)
const bundleCreating = ref(false)
const bundleError = ref('')
const bundlePlan = ref(null)
const bundleForm = reactive({ magnet: '', title: '', title_id: '' })

const bundleBusy = computed(() => bundlePreviewing.value || bundleCreating.value)

function itemTypeLabel(type) {
  if (type === 'base') return '本体'
  if (type === 'patch') return '补丁'
  if (type === 'dlc') return 'DLC'
  return '未知'
}
function itemTypeTagType(type) {
  if (type === 'base') return 'success'
  if (type === 'patch') return 'info'
  if (type === 'dlc') return 'warning'
  return 'default'
}
function bundleStateLabel(state) {
  if (state === 'queued') return '排队中'
  if (state === 'installing') return '安装中'
  if (state === 'done') return '全部完成'
  if (state === 'failed') return '存在失败项'
  if (state === 'canceled') return '已取消'
  return state
}
function bundleTagType(state) {
  if (state === 'done') return 'success'
  if (state === 'failed') return 'error'
  if (state === 'canceled') return 'default'
  if (state === 'installing') return 'info'
  return 'warning'
}
function bundleItemLabel(state) {
  if (state === 'planned') return '计划安装'
  if (state === 'needs_review') return '待复核'
  if (state === 'skipped') return '已装跳过'
  if (state === 'conflict') return '元数据冲突'
  if (state === 'installing') return '安装中'
  if (state === 'done') return '完成'
  if (state === 'failed') return '失败'
  if (state === 'canceled') return '已取消'
  return state
}
function bundleItemTagType(state) {
  if (state === 'done') return 'success'
  if (state === 'failed') return 'error'
  if (state === 'skipped' || state === 'conflict') return 'default'
  if (state === 'installing') return 'info'
  if (state === 'needs_review') return 'warning'
  return 'warning'
}
function bundleDoneCount(bundle) {
  return (bundle.items || []).filter((item) => item.state === 'done').length
}
function bundleFailedCount(bundle) {
  return (bundle.items || []).filter((item) => item.state === 'failed').length
}

async function loadBundles() {
  bundleLoading.value = true
  bundleError.value = ''
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId.value)}/bundles`)
    bundleList.value = data.items || []
  } catch (cause) {
    bundleError.value = cause.message || '加载合集记录失败'
  } finally {
    bundleLoading.value = false
  }
}

async function previewBundle() {
  if (bundlePreviewing.value) return
  bundleError.value = ''
  const magnet = bundleForm.magnet.trim()
  if (!magnet.toLowerCase().startsWith('magnet:?')) {
    bundleError.value = '请填写合法的 magnet 磁力链接。'
    return
  }
  const titleId = bundleForm.title_id.trim().toLowerCase()
  if (titleId && !/^[0-9a-f]{16}$/.test(titleId)) {
    bundleError.value = 'TitleID 须为 16 位十六进制字符。'
    return
  }
  bundlePreviewing.value = true
  try {
    const data = await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/bundles/preview`, {
      magnet,
      title: bundleForm.title.trim(),
      title_id: titleId,
    })
    bundlePlan.value = data.plan || null
  } catch (cause) {
    bundleError.value = cause.message || '解析合集失败'
    bundlePlan.value = null
  } finally {
    bundlePreviewing.value = false
  }
}

async function submitBundleCreate() {
  if (bundleCreating.value || !bundlePlan.value) return
  bundleError.value = ''
  const magnet = bundleForm.magnet.trim()
  const titleId = bundleForm.title_id.trim().toLowerCase()
  const plan = bundlePlan.value
  dialog.warning({
    title: '确认创建合集安装？',
    content: `将按计划安装 ${plan.items.length} 项（本体 → 补丁 → DLC）；已装项自动跳过，单项失败不影响其他项。设备不会重启或关机。`,
    positiveText: '确认创建',
    negativeText: '取消',
    onPositiveClick: async () => {
      bundleCreating.value = true
      try {
        const data = await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/bundles`, {
          magnet,
          title: bundleForm.title.trim(),
          title_id: titleId,
        })
        message.success('合集任务已创建，开始逐项安装')
        bundlePlan.value = null
        await loadBundles()
        emit('updated')
        return data.bundle
      } catch (cause) {
        bundleError.value = cause.message || '创建合集失败'
      } finally {
        bundleCreating.value = false
      }
    },
  })
}

async function retryBundle(bundle, item = null) {
  if (bundleBusy.value) return
  bundleError.value = ''
  const label = item ? `单项「${item.file_name}」` : '合集内全部失败项'
  dialog.warning({
    title: '重试合集安装？',
    content: `将重试${label}；已完成的项不会重复安装。`,
    positiveText: '确认重试',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        if (item) {
          await apiPost(
            `/api/devices/${encodeURIComponent(deviceId.value)}/bundles/${bundle.id}/items/${item.id}/retry`,
            { confirmed: true }
          )
        } else {
          await apiPost(
            `/api/devices/${encodeURIComponent(deviceId.value)}/bundles/${bundle.id}/retry`,
            { confirmed: true }
          )
        }
        message.success('已重新提交失败项')
        await loadBundles()
        emit('updated')
      } catch (cause) {
        bundleError.value = cause.message || '重试失败'
      }
    },
  })
}

async function cancelBundle(bundle) {
  if (bundleBusy.value) return
  bundleError.value = ''
  dialog.warning({
    title: '取消合集安装？',
    content: `将取消合集 #${bundle.id} 中尚未开始的项；已在设备上执行的项会保留到回传终态。此操作不可恢复。`,
    positiveText: '确认取消',
    negativeText: '关闭',
    onPositiveClick: async () => {
      try {
        await apiPost(
          `/api/devices/${encodeURIComponent(deviceId.value)}/bundles/${bundle.id}/cancel`,
          { confirmed: true }
        )
        message.success('合集已取消')
        await loadBundles()
        emit('updated')
      } catch (cause) {
        bundleError.value = cause.message || '取消失败'
      }
    },
  })
}

async function reviewBundleItem(bundle, item, decision) {
  if (bundleBusy.value) return
  bundleError.value = ''
  const isApprove = decision === 'approve'
  dialog.warning({
    title: isApprove ? '放行该待复核项安装？' : '确认该条目设备已装？',
    content: isApprove
      ? `将解除合集 #${bundle.id} 项「${item.file_name}」的人工复核并进入安装计划；请确认设备上不存在同版本冲突。`
      : `将把合集 #${bundle.id} 项「${item.file_name}」标记为设备已装并跳过；若实际未装，后续需重新创建合集安装。`,
    positiveText: isApprove ? '确认放行' : '确认已装',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiPost(
          `/api/devices/${encodeURIComponent(deviceId.value)}/bundles/${bundle.id}/items/${item.id}/review`,
          { decision, confirmed: true }
        )
        message.success(isApprove ? '已放行，进入安装计划' : '已标记为设备已装')
        await loadBundles()
        emit('updated')
      } catch (cause) {
        bundleError.value = cause.message || '复核放行失败'
      }
    },
  })
}

// ---------- G3 素材同步（平台归档） ----------
const mediaShow = ref(false)
const mediaLoading = ref(false)
const mediaBusy = ref(false)
const mediaCleaning = ref(false)
const mediaError = ref('')
const mediaSubdir = ref('')
const mediaLimit = ref(50)
const mediaStatus = ref({
  state: 'idle',
  last_cursor: 0,
  last_sync_at: 0,
  total_bytes: 0,
  items: [],
  summary: {},
  progress: {},
})
const mediaItems = computed(() => mediaStatus.value.items || [])
const mediaProgress = computed(() => mediaStatus.value.progress || {})
const mediaPoll = ref(null)

const MEDIA_ACTIVE_STAGES = new Set(['enumerating', 'dispatching'])
const mediaRunning = computed(
  () => mediaStatus.value.state === 'running' || MEDIA_ACTIVE_STAGES.has(mediaProgress.value.stage)
)

const MEDIA_STATE_LABELS = {
  idle: '未同步',
  running: '同步中',
  done: '已完成',
  failed: '失败',
  cleared: '已清理',
}
const MEDIA_STAGE_LABELS = {
  idle: '未开始',
  enumerating: '枚举目录',
  dispatching: '拉取文件',
  done: '已完成',
  failed: '失败',
}
const mediaStageText = computed(
  () =>
    MEDIA_STAGE_LABELS[mediaProgress.value.stage] ||
    MEDIA_STATE_LABELS[mediaStatus.value.state] ||
    '处理中'
)
const MEDIA_ITEM_STATE_LABELS = {
  pending: '待同步',
  synced: '已归档',
  skipped: '已跳过',
  failed: '失败',
}
const MEDIA_SKIP_REASONS = {
  too_large: '超过单文件大小上限',
  budget_exceeded: '超过本轮总预算',
  file_limit: '超过单轮文件数上限',
}

const mediaStateText = computed(() => MEDIA_STATE_LABELS[mediaStatus.value.state] || mediaStatus.value.state)
function mediaItemStateText(state) {
  return MEDIA_ITEM_STATE_LABELS[state] || state
}
function mediaSkipReason(reason) {
  return MEDIA_SKIP_REASONS[reason] || reason
}

async function loadMediaSync() {
  if (!mediaShow.value) return
  mediaLoading.value = true
  mediaError.value = ''
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId.value)}/media-sync`)
    mediaStatus.value = data || mediaStatus.value
  } catch (cause) {
    mediaError.value = cause.message || '读取同步状态失败'
  } finally {
    mediaLoading.value = false
  }
}

async function runMediaSync() {
  if (mediaBusy.value || mediaRunning.value) return
  mediaBusy.value = true
  mediaError.value = ''
  try {
    const limit = Number(mediaLimit.value) || 50
    await apiPost(`/api/devices/${encodeURIComponent(deviceId.value)}/media-sync`, {
      subdir: (mediaSubdir.value || '').trim(),
      limit: Math.min(Math.max(1, Math.floor(limit)), 50),
    })
    await loadMediaSync()
    message.success('已发起增量同步，后台继续归档')
  } catch (cause) {
    mediaError.value = cause.message || '发起同步失败'
  } finally {
    mediaBusy.value = false
  }
}

function cleanMediaSync() {
  if (mediaCleaning.value || !mediaItems.length) return
  dialog.warning({
    title: '清理平台副本',
    content: `将删除平台归档中的 ${mediaItems.length} 条素材副本与清单；不会删除 Switch 设备上的原文件，此操作不可恢复。`,
    positiveText: '确认清理',
    negativeText: '取消',
    onPositiveClick: async () => {
      mediaCleaning.value = true
      try {
        const res = await apiPost(
          `/api/devices/${encodeURIComponent(deviceId.value)}/media-sync/cleanup`,
          { confirmed: true }
        )
        await loadMediaSync()
        message.success(`已清理 ${res.removed ?? mediaItems.length} 条平台副本`)
      } catch (cause) {
        mediaError.value = cause.message || '清理失败'
      } finally {
        mediaCleaning.value = false
      }
    },
  })
}

async function downloadMediaItem(item) {
  try {
    const blob = await apiFetchBlob(
      `/api/devices/${encodeURIComponent(deviceId.value)}/media-sync/items/${item.id}/download`
    )
    saveBlob(blob, item.file_name || `media-${item.id}`)
  } catch (cause) {
    message.error(cause.message || '下载失败')
  }
}

function stopMediaPoll() {
  if (mediaPoll.value) {
    clearInterval(mediaPoll.value)
    mediaPoll.value = null
  }
}

watch(mediaShow, (open) => {
  if (open) {
    loadMediaSync()
    stopMediaPoll()
    mediaPoll.value = setInterval(() => {
      if (!mediaShow.value) {
        stopMediaPoll()
        return
      }
      if (mediaRunning.value) {
        loadMediaSync()
      } else {
        stopMediaPoll()
      }
    }, 2000)
  } else {
    stopMediaPoll()
  }
})

onBeforeUnmount(stopMediaPoll)

// ---------- 系统控制 ----------
const systemShow = ref(false)
const sysBusy = ref('')
const sysConfirm = ref('')
const sysResult = ref(null)

async function executePowerAction(action) {
  if (sysBusy.value) return
  sysBusy.value = action
  try {
    const task = await runTask(action, {}, { confirmed: true, timeout: 6000 })
    const msg = task?.result_msg || ''
    sysResult.value = {
      type: action === 'reboot' ? 'warn' : 'warn',
      title: action === 'reboot' ? '重启指令已下发' : '关机指令已下发',
      msg: msg || 'Switch 将在约 1 分钟内离线并重新上线',
      updated_at: task?.updated_at,
    }
    sysConfirm.value = ''
    message.success(action === 'reboot' ? '重启指令已下发' : '关机指令已下发')
    emit('updated')
  } catch (cause) {
    sysResult.value = { type: 'warn', title: '指令下发失败', msg: cause.message || '未知错误', updated_at: Math.floor(Date.now() / 1000) }
  } finally {
    sysBusy.value = ''
  }
}

// ---------- 打开各工作台 ----------
function openTile(id) {
  if (id === 'status') {
    statusShow.value = true
    statusError.value = ''
    statusSnap.value = statusSnap.value || readSnapshot('status')
    loadStatus()
  } else if (id === 'apps') {
    appsShow.value = true
    appsError.value = ''
    appSnap.value = appSnap.value || readSnapshot('apps')
    refreshApps().catch(() => {})
    loadApps()
  } else if (id === 'album') {
    openFileBrowser('album')
  } else if (id === 'media') {
    mediaError.value = ''
    mediaShow.value = true
    loadMediaSync()
  } else if (id === 'files') {
    openFileBrowser('files')
  } else if (id === 'install') {
    installError.value = ''
    installTask.value = null
    installShow.value = true
  } else if (id === 'bundles') {
    bundleError.value = ''
    bundlesShow.value = true
    loadBundles()
  } else if (id === 'system') {
    sysConfirm.value = ''
    sysResult.value = null
    systemShow.value = true
  }
}
</script>

<style scoped>
.rc-panel {
  margin-top: 10px;
  padding: 12px 14px;
  border: 1px solid rgba(79, 140, 255, 0.16);
  border-radius: 14px;
  background:
    radial-gradient(600px 180px at 0% 0%, rgba(79, 140, 255, 0.12), transparent 65%),
    linear-gradient(180deg, rgba(24, 33, 45, 0.92), rgba(18, 24, 33, 0.9));
}
.rc-panel-head {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.rc-panel-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.rc-panel-sub {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12px;
}
.rc-live-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  border: 1px solid rgba(85, 209, 135, 0.28);
  background: rgba(85, 209, 135, 0.1);
  color: #8ce3b1;
  font-size: 11px;
  font-weight: 600;
}
.rc-live-chip i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #55d187;
  box-shadow: 0 0 0 3px rgba(85, 209, 135, 0.15);
}
.rc-live-chip.offline {
  border-color: rgba(143, 160, 179, 0.25);
  background: rgba(143, 160, 179, 0.08);
  color: var(--muted);
}
.rc-live-chip.offline i {
  background: #738294;
  box-shadow: none;
}
.rc-tile-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
  gap: 9px;
}
.rc-tile {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 10px;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.03);
  color: var(--text);
  text-align: left;
  cursor: pointer;
  transition: transform 0.16s ease, border-color 0.16s ease, background 0.16s ease, box-shadow 0.16s ease;
}
.rc-tile:hover {
  transform: translateY(-1px);
  border-color: color-mix(in srgb, var(--tile-color) 55%, transparent);
  background: var(--tile-soft);
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.18);
}
.rc-tile.offline .rc-tile-icon {
  opacity: 0.65;
}
.rc-tile.offline .rc-tile-text small {
  color: #8b98a8;
}
.rc-tile-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 34px;
  height: 34px;
  border-radius: 10px;
  color: var(--tile-color);
  background: var(--tile-soft);
  border: 1px solid color-mix(in srgb, var(--tile-color) 22%, transparent);
}
.rc-tile-icon svg {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.7;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.rc-tile-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}
.rc-tile-text strong {
  font-size: 13px;
  font-weight: 650;
}
.rc-tile-text small {
  overflow: hidden;
  color: var(--muted);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rc-tile-arrow {
  flex: none;
  width: 15px;
  height: 15px;
  color: #66778b;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

/* ---- 通用弹窗工作台 ---- */
.rc-modal {
  max-height: 72vh;
  overflow-y: auto;
  padding-right: 2px;
}
.rc-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.rc-toolbar-stack {
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
}
.rc-toolbar-info {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 24px;
}
.rc-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.rc-snapshot {
  color: var(--muted);
  font-size: 12px;
}
.rc-alert {
  margin-bottom: 12px;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid rgba(79, 140, 255, 0.22);
  background: rgba(79, 140, 255, 0.1);
  color: #bed5ff;
  font-size: 12px;
}
.rc-alert.warn {
  border-color: rgba(242, 201, 125, 0.26);
  background: rgba(242, 201, 125, 0.09);
  color: #f0d7a3;
}
.rc-alert.ok {
  border-color: rgba(85, 209, 135, 0.26);
  background: rgba(85, 209, 135, 0.09);
  color: #9de8bd;
}
.rc-seg {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(255, 255, 255, 0.03);
}
.rc-seg-btn {
  padding: 4px 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}
.rc-seg-btn.active {
  background: rgba(79, 140, 255, 0.18);
  color: #d9e6ff;
  font-weight: 600;
}
.rc-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 180px;
  padding: 24px;
  border-radius: 12px;
  border: 1px dashed rgba(255, 255, 255, 0.1);
  color: var(--muted);
  text-align: center;
  font-size: 12px;
}
.rc-empty strong {
  color: var(--text);
  font-size: 13px;
}
.rc-empty-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 42px;
  height: 42px;
  margin-bottom: 4px;
  border-radius: 50%;
  background: rgba(79, 140, 255, 0.1);
  color: #8fb7ff;
  font-size: 20px;
}
.rc-skeleton-line {
  width: 70%;
  height: 10px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.07);
  animation: rc-pulse 1.2s ease-in-out infinite;
}
.rc-skeleton-line.short {
  width: 40%;
}
@keyframes rc-pulse {
  50% { opacity: 0.45; }
}
.rc-details {
  margin-top: 14px;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
  padding-top: 10px;
  color: var(--muted);
  font-size: 12px;
}
.rc-details summary {
  cursor: pointer;
  user-select: none;
}
.rc-details pre,
.install-log,
.sys-result pre {
  margin: 8px 0 0;
  padding: 10px 12px;
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(7, 10, 14, 0.55);
  color: #a9c1db;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 180px;
  overflow: auto;
}
.rc-kv {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 12px;
  padding: 3px 0;
}
.rc-kv span:first-child {
  color: var(--muted);
}
.rc-kv code {
  font-size: 11px;
}

/* ---- 状态 ---- */
.status-hero {
  display: flex;
  gap: 20px;
  align-items: center;
  padding: 16px;
  margin-bottom: 12px;
  border-radius: 14px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: linear-gradient(135deg, rgba(79, 140, 255, 0.1), rgba(255, 255, 255, 0.02));
}
.battery-orb {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 108px;
  height: 108px;
  border-radius: 50%;
  padding: 5px;
}
.battery-orb-inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  border-radius: 50%;
  background: #151c26;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.05);
}
.battery-orb-inner strong {
  font-size: 24px;
  line-height: 1.1;
}
.battery-orb-inner span {
  margin-top: 4px;
  color: var(--muted);
  font-size: 11px;
}
.battery-orb.charging .battery-orb-inner strong {
  color: #7ae0a6;
}
.status-hero-main {
  flex: 1;
  min-width: 0;
}
.status-hero-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.status-hero-title strong {
  font-size: 16px;
}
.status-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
}
.status-metric {
  min-width: 0;
  padding: 8px 10px;
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.035);
  border: 1px solid rgba(255, 255, 255, 0.05);
}
.status-metric span {
  display: block;
  color: var(--muted);
  font-size: 11px;
  margin-bottom: 2px;
}
.status-metric strong {
  display: block;
  overflow: hidden;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ellipsis {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.status-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px;
}
.rc-card {
  padding: 12px;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(255, 255, 255, 0.025);
}
.rc-card-head {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-bottom: 9px;
}
.rc-card-head > div {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.rc-card-head strong {
  font-size: 12px;
}
.rc-card-head span {
  color: var(--muted);
  font-size: 11px;
}
.rc-card-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  font-size: 13px;
  flex: none;
}
.rc-card-icon.blue { background: rgba(79, 140, 255, 0.15); color: #86b4ff; }
.rc-card-icon.green { background: rgba(85, 209, 135, 0.14); color: #7ae0a6; }
.rc-card-icon.amber { background: rgba(242, 201, 125, 0.14); color: #f2ca7a; }
.rc-card-icon.violet { background: rgba(183, 155, 255, 0.14); color: #c2a9ff; }
.rc-progress {
  height: 7px;
  margin-bottom: 9px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.07);
  overflow: hidden;
}
.rc-progress-bar {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #3d7bf0, #7ad8ff);
  transition: width 0.3s ease;
}
.temp-row {
  display: flex;
  gap: 12px;
}
.temp-row > div {
  flex: 1;
  padding: 8px 10px;
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.03);
}
.temp-row strong {
  display: block;
  font-size: 16px;
}
.temp-row span {
  color: var(--muted);
  font-size: 11px;
}

/* ---- 应用 ---- */
.apps-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 8px;
  margin-bottom: 12px;
}
.apps-stat {
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(255, 255, 255, 0.03);
}
.apps-stat span {
  display: block;
  color: var(--muted);
  font-size: 11px;
}
.apps-stat strong {
  font-size: 18px;
  font-variant-numeric: tabular-nums;
}
.apps-controls {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.app-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.app-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 10px;
  border-radius: 10px;
  border: 1px solid rgba(255, 255, 255, 0.055);
  background: rgba(255, 255, 255, 0.025);
  transition: border-color 0.15s ease, background 0.15s ease;
}
.app-row:hover {
  border-color: rgba(79, 140, 255, 0.28);
  background: rgba(79, 140, 255, 0.055);
}
.app-cover {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 48px;
  height: 48px;
  border-radius: 10px;
  overflow: hidden;
  background: rgba(79, 140, 255, 0.13);
  border: 1px solid rgba(79, 140, 255, 0.22);
}
.app-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.app-cover-fallback {
  color: #9fc3ff;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.3px;
}
.app-cover.nand {
  background: rgba(111, 214, 164, 0.11);
  border-color: rgba(111, 214, 164, 0.22);
}
.app-cover.nand .app-cover-fallback {
  color: #8fe2b8;
}
.app-main {
  flex: 1;
  min-width: 0;
}
.app-title-line {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.app-title-line strong {
  overflow: hidden;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.app-version {
  color: var(--muted);
  font-size: 11px;
}
.app-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 3px;
  color: var(--muted);
  font-size: 11px;
}
.app-pill {
  padding: 1px 6px;
  border-radius: 5px;
  background: rgba(79, 140, 255, 0.13);
  color: #9fc3ff;
  font-size: 10px;
}
.app-pill.nand {
  background: rgba(111, 214, 164, 0.11);
  color: #8fe2b8;
}
.app-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.app-tid {
  margin-top: 2px;
  color: var(--muted);
  font-size: 10px;
}
.app-hint {
  margin-top: 2px;
  color: var(--muted);
  font-size: 10px;
  line-height: 1.4;
}
.app-size {
  margin-left: auto;
  font-variant-numeric: tabular-nums;
}
.app-pill.muted {
  background: rgba(255, 255, 255, 0.08);
  color: var(--muted);
}
.apps-action-msg {
  margin: 6px 0 0;
  padding: 6px 8px;
  border-radius: 8px;
  background: rgba(0, 0, 0, 0.22);
  color: inherit;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 10px;
  white-space: pre-wrap;
  word-break: break-all;
}
.rc-alert.error {
  border-color: rgba(240, 113, 113, 0.28);
  background: rgba(240, 113, 113, 0.1);
  color: #f2a3a3;
}

/* ---- 文件浏览器 ---- */
.fm-path-row,
.fm-filter-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.fm-crumbs {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: 1;
  min-width: 0;
  overflow-x: auto;
  padding: 4px 8px;
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(0, 0, 0, 0.18);
  scrollbar-width: thin;
}
.fm-crumb {
  flex: none;
  padding: 2px 5px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}
.fm-crumb:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.06);
}
.fm-crumb.current {
  color: #d9e6ff;
  font-weight: 600;
}
.fm-crumb-sep {
  color: #4e5f73;
  font-size: 11px;
}
.fm-action-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  padding: 10px 12px;
  border-radius: 11px;
  border: 1px solid rgba(79, 140, 255, 0.25);
  background: rgba(79, 140, 255, 0.08);
}
.fm-action-label {
  display: flex;
  flex-direction: column;
  gap: 1px;
  font-size: 12px;
  font-weight: 600;
}
.fm-action-label .muted {
  max-width: 240px;
  overflow: hidden;
  font-size: 10px;
  font-weight: 400;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.album-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 10px;
}
.album-card {
  position: relative;
  overflow: hidden;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.025);
  cursor: pointer;
  transition: border-color 0.15s ease, transform 0.15s ease;
}
.album-card:hover {
  border-color: rgba(79, 140, 255, 0.38);
  transform: translateY(-1px);
}
.album-card.selected {
  border-color: rgba(79, 140, 255, 0.7);
  box-shadow: 0 0 0 2px rgba(79, 140, 255, 0.14);
}
.album-thumb {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 92px;
  background: linear-gradient(135deg, rgba(79, 140, 255, 0.16), rgba(183, 155, 255, 0.08));
  color: #bcd4ff;
  font-size: 14px;
  font-weight: 700;
}
.album-thumb.folder { background: linear-gradient(135deg, rgba(240, 191, 106, 0.16), rgba(255, 255, 255, 0.03)); color: #f0ca85; font-size: 26px; }
.album-thumb.video { background: linear-gradient(135deg, rgba(255, 141, 158, 0.16), rgba(255, 255, 255, 0.03)); color: #ffa9b6; }
.album-thumb small {
  color: rgba(255, 255, 255, 0.6);
  font-size: 10px;
  font-weight: 400;
}
.album-card-body {
  padding: 8px 10px 10px;
}
.album-card-body strong {
  display: block;
  overflow: hidden;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.album-card-meta {
  margin-top: 2px;
  color: var(--muted);
  font-size: 10px;
}
.album-card-actions {
  position: absolute;
  top: 6px;
  right: 6px;
  display: flex;
  gap: 4px;
  opacity: 0;
  transition: opacity 0.15s ease;
}
.album-card:hover .album-card-actions,
.album-card.selected .album-card-actions {
  opacity: 1;
}
.album-card-actions button {
  width: 23px;
  height: 23px;
  padding: 0;
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 6px;
  background: rgba(10, 14, 20, 0.78);
  color: #d7e2ee;
  font-size: 11px;
  cursor: pointer;
}
.album-card-actions button:hover {
  border-color: rgba(79, 140, 255, 0.7);
  color: #fff;
}
.album-card-actions button.danger:hover {
  border-color: rgba(255, 140, 140, 0.7);
  color: #ffb3b3;
}
.fm-file-input {
  display: none;
}
.album-check {
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 5px;
  background: rgba(10, 14, 20, 0.78);
  border: 1px solid rgba(255, 255, 255, 0.2);
  cursor: pointer;
}
.album-check input {
  accent-color: #4f8cff;
  margin: 0;
  cursor: pointer;
}

/* ---- D1 文件传输任务面板（限高滚动 + 清空已结束） ---- */
.transfer-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 4px 0 10px;
  padding: 10px 12px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.025);
}
.transfer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.transfer-head-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.transfer-head-title strong {
  font-size: 12px;
  font-weight: 600;
}
.transfer-chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  color: var(--muted);
  font-size: 11px;
  line-height: 18px;
  white-space: nowrap;
}
.transfer-chip.active {
  border-color: rgba(79, 140, 255, 0.45);
  background: rgba(79, 140, 255, 0.12);
  color: #8fb8ff;
}
.transfer-clear-btn {
  flex: none;
  border: 1px solid rgba(255, 140, 140, 0.32);
  border-radius: 7px;
  background: rgba(255, 140, 140, 0.06);
  color: #ffb3b3;
  font-size: 11px;
  padding: 4px 10px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease, color 0.15s ease;
}
.transfer-clear-btn:hover:not(:disabled) {
  border-color: rgba(255, 140, 140, 0.7);
  background: rgba(255, 140, 140, 0.16);
  color: #fff;
}
.transfer-clear-btn:disabled {
  opacity: 0.38;
  cursor: not-allowed;
}
.transfer-scroll {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 216px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 4px;
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.18) transparent;
}
.transfer-scroll::-webkit-scrollbar {
  width: 6px;
}
.transfer-scroll::-webkit-scrollbar-thumb {
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.18);
}
.transfer-scroll::-webkit-scrollbar-track {
  background: transparent;
}
.transfer-item {
  flex: none;
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.03);
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 5px 10px;
}
.transfer-item.done {
  border-color: rgba(111, 214, 164, 0.3);
}
.transfer-item.failed,
.transfer-item.canceled {
  border-color: rgba(255, 140, 140, 0.28);
}
.transfer-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.transfer-main strong {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.transfer-state {
  flex: none;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  background: rgba(255, 255, 255, 0.04);
  color: var(--muted);
  font-size: 11px;
  line-height: 17px;
  white-space: nowrap;
}
.transfer-state.queued,
.transfer-state.downloading,
.transfer-state.uploading {
  border-color: rgba(79, 140, 255, 0.4);
  background: rgba(79, 140, 255, 0.1);
  color: #8fb8ff;
}
.transfer-state.done {
  border-color: rgba(111, 214, 164, 0.4);
  background: rgba(111, 214, 164, 0.1);
  color: #7fdcae;
}
.transfer-state.failed,
.transfer-state.canceled {
  border-color: rgba(255, 140, 140, 0.35);
  background: rgba(255, 140, 140, 0.08);
  color: #ffb3b3;
}
.transfer-dir {
  flex: none;
  color: var(--muted);
  font-size: 10px;
  white-space: nowrap;
}
.transfer-progress {
  grid-column: 1 / -1;
  height: 5px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.08);
  overflow: hidden;
}
.transfer-bar {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #4f8cff, #6fd6a4);
  transition: width 0.25s ease;
}
.transfer-item.failed .transfer-bar,
.transfer-item.canceled .transfer-bar {
  background: rgba(255, 140, 140, 0.7);
}
.transfer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.transfer-size {
  font-size: 11px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.transfer-actions button {
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 6px;
  background: rgba(10, 14, 20, 0.78);
  color: #d7e2ee;
  font-size: 11px;
  padding: 3px 8px;
  cursor: pointer;
}
.transfer-actions button.danger:hover {
  border-color: rgba(255, 140, 140, 0.7);
  color: #ffb3b3;
}
.transfer-error {
  grid-column: 1 / -1;
  font-size: 11px;
  color: #ffb3b3;
  overflow-wrap: anywhere;
}

/* ---- G3 素材同步清单 ---- */
.media-param {
  max-width: 260px;
}
.media-param:nth-child(2) {
  max-width: 120px;
}
.media-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.media-item {
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.03);
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 4px 10px;
}
.media-item.synced {
  border-color: rgba(111, 214, 164, 0.3);
}
.media-item.failed {
  border-color: rgba(255, 140, 140, 0.28);
}
.media-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.media-main strong {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.media-main .muted {
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.media-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
}
.media-state {
  flex: none;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  background: rgba(255, 255, 255, 0.04);
  font-size: 11px;
  line-height: 17px;
}
.media-state.synced {
  border-color: rgba(111, 214, 164, 0.4);
  background: rgba(111, 214, 164, 0.1);
  color: #7fdcae;
}
.media-state.pending {
  border-color: rgba(79, 140, 255, 0.4);
  background: rgba(79, 140, 255, 0.1);
  color: #8fb8ff;
}
.media-state.failed {
  border-color: rgba(255, 140, 140, 0.35);
  background: rgba(255, 140, 140, 0.08);
  color: #ffb3b3;
}
.media-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.media-actions button {
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 6px;
  background: rgba(10, 14, 20, 0.78);
  color: #d7e2ee;
  font-size: 11px;
  padding: 3px 8px;
  cursor: pointer;
}
.media-error {
  grid-column: 1 / -1;
  font-size: 11px;
  color: #ffb3b3;
  overflow-wrap: anywhere;
}
.media-progress {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid rgba(79, 140, 255, 0.22);
  background: rgba(79, 140, 255, 0.08);
}
.media-progress-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.media-stage {
  font-size: 13px;
  font-weight: 600;
  color: #d9e6ff;
}
.media-progress-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  font-size: 12px;
  color: var(--muted);
}
.media-progress-grid b {
  color: var(--text);
  font-weight: 600;
}
.media-progress-subdir {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.media-retry {
  margin-top: 6px;
}

/* ---- 相册大图预览 ---- */
.preview-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}
.preview-img {
  max-width: 100%;
  max-height: 64vh;
  border-radius: 12px;
  object-fit: contain;
  background: rgba(0, 0, 0, 0.35);
}
.preview-actions {
  display: flex;
  gap: 10px;
}
.fm-list {
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  overflow: hidden;
}
.fm-list-head,
.fm-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 80px 90px 140px;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
}
.fm-list-head {
  background: rgba(255, 255, 255, 0.035);
  color: var(--muted);
  font-size: 11px;
}
.fm-row {
  border-top: 1px solid rgba(255, 255, 255, 0.045);
  font-size: 12px;
  cursor: pointer;
}
.fm-row:hover {
  background: rgba(79, 140, 255, 0.055);
}
.fm-row.selected {
  background: rgba(79, 140, 255, 0.09);
}
.fm-name {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}
.fm-name span:last-child {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.fm-entry-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: rgba(79, 140, 255, 0.12);
  color: #9fc3ff;
  font-size: 10px;
  font-weight: 700;
}
.fm-entry-icon.folder {
  background: rgba(240, 191, 106, 0.13);
  color: #f0ca85;
  font-size: 15px;
}
.fm-entry-icon.video {
  background: rgba(255, 141, 158, 0.14);
  color: #ffa9b6;
}
.fm-type,
.fm-size {
  color: var(--muted);
  font-size: 11px;
}
.fm-row-actions {
  display: flex;
  justify-content: flex-end;
  gap: 2px;
}
.fm-selection {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid rgba(79, 140, 255, 0.24);
  background: rgba(79, 140, 255, 0.07);
}
.fm-selection > div:first-child {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
  font-size: 12px;
}
.fm-selection strong {
  max-width: 300px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.fm-selection code {
  color: #a9c1db;
  font-size: 11px;
  word-break: break-all;
}
.fm-selection-actions {
  display: flex;
  gap: 6px;
}
.fm-foot {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 10px;
  color: var(--muted);
  font-size: 11px;
}
.warn-text {
  color: #f0d7a3;
}

/* ---- 安装 ---- */
.install-intro {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  margin-bottom: 14px;
  padding: 12px;
  border-radius: 12px;
  border: 1px solid rgba(255, 159, 122, 0.2);
  background: rgba(255, 159, 122, 0.07);
}
.install-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: rgba(255, 159, 122, 0.15);
  color: #ffb28f;
  font-size: 18px;
}
.install-intro strong {
  font-size: 13px;
}
.install-intro p {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 12px;
}
.rc-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.rc-form label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12px;
}
.rc-form label > span {
  color: var(--muted);
  font-size: 11px;
}
.rc-form em {
  color: #ff9d9d;
  font-style: normal;
}
.rc-form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.install-status {
  margin-top: 12px;
  padding: 12px;
  border-radius: 11px;
  border: 1px solid rgba(79, 140, 255, 0.22);
  background: rgba(79, 140, 255, 0.07);
}
.install-status-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.install-status-head strong {
  font-size: 12px;
}
.install-status-head .muted {
  font-size: 11px;
}
.bundle-plan,
.bundle-record {
  margin-top: 10px;
}
.bundle-record {
  padding: 10px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
}
.bundle-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 6px 0;
  font-size: 12px;
}
.bundle-item-name {
  flex: 1 1 220px;
  min-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.bundle-record-actions {
  margin-left: auto;
  display: inline-flex;
  gap: 6px;
}
.bundle-timeline {
  margin-top: 6px;
  padding-left: 12px;
  border-left: 1px solid rgba(255, 255, 255, 0.1);
}
.bundle-timeline-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 3px 0;
  font-size: 11px;
}
.install-spinner {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid rgba(79, 140, 255, 0.25);
  border-top-color: #7aa9ff;
  animation: rc-spin 0.8s linear infinite;
}
@keyframes rc-spin {
  to { transform: rotate(360deg); }
}
.install-progress {
  height: 4px;
  margin-top: 9px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.07);
  overflow: hidden;
}
.install-progress i {
  display: block;
  width: 38%;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, #6fa4ff, transparent);
  animation: rc-indeterminate 1.3s ease-in-out infinite;
}
@keyframes rc-indeterminate {
  from { transform: translateX(-120%); }
  to { transform: translateX(360%); }
}
.rc-modal-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 16px;
}
.rc-modal-foot .muted {
  font-size: 12px;
}

/* ---- 系统控制 ---- */
.sys-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 8px;
  margin-bottom: 12px;
}
.sys-summary-item {
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(255, 255, 255, 0.03);
}
.sys-summary-item span {
  display: block;
  color: var(--muted);
  font-size: 11px;
}
.sys-summary-item strong {
  font-size: 13px;
}
.ok-text { color: #7ae0a6; }
.sys-action-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
}
.sys-action-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 13px;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.025);
}
.sys-action-card.blue { border-color: rgba(79, 140, 255, 0.22); }
.sys-action-card.amber { border-color: rgba(242, 201, 125, 0.22); }
.sys-action-card.red { border-color: rgba(255, 140, 140, 0.2); }
.sys-action-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.06);
  color: #c6d8f0;
  font-size: 14px;
}
.sys-action-card.amber .sys-action-icon { background: rgba(242, 201, 125, 0.13); color: #f2ca7a; }
.sys-action-card.red .sys-action-icon { background: rgba(255, 140, 140, 0.13); color: #ffa3a3; }
.sys-action-card strong {
  font-size: 13px;
}
.sys-action-card p {
  min-height: 32px;
  margin: 0 0 4px;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
}
.sys-confirm {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 12px;
  padding: 12px 14px;
  border-radius: 11px;
  border: 1px solid rgba(242, 201, 125, 0.3);
  background: rgba(242, 201, 125, 0.08);
}
.sys-confirm strong {
  font-size: 13px;
}
.sys-confirm p {
  margin: 3px 0 0;
  color: #d8c9a6;
  font-size: 12px;
}
.sys-confirm-actions {
  display: flex;
  gap: 6px;
}
.sys-result {
  margin-top: 12px;
  padding: 12px;
  border-radius: 11px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(255, 255, 255, 0.03);
}
.sys-result.ok {
  border-color: rgba(85, 209, 135, 0.25);
  background: rgba(85, 209, 135, 0.07);
}
.sys-result.warn {
  border-color: rgba(242, 201, 125, 0.25);
  background: rgba(242, 201, 125, 0.07);
}
.sys-result-title {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 12px;
}
.sys-result pre {
  max-height: 130px;
}

@media (max-width: 720px) {
  .status-hero {
    flex-direction: column;
    align-items: flex-start;
  }
  .rc-form-row {
    grid-template-columns: 1fr;
  }
  .fm-list-head {
    display: none;
  }
  .fm-row {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .fm-row .fm-type,
  .fm-row .fm-size {
    display: none;
  }
  .app-actions :deep(.n-button:first-child) {
    display: none;
  }
}
</style>