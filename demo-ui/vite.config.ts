import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The browser only talks to Vite; Vite forwards API calls to `semgen serve` on loopback, so no CORS is needed and
// the API sees a loopback peer (POST /v1/construct is loopback-only, D-8.7).
const API = process.env.SEMGEN_API ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    proxy: { "/v1": API, "/ready": API, "/health": API },
  },
});
