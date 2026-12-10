import { uploadObject } from './objectUpload'

beforeEach(() => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true })
})

afterEach(() => {
  delete global.fetch
})

test('Supabase PUT uses the signed content type and sends the raw file without credentials', async () => {
  const file = new Blob(['hello'], { type: 'text/plain' })
  const grant = { upload_url: 'https://storage.example.com/upload', upload_method: 'PUT', headers: { 'Content-Type': 'text/plain' } }
  await uploadObject(grant, file)
  expect(fetch).toHaveBeenCalledWith(grant.upload_url, {
    method: 'PUT', body: file, headers: grant.headers, credentials: 'omit',
  })
})

test('old S3 POST grants remain supported without setting a multipart content type', async () => {
  const file = new Blob(['hello'], { type: 'text/plain' })
  await uploadObject({ upload_url: 'https://storage.example.com/upload', fields: { key: 'object', policy: 'signed' } }, file)
  const options = fetch.mock.calls[0][1]
  expect(options.method).toBe('POST')
  expect(options.headers).toBeUndefined()
  expect(options.body.get('key')).toBe('object')
  expect(options.body.get('policy')).toBe('signed')
  expect(options.body.get('file').size).toBe(file.size)
  expect(options.credentials).toBe('omit')
})

test('non-successful storage responses reject before callers can confirm the file', async () => {
  fetch.mockResolvedValue({ ok: false, status: 403 })
  await expect(uploadObject({ upload_url: 'https://storage.example.com/upload', upload_method: 'PUT' }, new Blob(['file'])))
    .rejects.toThrow('File upload failed')
})

test('unsupported methods are rejected without making a storage request', async () => {
  await expect(uploadObject({ upload_url: 'https://storage.example.com/upload', upload_method: 'DELETE' }, new Blob(['file'])))
    .rejects.toThrow('unsupported upload method')
  expect(fetch).not.toHaveBeenCalled()
})
