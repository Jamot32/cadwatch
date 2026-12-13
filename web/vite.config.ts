import { defineConfig } from 'vite'
import { createReadStream, existsSync, readFileSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { sep } from 'node:path'

const fixtures = fileURLToPath(new URL('../fixtures', import.meta.url))
export default defineConfig({
  base: './',
  build: { license: { fileName: 'licenses.md' }, chunkSizeWarningLimit: 900 },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': 'http://127.0.0.1:7878' },
  },
  plugins: [
    {
      name: 'bundled-font-licenses',
      generateBundle() {
        for (const font of ['@fontsource-variable/inter', '@fontsource/jetbrains-mono']) {
          this.emitFile({
            type: 'asset',
            fileName: `licenses/${font.split('/')[1]}.txt`,
            source: readFileSync(`node_modules/${font}/LICENSE`),
          })
        }
      },
    },
    {
      name: 'local-cadwatch-fixtures',
      configureServer(server) {
        server.middlewares.use('/fixtures', (req, res) => {
          const pathname = new URL(req.url!, 'http://localhost').pathname
          const file = fixtures + pathname
          if (
            !/^\/(api\/.*\.(json|glb|txt)|events\.jsonl)$/.test(pathname) ||
            !existsSync(file) ||
            !realpathSync(file).startsWith(realpathSync(fixtures) + sep)
          ) {
            res.writeHead(404).end()
            return
          }
          res.setHeader('Content-Type', file.endsWith('.glb') ? 'model/gltf-binary' : 'text/plain')
          createReadStream(file)
            .on('error', () => res.destroy())
            .pipe(res)
        })
      },
    },
  ],
})
