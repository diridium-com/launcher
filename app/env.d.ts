// The icon collection vite.config.ts builds (phosphorIcons).
declare module "virtual:phosphor-icons" {
  import type { IconifyJSON } from "@iconify/vue"
  const collection: IconifyJSON
  export default collection
}
