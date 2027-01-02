// The frontend of the local stack. Same app, same plugins, plus the live site's
// Vercel side (vercel_functions.ts) and the pages under /__local. Started by
// `./local up`, which hands over the whole environment: see environment.py.
import react from '@vitejs/plugin-react';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import { stripAnalytics } from '../../src/frontend/stripAnalytics';
import { localPages } from './local_pages';
import { vercelFunctions } from './vercel_functions';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const env = (name: string): string => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set: start this with ./local up`);
  return value;
};
const runDir = env('LOCAL_RUN_DIR');
const backend = env('LOCAL_BACKEND_URL');

export default defineConfig({
  root: path.join(repo, 'src/frontend'),
  // An empty folder, so that no .env.local is read.
  envDir: path.join(runDir, 'cwd'),
  cacheDir: path.join(runDir, 'vite'),
  plugins: [
    localPages({
      backend,
      internalKey: env('INTERNAL_API_KEY'),
      signInHost: env('VITE_AUTH0_DOMAIN'),
      outbox: path.join(runDir, 'outbox'),
    }),
    vercelFunctions({ repo, backend }),
    stripAnalytics(),
    react(),
  ],
  server: {
    host: '127.0.0.1',
    port: Number(env('LOCAL_FRONTEND_PORT')),
    strictPort: true,
    open: false,
  },
});
