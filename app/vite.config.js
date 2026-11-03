import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The dev server needs inline scripts (React fast refresh); the built app doesn't, so its CSP forbids them:
// even if some HTML slipped through the sanitizer, it could not run code.
const strictCsp = {
  name: 'strict-csp',
  apply: 'build',
  transformIndexHtml: (html) => html.replace("script-src 'self' 'unsafe-inline'", "script-src 'self'"),
};

export default defineConfig({
  plugins: [react(), strictCsp],
  base: './',
  server: { port: 5173, strictPort: true },
});
