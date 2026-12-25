<template>
  <div id="app">
    <el-container style="height: 100vh">
      <!-- Sidebar -->
      <div
        class="sidebar"
        :class="{ collapsed: isCollapsed, resizing: isResizing }"
        :style="{ width: currentWidth + 'px' }"
      >
        <div class="sidebar-header" :title="isCollapsed ? 'HolmFolio' : undefined">
          <div class="logo-mark" aria-hidden="true">
            <el-icon><TrendCharts /></el-icon>
          </div>
          <span v-show="!isCollapsed" class="logo-text">HolmFolio</span>
        </div>

        <PortfolioSelector :collapsed="isCollapsed" />

        <el-menu
          :default-active="$route.path"
          :collapse="isCollapsed"
          :collapse-transition="false"
          mode="vertical"
          router
          class="sidebar-menu"
        >
          <el-menu-item index="/portfolios">
            <el-icon><Wallet /></el-icon>
            <span>Overview</span>
          </el-menu-item>
          <el-menu-item index="/">
            <el-icon><HomeFilled /></el-icon>
            <span>Dashboard</span>
          </el-menu-item>
          <el-menu-item index="/analytics">
            <el-icon><DataAnalysis /></el-icon>
            <span>Analytics</span>
          </el-menu-item>
          <el-menu-item index="/portfolio">
            <el-icon><TrendCharts /></el-icon>
            <span>Portfolio</span>
          </el-menu-item>
          <el-menu-item index="/financial">
            <el-icon><Coin /></el-icon>
            <span>Financial</span>
          </el-menu-item>
          <el-menu-item index="/gold">
            <el-icon><GoldMedal /></el-icon>
            <span>Gold</span>
          </el-menu-item>
          <el-menu-item index="/transactions">
            <el-icon><List /></el-icon>
            <span>Transactions</span>
          </el-menu-item>
          <el-menu-item index="/assets">
            <el-icon><Goods /></el-icon>
            <span>Assets</span>
          </el-menu-item>
          <el-menu-item index="/tags">
            <el-icon><CollectionTag /></el-icon>
            <span>Tags</span>
          </el-menu-item>
          <el-menu-item index="/settings">
            <el-icon><Setting /></el-icon>
            <span>Settings</span>
          </el-menu-item>
        </el-menu>

        <div class="sidebar-footer">
          <el-button
            class="collapse-btn"
            :class="{ collapsed: isCollapsed }"
            text
            @click="toggleCollapse"
          >
            <el-icon>
              <Fold v-if="!isCollapsed" />
              <Expand v-else />
            </el-icon>
            <span v-show="!isCollapsed">Collapse</span>
          </el-button>
        </div>

        <div
          v-if="!isCollapsed"
          class="resize-handle"
          @mousedown="startResize"
        />
      </div>

      <!-- Main Content -->
      <el-main
        v-loading="uiStore.loading"
        element-loading-text="Loading..."
        element-loading-background="rgba(245, 247, 250, 0.75)"
      >
        <router-view v-slot="{ Component }">
          <keep-alive :include="cachedViewNames" :max="8">
            <component :is="Component" />
          </keep-alive>
        </router-view>
      </el-main>
    </el-container>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onBeforeUnmount } from 'vue'
import { useUIStore } from './stores/ui'
import PortfolioSelector from './components/PortfolioSelector.vue'
import {
  TrendCharts,
  HomeFilled,
  List,
  Goods,
  CollectionTag,
  DataAnalysis,
  Setting,
  Coin,
  GoldMedal,
  Fold,
  Expand,
  Wallet
} from '@element-plus/icons-vue'

const uiStore = useUIStore()

const cachedViewNames = [
  'Dashboard',
  'Portfolios',
  'Portfolio',
  'Financial',
  'Gold',
  'Transactions',
  'Assets',
  'TagManagement',
  'Analytics',
  'Settings'
]

const DEFAULT_WIDTH = 200
const COLLAPSED_WIDTH = 64
const MIN_WIDTH = 160
const MAX_WIDTH = 360

const sidebarWidth = ref(DEFAULT_WIDTH)
const isCollapsed = ref(false)
const isResizing = ref(false)

