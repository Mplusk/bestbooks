import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig({ plugins: [react()], server: { proxy: { '/api': process.env.BOOKFACTORY_TEST_PROXY || 'http://localhost:8000' } } });
