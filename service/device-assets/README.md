# device-assets（构建期由 device-agent/dist 注入）

本目录为镜像构建占位：发布构建时由 `tools/package_service_tar.py` 把 `device-agent/dist/` 的
`tseed-sdcard-vXX.zip`、`tseed-sysmodule.nsp`、`tseed-bridge.nro`、`install_sdcard.py`、`SHA256SUMS.txt`、
`manifest.json` 打进构建上下文并落到镜像 `/app/device-assets`，供 `/devices` 页面下载与打包部署包
（部署包按 SD 卡最终目录结构生成，用户解压后整目录拖到卡根目录即可）。
二进制产物不入库；本地 docker compose 运行时可用 `./device-agent/dist:/app/device-assets:ro` 挂载。