let resizeMoveHandler: ((e: MouseEvent) => void) | null = null
let resizeUpHandler: (() => void) | null = null

const currentWidth = computed(() =>
  isCollapsed.value ? COLLAPSED_WIDTH : sidebarWidth.value
)

function toggleCollapse() {
  isCollapsed.value = !isCollapsed.value
}

function startResize(event: MouseEvent) {
  if (isCollapsed.value) return
  event.preventDefault()
  isResizing.value = true
  document.body.classList.add('resizing')
  const startX = event.clientX
  const startWidth = sidebarWidth.value

  function onMouseMove(e: MouseEvent) {
    const delta = e.clientX - startX
    sidebarWidth.value = Math.max(
      MIN_WIDTH,
      Math.min(MAX_WIDTH, startWidth + delta)
    )
  }

  function onMouseUp() {
    isResizing.value = false
    document.body.classList.remove('resizing')
    if (resizeMoveHandler) {
      document.removeEventListener('mousemove', resizeMoveHandler)
      resizeMoveHandler = null
    }
    if (resizeUpHandler) {
      document.removeEventListener('mouseup', resizeUpHandler)
      resizeUpHandler = null
    }
  }

  resizeMoveHandler = onMouseMove
  resizeUpHandler = onMouseUp
  document.addEventListener('mousemove', onMouseMove)
  document.addEventListener('mouseup', onMouseUp)
}

onBeforeUnmount(() => {
  document.body.classList.remove('resizing')
  if (resizeMoveHandler) {
    document.removeEventListener('mousemove', resizeMoveHandler)
  }
  if (resizeUpHandler) {
    document.removeEventListener('mouseup', resizeUpHandler)
  }
})
</script>

<style>
:root {
  --el-font-family: 'Inter', 'Avenir', -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif;
  --el-border-radius-base: 6px;
  --hf-canvas-bg: #f5f7fa;
  --hf-card-border: #e8ecf1;
  --hf-header-bg: #f8fafc;
  --hf-text-main: #1f2d3d;
  --hf-text-muted: #7a869a;
  --hf-card-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}

html,
body {
  margin: 0;
  padding: 0;
  background-color: var(--hf-canvas-bg);
  color: var(--hf-text-main);
  font-family: var(--el-font-family);
}

#app {
  font-family: var(--el-font-family);
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  color: var(--hf-text-main);
}

.el-main {
  padding: 24px;
  overflow: auto;
  background-color: var(--hf-canvas-bg);
}

body.resizing {
  user-select: none;
}

.page-title {
  margin: 0;
  font-size: 22px;
  font-weight: 600;
  color: var(--hf-text-main);
  letter-spacing: -0.02em;
  line-height: 1.3;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.title-row .el-button.is-circle {
  flex-shrink: 0;
}

.page-subtitle,
.page-description {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--hf-text-muted);
  line-height: 1.5;
}

/* Unified cards */
.el-card,
.el-card.is-always-shadow {
  border: 1px solid var(--hf-card-border);
  border-radius: 10px;
  box-shadow: var(--hf-card-shadow);
  background-color: #ffffff;
}

.el-card.is-hover-shadow:hover {
  border: 1px solid var(--hf-card-border);
  box-shadow: var(--hf-card-shadow);
}

.el-card .el-card__header {
  background-color: var(--hf-header-bg);
  border-bottom: 1px solid var(--hf-card-border);
  color: var(--hf-text-main);
  font-weight: 600;
  font-size: 15px;
  padding: 14px 20px;
}

/* Unified tables and tabular numbers */
.el-table {
  --el-table-header-bg-color: #f8fafc;
  --el-table-header-text-color: #303133;
  --el-table-border-color: #eef2f6;
  --el-table-row-hover-bg-color: #f4f7fb;
  font-variant-numeric: tabular-nums;
}

.el-table .el-table__header th.el-table__cell {
  background-color: var(--hf-header-bg);
  color: #303133;
  font-weight: 600;
  border-bottom: 1px solid var(--hf-card-border);
}

.el-table .el-table__footer-wrapper td.el-table__cell {
  background-color: #f8fafc;
  border-top: 1px solid var(--hf-card-border);
}

