import {defineConfig} from '@playwright/test'
export default defineConfig({
  testDir:'./tests',
  testIgnore:'**/*.test.mjs',
  use: {channel:'msedge',headless:true},
  timeout:45000,
  outputDir:'../../tmp/browser-results',
  webServer:{
    cwd:'../..',
    command:process.platform==='win32'?'offerloop\\.venv\\Scripts\\python.exe -m offerloop.tests.browser_server':'offerloop/.venv/bin/python -m offerloop.tests.browser_server',
    port:38179,
  }
})
