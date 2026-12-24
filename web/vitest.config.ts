import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { threeRuntime } from "./three-runtime-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [vue(), threeRuntime()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  test: { environment: "jsdom", include: ["tests/**/*.spec.ts"] },
});
