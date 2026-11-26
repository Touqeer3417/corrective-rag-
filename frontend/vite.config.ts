/// <reference types="vitest/config" />
import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  // Where `vite dev` forwards /api requests. The browser then talks to a single origin, exactly as it
  // does behind Nginx in production, so the dev setup needs no CORS configuration.
  const apiProxyTarget = env.DEV_API_PROXY_TARGET || 'http://localhost:8000';

  return {
    plugins: [react()],

    server: {
      port: 5173,
      host: true,
      proxy: {
        '/api': { target: apiProxyTarget, changeOrigin: true },
      },
      // Pre-transform the entry files at server start so the first browser request isn't
      // waiting on (or racing with) on-demand compilation.
      warmup: {
        clientFiles: ['./src/main.tsx', './src/App.tsx', './src/pages/*.tsx'],
      },
    },

    preview: {
      port: 4173,
      host: true,
      proxy: {
        '/api': { target: apiProxyTarget, changeOrigin: true },
      },
    },

    // Pre-bundle every dependency up front. If Vite discovers one late it re-optimizes and the page hits
    // "504 Outdated Optimize Dep" / a blank screen until you refresh a couple of times (dev only).
    optimizeDeps: {
      include: ['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime', 'react/jsx-dev-runtime', 'react-router-dom', 'lucide-react', 'axios', 'zustand'],
    },

    build: {
      target: 'es2020',
      sourcemap: false, // do not ship source maps publicly; upload them to your error tracker instead
      cssCodeSplit: true,
      chunkSizeWarningLimit: 400,
      rollupOptions: {
        output: {
          // Stable vendor chunks cache well across deploys and keep the entry chunk small.
          manualChunks: {
            react: ['react', 'react-dom', 'react-router-dom'],
            vendor: ['axios', 'zustand'],
          },
        },
      },
    },

    test: {
      environment: 'jsdom',
      globals: true,
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}'],
      css: false,
      restoreMocks: true,
    },
  };
});
