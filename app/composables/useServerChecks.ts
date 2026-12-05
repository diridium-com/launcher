import { reactive } from "vue"
import type { Connection, WebAdmin } from "~/types"
import { LandingScreenServerStatus } from "~/enums"
import { invoke } from "@tauri-apps/api/core"
import { fetch as tauriFetch } from "@tauri-apps/plugin-http"

// A version as engines report it ("4.7.0"); anything else is not shown.
const VERSION = /^\d+(\.\d+){1,3}(-[0-9A-Za-z.-]+)?$/

// The engine's base address: the saved address without a trailing slash, and
// without the file name when it names the JNLP itself, as launch resolves it
// (split_jnlp_url in webstart.rs).
const engineBase = (address: string) => {
  try {
    const u = new URL(address)
    let path = u.pathname.replace(/\/+$/, "")
    if (/\.jnlp$/i.test(path.split("/").pop() ?? "")) path = path.replace(/\/[^/]*$/, "")
    return `${u.origin}${path}`
  } catch {
    return address.replace(/\/+$/, "")
  }
}

// The checks the connection list runs on every server when it opens and on
// Refresh: whether the engine answers at all (the status dot) and its version,
// and whether it serves the web administrator itself (the web admin button).
export const useServerChecks = () => {
  const statuses = reactive<Record<string, LandingScreenServerStatus>>({})
  // The engine's version per connection id; null when it didn't report one.
  const versions = reactive<Record<string, string | null>>({})
  // The web admin per connection id; null when the engine serves none.
  const webAdmins = reactive<Record<string, WebAdmin | null>>({})

  // One request answers both: any response means the engine is up, and a 200
  // carries its version. On OIE 4.7.0 /api/server/version needs no login and
  // sets no session cookie; the /api/system/info this asked before answered 401
  // and set one on every check.
  const checkConnectivity = async (server: Connection) => {
    statuses[server.id] = LandingScreenServerStatus.PENDING
    versions[server.id] = null
    try {
      const res = await tauriFetch(`${engineBase(server.address)}/api/server/version`, {
        method: "GET",
        danger: { acceptInvalidCerts: true, acceptInvalidHostnames: true },
        connectTimeout: 2000,
        headers: { "X-Requested-With": "Launcher" },
      })
      statuses[server.id] = LandingScreenServerStatus.AVAILABLE
      if (res.ok) {
        const text = (await res.text()).trim()
        if (text.length <= 32 && VERSION.test(text)) versions[server.id] = text
      }
    } catch {
      statuses[server.id] = LandingScreenServerStatus.UNAVAILABLE
    }
  }

  const checkWebAdmin = async (server: Connection) => {
    webAdmins[server.id] = null
    try {
      webAdmins[server.id] = await invoke<WebAdmin | null>("check_web_admin", { id: server.id })
    } catch {
      webAdmins[server.id] = null
    }
  }

  const checkAll = (servers: Connection[]) => {
    for (const server of servers) {
      checkConnectivity(server)
      checkWebAdmin(server)
    }
  }

  return { statuses, versions, webAdmins, checkAll }
}
