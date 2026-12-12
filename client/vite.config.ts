import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: true }, // the API's CORS allows exactly this origin
  // The 3D viewer chunk is three.js (~560 kB, ~140 kB gzipped). It loads lazily, only when a part is
  // opened, so it doesn't slow the first screen; the limit is raised just above it.
  build: { chunkSizeWarningLimit: 600 },
});
