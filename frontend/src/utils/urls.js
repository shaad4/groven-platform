import { APP_DOMAIN, RESERVED_SUBDOMAINS } from './domain'
import { isTenantSlug } from './tenantDomain'

const port = import.meta.env.VITE_PORT || ''
const appOrigin = import.meta.env.VITE_APP_ORIGIN
  || `${window.location.protocol}//${APP_DOMAIN}${port ? `:${port}` : ''}`

export function appUrl(slug, path = '') {
  const url = new URL(appOrigin)
  if (slug) {
    if (!isTenantSlug(slug, RESERVED_SUBDOMAINS)) throw new Error('Invalid workspace address')
    url.hostname = `${slug}.${APP_DOMAIN}`
  }
  return `${url.origin}${path.startsWith('/') || !path ? path : `/${path}`}`
}

export function wsUrl(path) {
  const explicit = import.meta.env.VITE_WS_BASE_URL
  const api = new URL(import.meta.env.VITE_API_BASE_URL || '/api', window.location.origin)
  const url = new URL(explicit || api.origin)
  if (!explicit) {
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    if (import.meta.env.VITE_API_PORT) url.port = import.meta.env.VITE_API_PORT
  }
  // WebSocket paths are independent of the HTTP API prefix.
  return new URL(path, url).href
}
