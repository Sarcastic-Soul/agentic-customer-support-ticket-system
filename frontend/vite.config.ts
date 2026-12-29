import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Where the backend runs. Set API_PROXY_TARGET if port 8000 is taken.
const API = process.env.API_PROXY_TARGET ?? "http://localhost:8000";

// https://vite.dev/config/
export default defineConfig({
  plugins: [tanstackRouter({ target: "react", autoCodeSplitting: true }), react(), tailwindcss()],
  server: {
    // Playwright writes traces and its HTML report while tests run; watching
    // them makes Vite reload every open page mid-test.
    watch: { ignored: ["**/playwright-report/**", "**/test-results/**"] },
    proxy: {
      "/api": API,
      "/dev": API,
      "/channels": {
        target: API.replace(/^http/, "ws"),
        ws: true,
      },
    },
  },
});
