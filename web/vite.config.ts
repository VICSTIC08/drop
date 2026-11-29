import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// While developing, the page runs on its own port and forwards API calls to the
// backend on port 8000. In production the backend serves the built page itself,
// so page and API share one address and no forwarding is needed.
const api = ["/drops", "/reservations", "/orders", "/healthz"];

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(api.map((path) => [path, "http://localhost:8000"])),
  },
});
