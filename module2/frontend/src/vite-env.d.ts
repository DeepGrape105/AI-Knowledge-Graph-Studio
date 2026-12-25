/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string
  readonly VITE_API_PROXY_TARGET?: string
  readonly VITE_HOME_URL?: string
  readonly VITE_RECOVERY_MODE?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
