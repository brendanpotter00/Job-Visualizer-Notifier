// The frontend of an e2e section: the app on a Vite dev server, which also runs the
// real api/*.ts functions through the rewrites of vercel.json, as `./local up` does.
// Started by e2e/run.sh, which hands over the whole environment: see dev/local/e2e.py.
import react from '@vitejs/plugin-react';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import { vercelFunctions } from '../../../dev/local/vercel_functions';
import { stripAnalytics } from '../../../src/frontend/stripAnalytics';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const env = (name: string): string => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set: start this with e2e/run.sh`);
  return value;
};

export default defineConfig({
  root: path.join(repo, 'src/frontend'),
  // An empty folder, so that no .env.local is read.
  envDir: env('E2E_VITE_ENV_DIR'),
  // One per section: two that share a cache rebuild it under each other.
  cacheDir: env('E2E_VITE_CACHE_DIR'),
  plugins: [vercelFunctions({ repo, backend: env('E2E_BACKEND_URL') }), stripAnalytics(), react()],
  server: {
    host: '127.0.0.1',
    port: Number(new URL(env('E2E_FRONTEND_URL')).port),
    strictPort: true,
    open: false,
  },
});
