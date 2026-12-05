<script setup lang="ts">
import { ref, reactive, computed, watch, onMounted, nextTick } from "vue"
import { useRouter } from "vue-router"
import type { Connection, CertInfo } from "~/types"
import BriefServerInfo from "~/components/BriefServerInfo.vue"
import { useConfirmRejectModal } from "~/composables/useConfirmRejectModal"
import { useServerChecks } from "~/composables/useServerChecks"
import { useTheme } from "~/composables/useTheme"
import { LandingScreenServerStatus } from "~/enums"
import { Channel, invoke } from "@tauri-apps/api/core"
import { ask, open } from "@tauri-apps/plugin-dialog"
import { open as shellOpen } from "@tauri-apps/plugin-shell"

type SortMode = "group" | "name" | "lastConnected" | "status"

const router = useRouter()

const isLoading = ref<boolean>(false)
const progressMessage = ref<string>("Connecting...")
const launchError = ref<string | null>(null)
const searchFilter = ref<string>(localStorage.getItem("launcher-search") || "")
const selectedServerId = ref<string | null>(null)
const sortBy = ref<SortMode>((localStorage.getItem("launcher-sort") as SortMode) || "group")
const showSortMenu = ref(false)

watch(sortBy, (v) => {
  localStorage.setItem("launcher-sort", v)
  showSortMenu.value = false
})

watch(searchFilter, (v) => localStorage.setItem("launcher-search", v))

// Reactive so a row can show what a launch just recorded (refreshConnection).
const servers = reactive<Connection[]>(JSON.parse(await invoke("load_connections")))

const { statuses: serverStatuses, versions: engineVersions, webAdmins, checkAll } = useServerChecks()

onMounted(() => checkAll(servers))

const filteredServers = computed(() =>
  servers.filter((server) => {
    const search = searchFilter.value.toLowerCase()
    if (!search.length) return true
    const name = server.name.toLowerCase()
    const url = server.address.toLowerCase()
    return name.includes(search) || url.includes(search)
  }),
)

const sortedServers = computed(() => {
  const list = [...filteredServers.value]
  switch (sortBy.value) {
    case "name":
      return list.sort((a, b) => a.name.localeCompare(b.name))
    case "lastConnected":
      return list.sort((a, b) => (b.lastConnected ?? 0) - (a.lastConnected ?? 0))
    case "status":
      return list.sort((a, b) => {
        const order = { [LandingScreenServerStatus.AVAILABLE]: 0, [LandingScreenServerStatus.PENDING]: 1, [LandingScreenServerStatus.UNAVAILABLE]: 2 }
        return (order[serverStatuses[a.id] ?? 2] ?? 2) - (order[serverStatuses[b.id] ?? 2] ?? 2)
      })
    default:
      return list
  }
})

const isGrouped = computed(() => sortBy.value === "group")

// Manual group instead of Object.groupBy, which isn't available on older
// WebKitGTK / WebView2 and would crash the grouped view there. Null prototype
// keeps the same semantics (no collisions with Object.prototype keys).
const mappedServers = computed<Record<string, Connection[]>>(() => {
  const groups: Record<string, Connection[]> = Object.create(null)
  for (const server of filteredServers.value) {
    if (!groups[server.group]) groups[server.group] = []
    groups[server.group].push(server)
  }
  return groups
})

const collapsedGroups = reactive<Set<string>>(
  new Set(JSON.parse(localStorage.getItem("launcher-collapsed-groups") || "[]")),
)

const toggleGroup = (group: string) => {
  if (collapsedGroups.has(group)) {
    collapsedGroups.delete(group)
  } else {
    collapsedGroups.add(group)
  }
  localStorage.setItem("launcher-collapsed-groups", JSON.stringify([...collapsedGroups]))
}

const hasServers = computed(() => servers.length > 0)
const hasResults = computed(() => filteredServers.value.length > 0)

const handleLaunchClick = (connection: Connection) => {
  // Guard against double-click / rapid relaunch stacking trust modals + processes.
  if (isLoading.value) return
  isLoading.value = true
  launchError.value = null
  progressMessage.value = "Connecting..."
  nextTick(() => launchServer(connection))
}

