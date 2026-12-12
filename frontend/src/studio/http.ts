// Same-origin Studio API calls with the CSRF header on writes.
export async function call<T>(path: string, csrf?: string, body?: object): Promise<T> {
  const response = await fetch(`/api/v1/studio/${path}`, {
    method: body ? 'POST' : 'GET', credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json', 'X-PerfPilot-CSRF': csrf ?? '' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    const detail = await response.json().catch(() => ({})) as { detail?: string | { message?: string } }
    throw new Error(typeof detail.detail === 'string' ? detail.detail : detail.detail?.message ?? `Request failed (${response.status})`)
  }
  return response.json() as Promise<T>
}
