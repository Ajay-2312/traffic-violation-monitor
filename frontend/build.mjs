import { cp, mkdir, writeFile } from 'node:fs/promises';

const api = new URL(process.env.TRAFFIC_API_BASE);
if (api.protocol !== 'https:' || api.pathname !== '/' || api.search || api.hash || api.username || api.password) {
  throw new Error('TRAFFIC_API_BASE must be the HTTPS origin of the Flask service');
}
await mkdir('dist', { recursive: true });
await cp('index.html', 'dist/index.html');
await cp('assets', 'dist/assets', { recursive: true });
await writeFile('dist/assets/config.js', 'window.TRAFFIC_API_BASE = ' + JSON.stringify(api.origin) + ';\n');
