import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({mode})=>{
 const target=loadEnv(mode,'.','ANNOTATOR_').ANNOTATOR_API_TARGET||'http://127.0.0.1:8080';
 return {
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": target,
      "/ws": { target: target.replace(/^http/,'ws'), ws: true },
    },
  },
};});
