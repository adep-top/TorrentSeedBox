import {
  createDiscreteApi,
  darkTheme,
  NAlert,
  NBadge,
  NButton,
  NCard,
  NCheckbox,
  NConfigProvider,
  NDivider,
  NDrawer,
  NDrawerContent,
  NEmpty,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NPagination,
  NPopover,
  NProgress,
  NRadioButton,
  NRadioGroup,
  NSelect,
  NSpace,
  NSpin,
  NSwitch,
  NTag,
  NTooltip,
} from 'naive-ui'

const components = {
  NAlert,
  NBadge,
  NButton,
  NCard,
  NCheckbox,
  NConfigProvider,
  NDivider,
  NDrawer,
  NDrawerContent,
  NEmpty,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NPagination,
  NPopover,
  NProgress,
  NRadioButton,
  NRadioGroup,
  NSelect,
  NSpace,
  NSpin,
  NSwitch,
  NTag,
  NTooltip,
}

export function installUI(app) {
  for (const [name, component] of Object.entries(components)) {
    app.component(name, component)
  }
}

export const { message, dialog } = createDiscreteApi(['message', 'dialog'], {
  configProviderProps: { theme: darkTheme },
})
