import { build } from 'esbuild'
import { readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const root = new URL('../', import.meta.url)
const read = path => readFile(new URL(path, root), 'utf8')
const output = new URL('../api/resources/recent_library_additions.html', root)
const template = await read('mcp-apps/recent_library_additions.html')
const { outputFiles } = await build({
  absWorkingDir: fileURLToPath(root),
  entryPoints: ['mcp-apps/recent_library_additions.ts'],
  bundle: true, write: false, platform: 'browser', format: 'iife', target: 'es2020',
  minify: true, drop: ['console'], legalComments: 'inline',
  supported: { 'inline-script': true },
})
const notices = await Promise.all(['@modelcontextprotocol/ext-apps', 'zod'].map(
  name => read(`node_modules/${name}/LICENSE`)))
const script = `/*! Bundled MCP Apps and Zod licenses\n${notices.join('\n')} */\n${outputFiles[0].text}`
const marker = '/* WIDGET */'
if (template.split(marker).length !== 2 || /<\/script/i.test(script)) throw Error('Unsafe widget template')
const html = template.replace(marker, () => script)
if (process.argv.includes('--check')) {
  if (html !== await readFile(output, 'utf8')) throw Error('Stale widget. Run npm run build:mcp-apps')
} else {
  await writeFile(output, html)
}
