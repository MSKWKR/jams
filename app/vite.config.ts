import react from '@vitejs/plugin-react'
import { VitePWA } from 'vite-plugin-pwa'
import { defineConfig } from 'vitest/config'

export default defineConfig(({ mode }) => {
  const demo = mode === 'demo'
  return {
    base: demo ? './' : '/',
    plugins: [
      react(),
      {
        name: 'jams-csp',
        apply: 'build',
        transformIndexHtml: () => [
          {
            tag: 'meta',
            injectTo: 'head-prepend',
            attrs: {
              'http-equiv': 'Content-Security-Policy',
              content:
                "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; form-action 'none'; connect-src " +
                (demo ? "'none'" : "'self'"),
            },
          },
        ],
      },
      VitePWA({
        registerType: 'autoUpdate',
        manifest: {
          name: demo ? 'JAMS Demo' : 'JAMS',
          short_name: 'JAMS',
          display: 'standalone',
          id: './',
          start_url: './',
          scope: './',
          theme_color: '#ffffff',
          background_color: '#ffffff',
          icons: [192, 512].map((size) => ({
            src: 'icon-' + size + '.png',
            sizes: size + 'x' + size,
            type: 'image/png',
          })),
        },
        workbox: {
          globPatterns: ['**/*.{js,css,html,png,woff2,webp,webmanifest}'],
          navigateFallbackDenylist: [/^\/(api\/|rest\/|health$)/],
        },
      }),
    ],
    server: { proxy: demo ? undefined : { '/api': 'http://127.0.0.1:8000' } },
    test: { include: ['src/**/*.test.ts'] },
  }
})
