/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // Relative asset URLs: the same build is served at "/" (live) and "/replay/" (TLE_ENGINE=live+lake).
  base: "./",
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/replay/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
  // the MapLibre chunk (~815 kB) is lazy-loaded by the Map tab only
  build: { outDir: "dist", emptyOutDir: true, chunkSizeWarningLimit: 900 },
  test: { environment: "node", include: ["src/**/*.test.ts", "src/**/*.test.tsx"] },
});
