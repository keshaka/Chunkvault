import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // Keeps light-dark() as it is; the replacement for older browsers breaks the dark viewer.
  build: { cssTarget: ["chrome123", "firefox120", "safari17.5"] },
  server: {
    // Does what nginx does in the container.
    proxy: {
      "/api": {
        target: process.env.API_URL ?? "http://localhost:8000",
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
  test: { environment: "jsdom", setupFiles: "src/test-setup.ts" },
});
