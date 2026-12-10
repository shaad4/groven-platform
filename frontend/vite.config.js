import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import basicSsl from '@vitejs/plugin-basic-ssl'

export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, '.', '')
  const domain = env.VITE_APP_DOMAIN || 'localhost'
  if (command === 'build') {
    if (!env.VITE_APP_DOMAIN || !/^[a-z0-9.-]+$/.test(domain)) {
      throw new Error('Set VITE_APP_DOMAIN to the deployment apex hostname before building.')
    }
    const api = new URL(env.VITE_API_BASE_URL || '', 'http://invalid.local')
    if (api.protocol !== 'https:' || !env.VITE_API_BASE_URL?.startsWith('https://')) {
      throw new Error('Set VITE_API_BASE_URL to the absolute HTTPS API URL before building.')
    }
    if (env.VITE_APP_ORIGIN) {
      const origin = new URL(env.VITE_APP_ORIGIN)
      if (origin.protocol !== 'https:' || origin.hostname !== domain || origin.pathname !== '/') {
        throw new Error('VITE_APP_ORIGIN must be the HTTPS origin of VITE_APP_DOMAIN.')
      }
    }
    if (env.VITE_WS_BASE_URL && new URL(env.VITE_WS_BASE_URL).protocol !== 'wss:') {
      throw new Error('VITE_WS_BASE_URL must use WSS in a production build.')
    }
  }
  const target = env.VITE_DEV_API_PROXY_TARGET || 'http://localhost:8000'
  return {
  plugins: [react(), basicSsl()],

  server: {
    host: true,
    port: Number(env.VITE_PORT || 5173),

    allowedHosts: [
      domain,
      `.${domain}`,
    ],

    headers: {
      'Cross-Origin-Opener-Policy': 'unsafe-none',
      'Cross-Origin-Embedder-Policy': 'unsafe-none',
    },

    proxy: {
      '/api': {
        target,
        changeOrigin: true,
        secure: false,  
      },
      '/manifest.json': {
        target,
        rewrite: path => path.replace(/^\/manifest\.json/, '/api/tenants/manifest.json'),
        changeOrigin: false,
        secure: false,
      },
      '/ws': { target, ws: true, changeOrigin: true, secure: false },
    },
  },
  }
})
