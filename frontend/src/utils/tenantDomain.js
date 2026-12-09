export const DEFAULT_RESERVED_SUBDOMAINS = ['api', 'www', 'admin', 'app']

export function isTenantSlug(slug, reserved = DEFAULT_RESERVED_SUBDOMAINS) {
  return typeof slug === 'string'
    && /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(slug)
    && !reserved.includes(slug)
}

/** Resolve only one tenant label below the configured domain, including multi-part suffixes. */
export function tenantSlugForHost(hostname, domain, reserved = DEFAULT_RESERVED_SUBDOMAINS) {
  const host = String(hostname || '').toLowerCase().replace(/\.$/, '')
  const root = String(domain || '').toLowerCase().replace(/\.$/, '')
  if (!root || host === root || !host.endsWith(`.${root}`)) return null
  const slug = host.slice(0, -(root.length + 1))
  return isTenantSlug(slug, reserved) ? slug : null
}
