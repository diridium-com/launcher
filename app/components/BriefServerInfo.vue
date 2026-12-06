<script setup lang="ts">
import { LandingScreenServerStatus } from "~/enums"
import { ref, computed, watch } from "vue"
import type { Connection, WebAdmin } from "~/types"
import { invoke } from "@tauri-apps/api/core"

const avatarColors = [
  "bg-blue-600",
  "bg-emerald-600",
  "bg-violet-600",
  "bg-amber-600",
  "bg-rose-600",
  "bg-cyan-600",
]

const props = defineProps<{
  server: Connection
  selected: boolean
  status?: LandingScreenServerStatus
  // Set when the engine serves the web administrator itself; shows its button
  // and its version.
  webAdmin?: WebAdmin | null
  // The engine's version from the list's status check; shown on the row.
  engineVersion?: string | null
}>()

const emit = defineEmits(["select", "launch", "edit", "open-web-admin"])

const avatarColor = computed(() => {
  let hash = 0
  for (let i = 0; i < props.server.name.length; i++) {
    hash = props.server.name.charCodeAt(i) + ((hash << 5) - hash)
  }
  return avatarColors[Math.abs(hash) % avatarColors.length]
})

const formatRelativeTime = (timestamp: number | null): string => {
  if (!timestamp) return ""
  const diff = Date.now() - timestamp
  const seconds = Math.floor(diff / 1000)
  const minutes = Math.floor(seconds / 60)
  const hours = Math.floor(minutes / 60)
  const days = Math.floor(hours / 24)

  if (seconds < 60) return "just now"
  if (minutes < 60) return `${minutes}m ago`
  if (hours < 24) return `${hours}h ago`
  if (days < 7) return `${days}d ago`
  if (days < 30) return `${Math.floor(days / 7)}w ago`
  return `${Math.floor(days / 30)}mo ago`
}

const lastConnectedLabel = computed(() => formatRelativeTime(props.server.lastConnected))

// Chosen admin icon for this connection; null (no selection) keeps the
// initials avatar rather than showing every row with the default icon.
const iconSrc = ref<string | null>(null)
watch(
  () => props.server.iconPath,
  async (p) => {
    if (!p) {
      iconSrc.value = null
      return
    }
    try {
      iconSrc.value = await invoke<string>("get_connection_icon", { icon_path: p })
    } catch {
      iconSrc.value = null
    }
  },
  { immediate: true },
)

const currentStatus = computed(() => props.status ?? LandingScreenServerStatus.PENDING)
const isAvailable = computed(() => currentStatus.value === LandingScreenServerStatus.AVAILABLE)
</script>

<template>
  <div
    class="flex items-center justify-between rounded-md px-2 py-1.5 transition-colors duration-[120ms] hover:cursor-pointer group"
    :class="selected ? 'bg-surface-2' : 'hover:bg-surface-2'"
    @click="emit('select')"
    @dblclick="emit('launch')"
  >
    <section class="flex-1 flex items-center gap-3 min-w-0">
      <img v-if="iconSrc" :src="iconSrc" class="flex-none size-8 rounded-md" :alt="`${server.name} icon`" />
      <div
        v-else
        class="flex-none flex items-center justify-center font-semibold text-white size-8 rounded-md text-xs"
        :class="avatarColor"
      >
        {{ server.name.replace(/\s/g, "").substring(0, 2) }}
      </div>

      <div class="min-w-0 flex-1">
        <div class="flex items-center justify-between gap-2">
          <p class="font-medium text-sm text-text-primary truncate">{{ server.name }}</p>
          <span v-if="lastConnectedLabel" class="flex-none text-xs text-text-tertiary">{{ lastConnectedLabel }}</span>
        </div>
        <p class="text-xs text-text-secondary flex items-center gap-1.5">
          <span
            class="inline-block size-1.5 rounded-full flex-none"
            :class="{
              'bg-status-available': currentStatus === LandingScreenServerStatus.AVAILABLE,
              'bg-status-unavailable': currentStatus === LandingScreenServerStatus.UNAVAILABLE,
              'bg-status-pending animate-pulse': currentStatus === LandingScreenServerStatus.PENDING,
            }"
          />
          <span class="truncate">{{ server.address }}</span>
          <template v-if="server.username">
            <span class="text-text-disabled">·</span>
            <span class="flex-none text-text-tertiary">{{ server.username }}</span>
          </template>
          <!-- Right-aligned under the time, so versions line up down the list. -->
          <span v-if="engineVersion || webAdmin" class="ml-auto flex-none flex items-center gap-1 text-text-tertiary">
            <span v-if="engineVersion">{{ engineVersion }}</span>
            <span v-if="engineVersion && webAdmin" class="text-text-disabled">·</span>
            <template v-if="webAdmin">
              <icon name="ph:globe" class="text-xs" />
              <span class="sr-only">web admin </span>
              <span>{{ webAdmin.version }}</span>
            </template>
          </span>
        </p>
      </div>
    </section>

    <div class="flex-none flex items-center gap-1 ml-2">
      <!-- A double click here would also reach the row and launch, hence
           dblclick.stop. Its second click (detail 2) is ignored so it opens one
           browser tab, not two; keyboard presses report detail 0. -->
      <button
        v-if="webAdmin"
        type="button"
        :aria-label="`Open the web admin for ${server.name}`"
        data-tooltip="Open web admin"
        data-tooltip-side="left"
        @click.stop="(e: MouseEvent) => { if (e.detail < 2) emit('open-web-admin') }"
        @dblclick.stop
        class="flex items-center justify-center size-7 rounded-md hover:bg-surface-3 text-text-tertiary hover:text-text-primary transition-all duration-100 hover:cursor-pointer"
      >
        <icon name="ph:globe" class="text-sm" />
      </button>
      <!-- Keeps the column width the same on every row, so the versions line up. -->
      <span v-else class="size-7" aria-hidden="true" />
      <button
        type="button"
        :aria-label="`Launch ${server.name}`"
        @click.stop="emit('launch')"
        class="flex items-center justify-center size-7 rounded-md transition-all duration-100"
        :class="isAvailable
          ? 'hover:bg-surface-3 text-accent hover:text-accent-hover hover:cursor-pointer'
          : 'text-text-disabled cursor-default'"
      >
        <icon name="ph:play-fill" class="text-sm" />
      </button>
      <button
        type="button"
        :aria-label="`Edit ${server.name}`"
        @click.stop="emit('edit')"
        class="flex items-center justify-center size-7 rounded-md hover:bg-surface-3 text-text-tertiary hover:text-text-primary transition-all duration-100 hover:cursor-pointer"
      >
        <icon name="ph:pencil-simple" class="text-sm" />
      </button>
    </div>
  </div>
</template>
