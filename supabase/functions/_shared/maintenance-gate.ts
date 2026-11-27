// Configurable pause on new non-owner paid-inference submissions
// (production spending protection). Shared by every entrypoint that can
// trigger Claude/Gemini spend for a non-owner user -- currently
// analyze-performance and generate-reference-audio.

export type MaintenanceEnv = { get(key: string): string | undefined }

// Uses the SAME owner comparison analyze-performance/worker-routing.ts's
// resolveWorkerUrl uses for canary routing, so "exempt from the pause" and
// "routed to the canary" can never disagree for the caller that has one.
export function shouldPauseForMaintenance(userId: string, env: MaintenanceEnv): boolean {
  const maintenanceOn = ['1', 'true'].includes(
    (env.get('MEDIANT_MAINTENANCE_MODE') ?? '').trim().toLowerCase(),
  )
  if (!maintenanceOn) return false
  const ownerUserId = env.get('MEDIANT_CANARY_OWNER_USER_ID')
  const isOwner = !!ownerUserId && userId === ownerUserId
  return !isOwner
}