const { trustCertificate, confirmCertChange, confirmCacheMismatch, confirmPortMismatch } =
  useConfirmRejectModal()

// A successful launch saves its time on the Rust side; copy it into the row so
// the row shows it without reloading the list.
const refreshConnection = async (connection: Connection) => {
  try {
    const fresh = await invoke<Connection>("load_single_connection", { connectionId: connection.id })
    connection.lastConnected = fresh.lastConnected
  } catch (e) {
    console.warn("could not refresh the connection after launch:", e)
  }
}

const launchServer = async (connection: Connection) => {
  try {
    // Loop so a certificate trust prompt can be shown, then the launch retried.
    // code 0 = launched, 2 = first-use trust, 3 = cert changed, 4 = cache
    // mismatch, 5 = advertised port differs from the configured one, else =
    // error.
    // Bounded so a cert that changes every handshake can't re-prompt forever.
    let attempts = 0
    let force = false
    let ackPortMismatch = false
    while (true) {
      if (attempts++ > 4) {
        launchError.value = "Launch aborted: the server certificate keeps changing."
        return
      }
      // A new Channel for every attempt. Tauri ends a Channel when the command
      // it was passed to returns, and the JS side unregisters its callback on
      // that end message. One Channel reused across the retry after a trust or
      // confirmation prompt delivered nothing, so a new connection sat on
      // "Connecting..." for its whole download.
      const onProgress = new Channel<{ message: string }>()
      onProgress.onmessage = ({ message }) => {
        progressMessage.value = message
      }
      const resp = JSON.parse(
        await invoke<string>("launch", {
          id: connection.id,
          force,
          ack_port_mismatch: ackPortMismatch,
          on_progress: onProgress,
        }),
      )
      if (resp.code === 0) {
        await refreshConnection(connection)
        return
      }
      if (resp.code === 2 || resp.code === 3) {
        progressMessage.value = "Awaiting certificate approval..."
        const cert = resp.cert as CertInfo
        const approved =
          resp.code === 2
            ? await trustCertificate(cert)
            : await confirmCertChange(cert, connection.pinnedCertSha256 ?? "")
        if (!approved) {
          launchError.value = "Launch cancelled: certificate not trusted."
          return
        }
        await invoke("set_pin", { connection_id: connection.id, sha256: cert.sha256 })
        connection.pinnedCertSha256 = cert.sha256
        progressMessage.value = "Connecting..."
        continue
      }
      if (resp.code === 5) {
        progressMessage.value = "Awaiting port confirmation..."
        const { confirmed, payload: suppress } = await confirmPortMismatch({
          configuredPort: resp.configured_port,
          advertisedPort: resp.advertised_port,
          advertisedUrl: resp.advertised_url,
        })
        if (!confirmed) {
          launchError.value = "Launch cancelled: the server advertises a different port."
          return
        }
        if (suppress) {
          // Guarded separately: this writes the whole connection store to disk,
          // so it can fail on a permissions problem or a full disk. Without the
          // catch that throw reaches the outer handler and reports "Launch
          // failed" for a launch the operator just approved. Not remembering a
          // preference is not a reason to cancel the launch it was attached to.
          try {
            await invoke("set_suppress_port_mismatch", {
              connection_id: connection.id,
              suppress: true,
            })
          } catch (e) {
            console.warn("could not save the port-mismatch suppression:", e)
          }
        }
        // Acknowledged for this run even when not suppressed, so the next
        // attempt in this loop does not prompt again.
        ackPortMismatch = true
        progressMessage.value = "Connecting..."
        continue
      }
      if (resp.code === 4) {
        progressMessage.value = "Awaiting cache confirmation..."
        const approved = await confirmCacheMismatch({
          engineType: resp.engine_type,
          version: resp.version,
          jars: resp.jars,
        })
        if (!approved) {
          launchError.value = "Launch cancelled: cache not overwritten."
          return
        }
        force = true
        progressMessage.value = "Connecting..."
        continue
      }
      launchError.value = resp.msg || `Launch failed (code ${resp.code})`
      return
    }
  } catch (e) {
    launchError.value = `Launch failed: ${e}`
  } finally {
    isLoading.value = false
  }
}

const openSettings = (server: Connection) =>
  router.push(`/connections/${server.id}`)

