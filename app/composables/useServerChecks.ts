import { reactive } from "vue"
import type { Connection, WebAdmin } from "~/types"
import { LandingScreenServerStatus } from "~/enums"
import { invoke } from "@tauri-apps/api/core"
import { fetch as tauriFetch } from "@tauri-apps/plugin-http"

// A version as engines report it ("4.7.0"); anything else is not shown.
const VERSION = /^\d+(\.\d+){1,3}(-[0-9A-Za-z.-]+)?$/

// The checks the connection list runs on every server when it opens and on
// Refresh: whether the engine answers at all (the status dot) and its version,
// and whether it serves the web administrator itself (the web admin button).
export const useServerChecks = () => {
  const statuses = reactive<Record<string, LandingScreenServerStatus>>({})
  // The engine's version per connection id; null when it didn't report one.
  const versions = reactive<Record<string, string | null>>({})
  // The web admin per connection id; null when the engine serves none.
  const webAdmins = reactive<Record<string, WebAdmin | null>>({})
  // Each round of checks on a server gets a number, and only the latest round's
  // answers are kept: on Refresh during a slow check, the slow answer arrives
  // after the new round started and must not replace the new one.
  const round: Record<string, number> = {}
  const isLatest = (id: string, n: number) => round[id] === n

  // One request answers both: any response means the engine is up, and a 200
  // carries its version. On OIE 4.7.0 /api/server/version needs no login and
  // sets no session cookie; the /api/system/info this asked before answered 401
  // and set one on every check. The base address comes from the Rust side, so it
  // is resolved exactly as launch resolves it.
  const checkConnectivity = async (server: Connection, n: number) => {
    statuses[server.id] = LandingScreenServerStatus.PENDING
    versions[server.id] = null
    let status = LandingScreenServerStatus.UNAVAILABLE
    let version: string | null = null
    try {
      const base = await invoke<string>("engine_base", { address: server.address })
      const res = await tauriFetch(`${base}/api/server/version`, {
        method: "GET",
        danger: { acceptInvalidCerts: true, acceptInvalidHostnames: true },
        connectTimeout: 2000,
        headers: { "X-Requested-With": "Launcher" },
      })
      status = LandingScreenServerStatus.AVAILABLE
      if (res.ok) {
        const text = (await res.text()).trim()
        if (text.length <= 32 && VERSION.test(text)) version = text
      }
    } catch {
      // unreachable, or not a web address
    }
    if (!isLatest(server.id, n)) return
    statuses[server.id] = status
    versions[server.id] = version
  }

  const checkWebAdmin = async (server: Connection, n: number) => {
    webAdmins[server.id] = null
    let found: WebAdmin | null = null
    try {
      found = await invoke<WebAdmin | null>("check_web_admin", { id: server.id })
    } catch {
      // treated as none
    }
    if (isLatest(server.id, n)) webAdmins[server.id] = found
  }

  const checkAll = (servers: Connection[]) => {
    for (const server of servers) {
      const n = (round[server.id] = (round[server.id] ?? 0) + 1)
      checkConnectivity(server, n)
      checkWebAdmin(server, n)
    }
  }

  return { statuses, versions, webAdmins, checkAll }
}
