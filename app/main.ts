// Copyright (c) Diridium Technologies Inc. All rights reserved.
// Licensed under the MPL-2.0 License. See LICENSE file in the project root.

import { createApp } from "vue"
import App from "./app.vue"
import { router } from "./router"
import { registerIcons } from "./icons"
import "./assets/css/main.css"

const app = createApp(App)
app.use(router)
registerIcons(app)
app.mount("#app")