const importConnections = async () => {
  const proceed = await ask(
    "Select a JSON file containing connection definitions (e.g., exported from another Launcher instance or from MCAL's data/connections.json).",
    { title: "Import Connections", kind: "info" },
  )
  if (!proceed) return
  const filePath = await open({
    title: "Select connections JSON file",
    filters: [{ name: "JSON", extensions: ["json"] }],
    multiple: false,
  })
  if (!filePath) return
  try {
    const resp: string = await invoke("import", { file_path: filePath, overwrite: false })
    const result = JSON.parse(resp)
    if (result.status === "duplicates") {
      const names = result.names.join(", ")
      const confirmed = await ask(
        `${result.names.length} of ${result.total} connections already exist and will be overwritten:\n\n${names}`,
        { title: "Overwrite existing connections?", kind: "warning" },
      )
      if (!confirmed) return
      await invoke("import", { file_path: filePath, overwrite: true })
    }
    window.location.reload()
  } catch (e) {
    launchError.value = `Import failed: ${e}`
  }
}

const refreshStatuses = () => checkAll(servers)

const openWebAdmin = async (server: Connection) => {
  const url = webAdmins[server.id]?.url
  if (!url) return
  try {
    await shellOpen(url)
  } catch (e) {
    launchError.value = `Could not open the web admin: ${e}`
  }
}

const { theme, toggle: toggleTheme } = useTheme()

const showAbout = ref(false)
// Read the real version from the binary (CARGO_PKG_VERSION) so the About box
// tracks the build instead of a hand-edited literal that goes stale.
const appVersion = JSON.parse(await invoke<string>("get_launcher_info")).launcher_version

const openHelp = async () => {
  const confirmed = await ask("This will open the Launcher wiki in your default browser. Continue?", {
    title: "Open Help",
    kind: "info",
  })
  if (confirmed) {
    await shellOpen("https://github.com/diridium-com/launcher/wiki")
  }
}

const deselectAll = () => {
  selectedServerId.value = null
  showSortMenu.value = false
}
</script>

