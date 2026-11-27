// Run: deno test supabase/functions/analyze-performance/worker-routing.test.ts
// Zero network, zero cost — pure unit tests of the routing decision.

import { assertEquals } from 'https://deno.land/std@0.168.0/testing/asserts.ts'
import { resolveWorkerUrl, shouldPauseForMaintenance, type WorkerEnv } from './worker-routing.ts'

function fakeEnv(vars: Record<string, string>): WorkerEnv {
  return { get: (key: string) => vars[key] }
}

const PROD_URL = 'https://prod-worker.modal.run'
const CANARY_URL = 'https://canary-worker.modal.run'
const OWNER_ID = 'owner-user-id-123'
const OTHER_ID = 'some-other-user-456'

Deno.test('owner routes to canary when fully configured', () => {
  const env = fakeEnv({
    MODAL_WORKER_URL: PROD_URL,
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
    MEDIANT_CANARY_MODAL_WORKER_URL: CANARY_URL,
  })
  const route = resolveWorkerUrl(OWNER_ID, env)
  assertEquals(route.url, CANARY_URL)
  assertEquals(route.routedToCanary, true)
})

Deno.test('other users route to existing production worker', () => {
  const env = fakeEnv({
    MODAL_WORKER_URL: PROD_URL,
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
    MEDIANT_CANARY_MODAL_WORKER_URL: CANARY_URL,
  })
  const route = resolveWorkerUrl(OTHER_ID, env)
  assertEquals(route.url, PROD_URL)
  assertEquals(route.routedToCanary, false)
})

Deno.test('missing canary owner id falls back to production, even for the would-be owner', () => {
  const env = fakeEnv({
    MODAL_WORKER_URL: PROD_URL,
    MEDIANT_CANARY_MODAL_WORKER_URL: CANARY_URL,
  })
  const route = resolveWorkerUrl(OWNER_ID, env)
  assertEquals(route.url, PROD_URL)
  assertEquals(route.routedToCanary, false)
})

Deno.test('missing canary worker url falls back to production, even for the owner', () => {
  const env = fakeEnv({
    MODAL_WORKER_URL: PROD_URL,
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
  })
  const route = resolveWorkerUrl(OWNER_ID, env)
  assertEquals(route.url, PROD_URL)
  assertEquals(route.routedToCanary, false)
})

Deno.test('no canary configuration at all preserves today\'s behavior exactly', () => {
  const env = fakeEnv({ MODAL_WORKER_URL: PROD_URL })
  assertEquals(resolveWorkerUrl(OWNER_ID, env).url, PROD_URL)
  assertEquals(resolveWorkerUrl(OTHER_ID, env).url, PROD_URL)
})

Deno.test('a client-suppliable-looking id cannot self-route without server config', () => {
  // No MEDIANT_CANARY_* set — simulates an attacker guessing/sending an id
  // that happens to equal a real owner id with no canary secrets configured.
  const env = fakeEnv({ MODAL_WORKER_URL: PROD_URL })
  const route = resolveWorkerUrl(OWNER_ID, env)
  assertEquals(route.routedToCanary, false)
})

// ── Maintenance gate (production spending protection) ─────────────────────

Deno.test('maintenance off: nobody is paused, owner or not', () => {
  const env = fakeEnv({ MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID })
  assertEquals(shouldPauseForMaintenance(OWNER_ID, env), false)
  assertEquals(shouldPauseForMaintenance(OTHER_ID, env), false)
})

Deno.test('maintenance on: non-owner requests are paused', () => {
  const env = fakeEnv({
    MEDIANT_MAINTENANCE_MODE: '1',
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
  })
  assertEquals(shouldPauseForMaintenance(OTHER_ID, env), true)
})

Deno.test('maintenance on: owner routing is unaffected — the owner is never paused', () => {
  const env = fakeEnv({
    MEDIANT_MAINTENANCE_MODE: '1',
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
  })
  assertEquals(shouldPauseForMaintenance(OWNER_ID, env), false)
})

Deno.test('maintenance on, no owner configured at all: every caller is paused (fail safe, not fail open)', () => {
  const env = fakeEnv({ MEDIANT_MAINTENANCE_MODE: '1' })
  assertEquals(shouldPauseForMaintenance(OWNER_ID, env), true)
  assertEquals(shouldPauseForMaintenance(OTHER_ID, env), true)
})

Deno.test('maintenance flag accepts "true" case-insensitively, same as "1"', () => {
  const env = fakeEnv({
    MEDIANT_MAINTENANCE_MODE: 'TRUE',
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
  })
  assertEquals(shouldPauseForMaintenance(OTHER_ID, env), true)
})

Deno.test('unset, empty, or "0"/"false" maintenance flag never pauses anyone', () => {
  for (const value of [undefined, '', '0', 'false', 'off'] as (string | undefined)[]) {
    const vars: Record<string, string> = { MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID }
    if (value !== undefined) vars.MEDIANT_MAINTENANCE_MODE = value
    const env = fakeEnv(vars)
    assertEquals(shouldPauseForMaintenance(OTHER_ID, env), false, `value=${value}`)
  }
})

Deno.test('shouldPauseForMaintenance and resolveWorkerUrl can never disagree on who the owner is', () => {
  // Same owner-comparison inputs fed to both — the owner is always exempt
  // from the pause AND always the one routed to the canary, or neither.
  const env = fakeEnv({
    MODAL_WORKER_URL: PROD_URL,
    MEDIANT_CANARY_MODAL_WORKER_URL: CANARY_URL,
    MEDIANT_CANARY_OWNER_USER_ID: OWNER_ID,
    MEDIANT_MAINTENANCE_MODE: '1',
  })
  for (const userId of [OWNER_ID, OTHER_ID]) {
    const paused = shouldPauseForMaintenance(userId, env)
    const { routedToCanary } = resolveWorkerUrl(userId, env)
    assertEquals(paused, !routedToCanary, `userId=${userId}`)
  }
})
