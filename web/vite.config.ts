import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { demo5218 } from "./demo5218";
import { threeRuntime } from "./three-runtime-plugin";
import { defineConfig } from "vite";

export default defineConfig({
  appType: "spa",
  envDir: process.env.EDUMIND_DAILY_5218 === "1" ? false : undefined,
  plugins: [vue(), threeRuntime(), demo5218()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    proxy: {
      "/api": {
        target: process.env.EDUMIND_API_PROXY_TARGET ?? "http://127.0.0.1:8000",
        // The API verifies Origin against its received Host for CSRF protection.
        // Keep the browser Host when forwarding through the development proxy.
        changeOrigin: false,
      },
    },
  },
});
