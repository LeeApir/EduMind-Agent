import { createApp } from "vue";
import { createPinia } from "pinia";
import { createWebHistory, RouterView } from "vue-router";

import { createWorkspaceRouter } from "./router";
import "./styles.css";

const router = createWorkspaceRouter(createWebHistory());
createApp(RouterView).use(createPinia()).use(router).mount("#app");
