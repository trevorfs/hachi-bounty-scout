import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Build output goes to ../static so the Python agent can serve it on a
// Sprite or Fly Machine with no Node runtime present.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../static",
    emptyOutDir: true,
    assetsDir: "assets",
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8080",
    },
  },
});
