import api from './client'
import requestsApi from './requests.api'

jest.mock('./client', () => ({
  __esModule: true,
  default: { post: jest.fn() },
}))

beforeEach(() => {
  api.post.mockReset()
  global.fetch = jest.fn().mockResolvedValue({ ok: true })
})

afterEach(() => {
  delete global.fetch
})

test('advertises method support while accepting a legacy backend POST grant', async () => {
  const file = new File(['hello'], 'hello.txt', { type: 'text/plain' })
  api.post.mockResolvedValueOnce({ data: { data: {
    upload_url: 'https://legacy.example.com/upload', fields: { policy: 'signed' }, s3_key: 'signed-key',
  } } }).mockResolvedValueOnce({ data: { data: { id: 'confirmed-file' } } })

  await expect(requestsApi.uploadFile('request-id', file)).resolves.toEqual({ id: 'confirmed-file' })
  expect(api.post.mock.calls[0][1]).toMatchObject({ upload_protocol: 'method', file_size_bytes: 5 })
  expect(fetch.mock.calls[0][1].method).toBe('POST')
  expect(fetch.mock.calls[0][1].body.get('policy')).toBe('signed')
  expect(api.post).toHaveBeenLastCalledWith('/requests/files/upload/confirm/', {
    request_id: 'request-id', file_name: 'hello.txt', s3_key: 'signed-key',
    file_size_bytes: 5, file_type: 'text/plain',
  })
})

test('does not confirm an upload rejected by object storage', async () => {
  api.post.mockResolvedValueOnce({ data: { data: {
    upload_url: 'https://storage.example.com/upload', upload_method: 'PUT', s3_key: 'signed-key',
  } } })
  fetch.mockResolvedValueOnce({ ok: false })
  await expect(requestsApi.uploadFile('request-id', new File(['file'], 'file.bin'))).rejects.toThrow('File upload failed')
  expect(api.post).toHaveBeenCalledTimes(1)
})