.num-value,
.summary-value,
.weight-text {
  font-variant-numeric: tabular-nums;
}

/* Secondary (default) buttons: subtle gray fill, no heavy shadow */
.el-button:where(:not(.el-button--primary):not(.el-button--success):not(.el-button--warning):not(.el-button--danger):not(.el-button--info):not(.is-text):not(.is-link)) {
  background-color: #f3f5f8;
  border-color: #e2e8f0;
  color: #475569;
  box-shadow: none;
}

.el-button:where(:not(.el-button--primary):not(.el-button--success):not(.el-button--warning):not(.el-button--danger):not(.el-button--info):not(.is-text):not(.is-link)):hover {
  background-color: #e8eef6;
  border-color: #cbd5e1;
  color: #1f3a5f;
}

.el-button:where(:not(.el-button--primary):not(.el-button--success):not(.el-button--warning):not(.el-button--danger):not(.el-button--info):not(.is-text):not(.is-link)):active {
  background-color: #dfe7f2;
  border-color: #b8c7db;
  color: #1f3a5f;
}

/* Avoid double spacing between adjacent buttons inside gap-based toolbars */
:where(.position-controls, .portfolio-controls, .header-actions, .filter-actions) > .el-button + .el-button {
  margin-left: 0;
}

/* Sidebar */
.sidebar {
  display: flex;
  flex-direction: column;
  position: relative;
  background-color: #f8fafc;
  border-right: 1px solid var(--hf-card-border);
  transition: width 0.25s ease;
  flex-shrink: 0;
}

.sidebar.resizing {
  transition: none;
}

.sidebar-header {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  height: 60px;
  padding: 0 18px;
  color: var(--hf-text-main);
  border-bottom: 1px solid var(--hf-card-border);
  gap: 10px;
  overflow: hidden;
  white-space: nowrap;
  flex-shrink: 0;
}

.sidebar.collapsed .sidebar-header {
  justify-content: center;
  padding: 0;
}

.logo-mark {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background-color: rgba(64, 158, 255, 0.12);
  color: #409eff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
  flex-shrink: 0;
}

.logo-text {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: 0.2px;
  color: var(--hf-text-main);
}

.sidebar-menu {
  flex: 1;
  height: 0;
  border-right: none !important;
  background-color: transparent;
  padding: 8px 0;
  --el-menu-bg-color: transparent;
  --el-menu-text-color: #4b5563;
  --el-menu-active-color: #409eff;
  --el-menu-hover-bg-color: rgba(64, 158, 255, 0.06);
}

.sidebar-menu:not(.el-menu--collapse) {
  width: 100%;
}

.sidebar-menu .el-menu-item {
  position: relative;
  height: 44px;
  line-height: 44px;
  margin: 2px 0;
  color: #4b5563;
  font-size: 14px;
}

.sidebar-menu .el-menu-item:hover {
  background-color: rgba(64, 158, 255, 0.06);
  color: #303133;
}

.sidebar-menu .el-menu-item.is-active {
  background-color: rgba(64, 158, 255, 0.1);
  color: #409eff;
  font-weight: 600;
}

.sidebar-menu .el-menu-item.is-active::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 3px;
  background-color: #409eff;
}

.sidebar-footer {
  padding: 8px 12px;
  border-top: 1px solid var(--hf-card-border);
  display: flex;
  justify-content: center;
}

.sidebar-footer .el-button.collapse-btn {
  width: 100%;
  height: 34px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border-radius: 6px;
  background-color: transparent;
  color: #909399;
  font-size: 13px;
  box-shadow: none;
}

.sidebar-footer .el-button.collapse-btn:hover {
  background-color: rgba(64, 158, 255, 0.08);
  color: #409eff;
}

.sidebar-footer .el-button.collapse-btn.collapsed {
  width: auto;
  padding: 8px;
}

.resize-handle {
  position: absolute;
  top: 0;
  right: -3px;
  width: 6px;
  height: 100%;
  cursor: col-resize;
  z-index: 10;
  background: transparent;
}

.resize-handle:hover {
  background: rgba(64, 158, 255, 0.2);
}
</style>
