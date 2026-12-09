import { isTenantSlug, tenantSlugForHost } from './tenantDomain'

test.each([
  ['studio.example.co.in', 'example.co.in', 'studio'],
  ['TEAM-1.EXAMPLE.COM.', 'example.com', 'team-1'],
  ['team.localhost', 'localhost', 'team'],
  ['example.com', 'example.com', null],
  ['www.example.com', 'example.com', null],
  ['api.example.com', 'example.com', null],
  ['admin.example.com', 'example.com', null],
  ['nested.team.example.com', 'example.com', null],
  ['team.example.com.evil.test', 'example.com', null],
  ['team-example.com', 'example.com', null],
  ['team.example.com', '', null],
  ['invalid_label.example.com', 'example.com', null],
])('resolves %s only within %s', (host, domain, expected) => {
  expect(tenantSlugForHost(host, domain)).toBe(expected)
})

test('supports deployment-specific reserved labels', () => {
  expect(tenantSlugForHost('gateway.example.com', 'example.com', ['gateway'])).toBeNull()
  expect(tenantSlugForHost('studio.example.com', 'example.com', ['gateway'])).toBe('studio')
})

test.each(['../admin', '-studio', 'studio-', 'nested.team', 'a'.repeat(64), 'www'])('rejects invalid workspace label %s', slug => {
  expect(isTenantSlug(slug)).toBe(false)
})
