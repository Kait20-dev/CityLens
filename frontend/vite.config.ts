import { defineConfig } from 'vite';

export default defineConfig({
  server: {
    proxy: {
      '/api/v1': 'http://127.0.0.1:8080',
      '/mock/telemetry': 'http://127.0.0.1:8080',
    },
  },
});
