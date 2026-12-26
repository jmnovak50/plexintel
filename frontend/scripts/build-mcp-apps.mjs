import { build } from 'esbuild'
import { readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const root = new URL('../', import.meta.url)
const read = path => readFile(new URL(path, root), 'utf8')
const apps = [
  ['recent_library_additions', 'PlexIntel recent library additions'],
  ['watch_statistics', 'PlexIntel watch statistics'],
  ['recommendations', 'PlexIntel recommendations'],
]

async function bundle(name, title) {
  const output = new URL(`../api/resources/${name}.html`, root)
  const recent = name === 'recent_library_additions'
  const template = (await read(`mcp-apps/${recent ? name : 'private'}.html`))
    .replace('/* SHARED */', await read('mcp-apps/shared.css'))
    .replace('/* PRIVATE */', recent ? '' : await read('mcp-apps/private.css'))
    .replaceAll('APP_TITLE', title)
  const { outputFiles } = await build({
    absWorkingDir: fileURLToPath(root),
    entryPoints: [`mcp-apps/${name}.ts`],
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
    if (html !== await readFile(output, 'utf8')) throw Error(`Stale ${name}. Run npm run build:mcp-apps`)
  } else {
    await writeFile(output, html)
  }
}

for (const app of apps) await bundle(...app)
