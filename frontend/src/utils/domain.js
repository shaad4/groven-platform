import { DEFAULT_RESERVED_SUBDOMAINS, tenantSlugForHost } from './tenantDomain'

export const APP_DOMAIN = (import.meta.env.VITE_APP_DOMAIN || window.location.hostname).toLowerCase().replace(/\.$/, '')
export const RESERVED_SUBDOMAINS = (import.meta.env.VITE_RESERVED_SUBDOMAINS || DEFAULT_RESERVED_SUBDOMAINS.join(','))
  .split(',').map(value => value.trim().toLowerCase()).filter(Boolean)

// A deployment may use an API label other than the default "api".
const apiBase = import.meta.env.VITE_API_BASE_URL || ''
const apiHost = /^https?:\/\//.test(apiBase) ? new URL(apiBase).hostname : ''
const apiLabel = tenantSlugForHost(apiHost, APP_DOMAIN, [])
if (apiLabel && !RESERVED_SUBDOMAINS.includes(apiLabel)) RESERVED_SUBDOMAINS.push(apiLabel)

export const getHostname = () => window.location.hostname
export const getSubdomain = () => tenantSlugForHost(getHostname(), APP_DOMAIN, RESERVED_SUBDOMAINS)
export const isTenantDomain = () => Boolean(getSubdomain())

