import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
const testProxy = process.env.BOOKFACTORY_TEST_PROXY;
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { '/api': testProxy || 'http://localhost:8000' },
    hmr: testProxy ? false : undefined,
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules') && (id.includes('@tiptap') || id.includes('prosemirror')))
            return 'editor-vendor';
        },
      },
    },
  },
});
