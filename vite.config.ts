import { createRequire } from "node:module"
import { readdirSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { defineConfig, type Plugin } from "vite"
import vue from "@vitejs/plugin-vue"
import tailwindcss from "@tailwindcss/vite"

// Every Phosphor icon the app's code names: each "ph:<name>" string in app/, found
// when the build starts and bundled, so icons render offline with no runtime fetch
// to the Iconify API (which the app's CSP connect-src forbids). A name the Phosphor
// set doesn't have fails the build. A name chosen at runtime must still appear in
// app/ as a whole "ph:<name>" string, as the theme toggle's sun and moon do. In
// `npm run dev`, restart the dev server after naming a new icon.
function usedIcons(): string[] {
  const names = new Set<string>()
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) walk(path)
      else if (/\.(vue|ts)$/.test(entry.name)) {
        for (const m of readFileSync(path, "utf8").matchAll(/\bph:[a-z0-9-]+/g)) names.add(m[0])
      }
    }
  }
  walk(fileURLToPath(new URL("./app", import.meta.url)))
  return [...names].sort()
}

// Serves `virtual:phosphor-icons`: an Iconify collection holding only the icons
// usedIcons() finds, cut from @iconify-json/ph at build time.
function phosphorIcons(): Plugin {
  const id = "virtual:phosphor-icons"
  const resolved = "\0" + id
  return {
    name: "phosphor-icons",
    resolveId: (source) => (source === id ? resolved : null),
    load(loadId) {
      if (loadId !== resolved) return null
      const file = createRequire(import.meta.url).resolve("@iconify-json/ph/icons.json")
      const all = JSON.parse(readFileSync(file, "utf8"))
      const icons: Record<string, unknown> = {}
      const aliases: Record<string, { parent: string }> = {}
      for (const full of usedIcons()) {
        const name = full.replace(/^ph:/, "")
        if (all.icons[name]) {
          icons[name] = all.icons[name]
        } else if (all.aliases?.[name] && all.icons[all.aliases[name].parent]) {
          aliases[name] = all.aliases[name]
          icons[all.aliases[name].parent] = all.icons[all.aliases[name].parent]
        } else {
          throw new Error(`Phosphor icon not found: ${full}`)
        }
      }
      const subset = { prefix: all.prefix, width: all.width, height: all.height, icons, aliases }
      return `export default ${JSON.stringify(subset)}`
    },
  }
}

export default defineConfig({
  plugins: [vue(), tailwindcss(), phosphorIcons()],

  resolve: {
    alias: { "~": fileURLToPath(new URL("./app", import.meta.url)) },
  },

  clearScreen: false,
  // TAURI_ENV_ is what the Tauri CLI sets. A bare TAURI_ would also match
  // TAURI_SIGNING_PRIVATE_KEY if one were ever set for a build.
  envPrefix: ["VITE_", "TAURI_ENV_"],

  server: {
    // tauri.conf.json's devUrl.
    port: 3000,
    strictPort: true,
    host: true,
  },

  // Where Nuxt wrote it before, so tauri.conf.json's frontendDist and
  // anything pointing at it keep working.
  build: {
    outDir: ".output/public",
    emptyOutDir: true,
  },

  // Pre-bundle the Tauri modules so Vite doesn't discover them mid-load and
  // force a reload (which surfaces as a transient 500 in the webview on the
  // first dev launch after they were added).
  optimizeDeps: {
    include: [
      "@tauri-apps/api/core",
      "@tauri-apps/api/webviewWindow",
      "@tauri-apps/plugin-dialog",
      "@tauri-apps/plugin-clipboard-manager",
    ],
  },
})
