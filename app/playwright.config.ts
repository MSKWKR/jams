import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: 'e2e',
  outputDir: 'test-results/artifacts',
  forbidOnly: !!process.env.CI,
  use: { baseURL: 'http://127.0.0.1:4186', trace: 'retain-on-failure' },
  webServer: [
    {
      command: 'python3 -m http.server 4186 --bind 127.0.0.1 --directory test-results/demo',
      url: 'http://127.0.0.1:4186',
      stdout: 'ignore',
      stderr: 'ignore',
    },
    {
      command: 'cd ../server && uv run --frozen python -m tests.browser_server',
      url: 'http://127.0.0.1:8186/health',
    },
  ],
})
