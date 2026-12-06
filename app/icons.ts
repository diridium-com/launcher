// Copyright (c) Diridium Technologies Inc. All rights reserved.
// Licensed under the MPL-2.0 License. See LICENSE file in the project root.

import { defineComponent, h, type App } from "vue"
import { Icon, addCollection } from "@iconify/vue"
import phosphor from "virtual:phosphor-icons"

// `<icon name="ph:...">` everywhere in the app, rendered from the bundled
// collection (the list is in vite.config.ts), never fetched.
export function registerIcons(app: App) {
  addCollection(phosphor)
  app.component(
    "icon",
    defineComponent({
      props: { name: { type: String, required: true } },
      setup: (props) => () => h(Icon, { icon: props.name }),
    }),
  )
}
