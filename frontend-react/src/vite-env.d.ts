/// <reference types="vite/client" />

/**
 * 构建期注入的应用版本（来源：`pyproject.toml`，见 vite.config.ts）。
 * 声明在这里让 `App.tsx` 可用且受 tsc 类型检查。
 */
declare const __APP_VERSION__: string