<template>
  <div class="bg-surface-0 flex flex-col h-full select-none overflow-hidden">
    <!-- Header -->
    <div class="flex items-center justify-between px-5 pt-5 pb-3">
      <div class="flex items-center gap-2">
        <button
          class="flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-md bg-accent text-white hover:bg-accent-hover hover:cursor-pointer transition-colors duration-100"
          @click="router.push('/connections/new-connection')"
        >
          <icon name="ph:plus-bold" class="text-xs" />
          Add
        </button>
        <button
          class="flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-md border border-border bg-surface-1 text-text-secondary hover:text-text-primary hover:bg-surface-2 hover:cursor-pointer transition-colors duration-100"
          @click="importConnections"
        >
          <icon name="ph:download-simple-bold" class="text-xs" />
          Import
        </button>
      </div>
      <div class="flex items-center gap-2">
        <button
          type="button"
          :aria-label="theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'"
          @click="toggleTheme"
          class="flex items-center justify-center size-6 rounded-md text-text-disabled hover:text-text-tertiary hover:cursor-pointer transition-colors duration-100"
        >
          <icon :name="theme === 'dark' ? 'ph:sun' : 'ph:moon'" class="text-sm" />
        </button>
        <button
          type="button"
          aria-label="Help"
          @click="openHelp"
          class="flex items-center justify-center size-6 rounded-md text-text-disabled hover:text-text-tertiary hover:cursor-pointer transition-colors duration-100"
        >
          <icon name="ph:question" class="text-sm" />
        </button>
        <button
          type="button"
          aria-label="About"
          @click="showAbout = true"
          class="flex items-center justify-center size-6 rounded-md text-text-disabled hover:text-text-tertiary hover:cursor-pointer transition-colors duration-100"
        >
          <icon name="ph:info" class="text-sm" />
        </button>
      </div>
    </div>

    <!-- Search + Sort -->
    <div class="flex items-center gap-2 px-5 pb-3">
      <div class="relative flex-1">
        <icon
          name="ph:magnifying-glass"
          class="absolute left-2.5 top-1/2 -translate-y-1/2 text-sm text-text-tertiary"
        />
        <input
          type="text"
          placeholder="Search servers..."
          v-model="searchFilter"
          class="w-full bg-surface-1 border border-border rounded-md py-1.5 pl-8 pr-3 text-sm text-text-primary placeholder:text-text-disabled outline-none transition-colors duration-100 focus:border-border-focus focus:ring-1 focus:ring-accent/30"
        />
      </div>
      <button
        @click="refreshStatuses"
        data-tooltip="Refresh server status"
        class="flex items-center justify-center size-8 rounded-md border border-border bg-surface-1 text-text-tertiary hover:text-text-primary hover:cursor-pointer transition-colors duration-100"
      >
        <icon name="ph:arrow-clockwise" class="text-sm" />
      </button>
      <div class="relative">
        <button
          @click="showSortMenu = !showSortMenu"
          class="flex items-center justify-center size-8 rounded-md border border-border bg-surface-1 text-text-tertiary hover:text-text-primary hover:cursor-pointer transition-colors duration-100"
          :class="showSortMenu ? 'border-border-focus text-text-primary' : ''"
        >
          <icon name="ph:sort-ascending" class="text-sm" />
        </button>
        <Transition
          enter-active-class="transition duration-100 ease-out"
          enter-from-class="opacity-0 scale-95"
          enter-to-class="opacity-100 scale-100"
          leave-active-class="transition duration-75 ease-in"
          leave-from-class="opacity-100 scale-100"
          leave-to-class="opacity-0 scale-95"
        >
          <div
            v-if="showSortMenu"
            class="absolute right-0 top-full mt-1 z-50 w-44 bg-surface-1 border border-border rounded-md shadow-lg py-1"
          >
            <button
              v-for="option in ([
                { value: 'group', label: 'Group', icon: 'ph:folders' },
                { value: 'name', label: 'Name', icon: 'ph:sort-ascending' },
                { value: 'lastConnected', label: 'Last connected', icon: 'ph:clock' },
                { value: 'status', label: 'Status', icon: 'ph:circle-half' },
              ] as const)"
              :key="option.value"
              @click="sortBy = option.value"
              class="flex items-center gap-2 w-full px-3 py-1.5 text-xs hover:bg-surface-2 transition-colors duration-75 hover:cursor-pointer"
              :class="sortBy === option.value ? 'text-accent' : 'text-text-secondary'"
            >
              <icon :name="option.icon" class="text-sm" />
              {{ option.label }}
              <icon v-if="sortBy === option.value" name="ph:check-bold" class="text-xs ml-auto" />
            </button>
          </div>
        </Transition>
      </div>
    </div>

    <!-- Server list -->
    <div class="flex-1 overflow-y-auto px-5 pb-5" @click.self="deselectAll">
      <!-- No servers empty state -->
      <div
        v-if="!hasServers"
        class="flex flex-col items-center justify-center h-full text-center"
      >
        <icon name="ph:hard-drives" class="text-4xl text-text-disabled mb-3" />
        <p class="font-medium text-text-secondary">No servers yet</p>
        <p class="text-sm text-text-tertiary mt-1">Add a connection to get started.</p>
        <button
          class="mt-4 flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-md bg-accent text-white hover:bg-accent-hover hover:cursor-pointer transition-colors duration-100"
          @click="router.push('/connections/new-connection')"
        >
          <icon name="ph:plus-bold" class="text-xs" />
          Add Server
        </button>
      </div>

      <!-- No search results empty state -->
      <div
        v-else-if="!hasResults"
        class="flex flex-col items-center justify-center h-full text-center"
      >
        <icon name="ph:magnifying-glass" class="text-4xl text-text-disabled mb-3" />
        <p class="font-medium text-text-secondary">No results</p>
        <p class="text-sm text-text-tertiary mt-1">
          No servers matching "{{ searchFilter }}"
        </p>
      </div>

      <!-- Server groups (grouped mode) -->
      <div v-else-if="isGrouped" class="space-y-4" @click.self="deselectAll">
        <div
          v-for="[group, groupServers] of Object.entries(mappedServers || {})"
          :key="group"
          @click.self="deselectAll"
        >
          <button
            class="flex items-center gap-1.5 text-xs font-medium text-text-tertiary uppercase tracking-wider px-2 mb-1 hover:text-text-secondary transition-colors duration-100 hover:cursor-pointer"
            @click="toggleGroup(group)"
          >
            <icon
              name="ph:caret-right-bold"
              class="text-[10px] transition-transform duration-150"
              :class="collapsedGroups.has(group) ? '' : 'rotate-90'"
            />
            {{ group }}
            <span class="normal-case tracking-normal font-normal">({{ groupServers?.length ?? 0 }})</span>
          </button>

          <div v-if="!collapsedGroups.has(group)" class="space-y-px">
            <brief-server-info
              v-for="server in groupServers"
              :key="server.id"
              :server="server"
              :status="serverStatuses[server.id]"
              :web-admin="webAdmins[server.id]"
              :engine-version="engineVersions[server.id]"
              :selected="selectedServerId === server.id"
              @select="selectedServerId = server.id"
              @launch="handleLaunchClick(server)"
              @edit="openSettings(server)"
              @open-web-admin="openWebAdmin(server)"
            />
          </div>
        </div>
      </div>

      <!-- Flat sorted list -->
      <div v-else class="space-y-px" @click.self="deselectAll">
        <brief-server-info
          v-for="server in sortedServers"
          :key="server.id"
          :server="server"
          :status="serverStatuses[server.id]"
          :web-admin="webAdmins[server.id]"
          :engine-version="engineVersions[server.id]"
          :selected="selectedServerId === server.id"
          @select="selectedServerId = server.id"
          @launch="handleLaunchClick(server)"
          @edit="openSettings(server)"
          @open-web-admin="openWebAdmin(server)"
        />
      </div>
    </div>

    <!-- Bottom status bar -->
    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="translate-y-full opacity-0"
      enter-to-class="translate-y-0 opacity-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="translate-y-0 opacity-100"
      leave-to-class="translate-y-full opacity-0"
    >
      <div v-if="isLoading" class="flex-none border-t border-border bg-surface-1">
        <div class="h-0.5 bg-surface-2 overflow-hidden">
          <div class="h-full w-1/3 bg-accent rounded-full animate-[statusSlide_1.5s_ease-in-out_infinite]" />
        </div>
        <div class="flex items-center gap-2 px-4 py-2">
          <icon name="ph:circle-notch-bold" class="text-sm text-accent animate-spin flex-none" />
          <p class="text-xs text-text-secondary truncate">{{ progressMessage }}</p>
        </div>
      </div>
    </Transition>

    <!-- Launch error -->
    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="translate-y-full opacity-0"
      enter-to-class="translate-y-0 opacity-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="translate-y-0 opacity-100"
      leave-to-class="translate-y-full opacity-0"
    >
      <div v-if="launchError" class="absolute bottom-0 inset-x-0 bg-danger/10 border-t border-danger/30">
        <div class="flex items-center justify-between px-4 py-2">
          <p class="text-xs text-danger truncate">{{ launchError }}</p>
          <button @click="launchError = null" class="text-xs text-danger hover:text-text-primary hover:cursor-pointer ml-2 flex-none">Dismiss</button>
        </div>
      </div>
    </Transition>

    <!-- About modal -->
    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="opacity-0"
      enter-to-class="opacity-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="opacity-100"
      leave-to-class="opacity-0"
    >
      <div v-if="showAbout" class="absolute inset-0 z-[100] flex items-center justify-center bg-black/50" @click.self="showAbout = false">
        <div class="bg-surface-1 border border-border rounded-lg shadow-overlay w-80 p-5">
          <div class="flex items-center justify-between mb-4">
            <h2 class="font-semibold text-text-primary">About Launcher</h2>
            <button @click="showAbout = false" class="text-text-tertiary hover:text-text-primary hover:cursor-pointer">
              <icon name="ph:x" class="text-sm" />
            </button>
          </div>
          <div class="space-y-3 text-sm">
            <p class="text-text-secondary">Version {{ appVersion }}</p>
            <div class="space-y-1">
              <p class="text-text-secondary">Originally created by <span class="text-text-primary">Kiran Ayyagari</span></p>
              <p class="text-text-secondary">Modifications by <span class="text-text-primary">Diridium Technologies Inc.</span></p>
            </div>
            <p class="text-text-tertiary text-xs">Licensed under MPL-2.0</p>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>
