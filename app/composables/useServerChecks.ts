import type { Connection } from "~/types"
import { LandingScreenServerStatus } from "~/enums"
import { invoke } from "@tauri-apps/api/core"
import { fetch as tauriFetch } from "@tauri-apps/plugin-http"

// The checks the connection list runs on every server when it opens and on
// Refresh: whether the engine answers at all (the status dot), and whether it
// serves the web administrator itself (the web admin button).
export const useServerChecks = () => {
  const statuses = reactive<Record<string, LandingScreenServerStatus>>({})
  // The web admin's address per connection id; null when the engine serves none.
  const webAdminUrls = reactive<Record<string, string | null>>({})

  const checkConnectivity = async (server: Connection) => {
    statuses[server.id] = LandingScreenServerStatus.PENDING
    try {
      await tauriFetch(`${server.address}/api/system/info`, {
        method: "GET",
        danger: { acceptInvalidCerts: true, acceptInvalidHostnames: true },
        connectTimeout: 2000,
        headers: { "X-Requested-With": "Launcher" },
      })
      statuses[server.id] = LandingScreenServerStatus.AVAILABLE
    } catch {
      statuses[server.id] = LandingScreenServerStatus.UNAVAILABLE
    }
  }

  const checkWebAdmin = async (server: Connection) => {
    webAdminUrls[server.id] = null
    try {
      webAdminUrls[server.id] = await invoke<string | null>("check_web_admin", { id: server.id })
    } catch {
      webAdminUrls[server.id] = null
    }
  }

  const checkAll = (servers: Connection[]) => {
    for (const server of servers) {
      checkConnectivity(server)
      checkWebAdmin(server)
    }
  }

  return { statuses, webAdminUrls, checkAll }
}
