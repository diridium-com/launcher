<script setup lang="ts">
import { ref, onMounted } from "vue"
import { getCurrentWebviewWindow } from "@tauri-apps/api/webviewWindow"
import ConsoleLog from "~/components/ConsoleLog.vue"
import { useConsoleTheme } from "~/composables/useConsoleTheme"
import { useTheme } from "~/composables/useTheme"
import { useZoom } from "~/composables/useZoom"

useZoom()
const { init: initTheme } = useTheme()
const { init: initConsoleTheme } = useConsoleTheme()

// Console windows load the same SPA as the main window; switch the view based
// on the window label (set by the Rust WebviewWindowBuilder as "console-<id>").
const isConsoleWindow = ref(false)
try {
  isConsoleWindow.value = getCurrentWebviewWindow().label.startsWith("console-")
} catch {
  // not running inside a Tauri webview; treat as the main window
}

onMounted(() => {
  // The console window owns its theme independently of the main window.
  if (isConsoleWindow.value) initConsoleTheme()
  else initTheme()
  document.addEventListener("contextmenu", (e) => e.preventDefault())
})
</script>

<template>
  <console-log v-if="isConsoleWindow" />
  <!-- Pages load with top-level await, hence Suspense; "slide" is in main.css. -->
  <router-view v-else v-slot="{ Component }">
    <template v-if="Component">
      <transition name="slide" mode="out-in">
        <suspense>
          <component :is="Component" class="h-screen overflow-hidden" />
        </suspense>
      </transition>
    </template>
  </router-view>
</template>
