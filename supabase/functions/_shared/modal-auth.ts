// Modal Proxy Auth headers (Modal-Key/Modal-Secret) for calling
// proxy-auth-protected Modal endpoints (requires_proxy_auth=True) --
// https://modal.com/docs — "Modal-Key and Modal-Secret HTTP Headers".
//
// Returns {} (no headers added) when either secret is unset, so importing
// and using this is safe to deploy BEFORE a real Proxy Auth Token exists:
// it's a no-op right up until both MODAL_PROXY_KEY and MODAL_PROXY_SECRET
// are configured, matching how requires_proxy_auth itself stays off on the
// Modal side until explicitly enabled. This lets the two sides (caller
// headers, worker enforcement) be rolled out in either order without an
// outage -- enabling enforcement before the caller sends headers is the
// only unsafe ordering, and that's a Modal-side deploy decision, not this
// function's.

export type ProxyEnv = { get(key: string): string | undefined }

export function modalProxyAuthHeaders(env: ProxyEnv): Record<string, string> {
  const key = env.get('MODAL_PROXY_KEY')
  const secret = env.get('MODAL_PROXY_SECRET')
  if (!key || !secret) return {}
  return { 'Modal-Key': key, 'Modal-Secret': secret }
}
