import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev proxy: the API runs on :8000, the UI on :5173. In production the
// built bundle is served statically and /v1 must reach the API by other means.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/v1": "http://127.0.0.1:8000",
      "/healthz": "http://127.0.0.1:8000",
    },
  },
});
