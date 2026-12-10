/** Upload a file using the server's grant, without application cookies or JWTs. */
export async function uploadObject(grant, file) {
  const method = (grant.upload_method || 'POST').toUpperCase()
  let body
  let headers

  if (method === 'PUT') {
    body = file
    headers = grant.headers || {}
  } else if (method === 'POST') {
    body = new FormData()
    Object.entries(grant.fields || {}).forEach(([key, value]) => body.append(key, value))
    body.append('file', file)
    // The browser supplies the multipart boundary for legacy S3 POST grants.
  } else {
    throw new Error('The server returned an unsupported upload method.')
  }

  const response = await fetch(grant.upload_url, { method, headers, body, credentials: 'omit' })
  if (!response.ok) {
    throw new Error('File upload failed. Please try again.')
  }
}
