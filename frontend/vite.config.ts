import { defineConfig, loadEnv } from "vite";
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const target = env.CITYLENS_BACKEND_PROXY || "http://127.0.0.1:8080";
  return {
    server: { proxy: {
      "/api": target, "/health": target, "/mock": target,
      "/media": target,
      "/coverage-engine": {
        target: env.CITYLENS_COVERAGE_PROXY || "http://127.0.0.1:8765",
        rewrite: path => path.replace(/^\/coverage-engine/, ""),
      },
    } },
  };
});
