import {defineConfig} from 'vite'
import vue from '@vitejs/plugin-vue'
import istanbul from 'vite-plugin-istanbul'
const coverage=process.env.OFFERLOOP_COVERAGE==='1'
export default defineConfig({plugins:[vue(),...(coverage?[istanbul({include:['src/**/*.vue','src/**/*.ts'],exclude:['node_modules/**','**/*.spec.ts','vite.config.ts','playwright.config.ts'],extension:['.vue','.ts'],forceBuildInstrument:true})]:[])],build:{sourcemap:coverage}})
