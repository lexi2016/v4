import { defineConfig } from "vitest/config";
import { resolve } from "node:path";
import vue from "@vitejs/plugin-vue";

export default defineConfig(({ mode }) => ({
  plugins: [
    ...(mode === "v4-candidate" ? [{
      name: "isolated-v4-api-namespace",
      enforce: "pre" as const,
      transformIndexHtml(html: string) {
        return html.replace("<title>V3.5</title>", "<title>V4</title>");
      },
      transform(source: string, id: string) {
        if (id.startsWith(resolve(__dirname, "src") + "/") && /\.(?:ts|vue)$/.test(id)) {
          const code = source.replaceAll("/api/v3/", "/api/v4/");
          if (code !== source) return { code, map: null };
        }
      },
    }] : []),
    vue(),
  ],
  test: { environment: "jsdom" },
  build: {
    rollupOptions: {
      input: {
        main: resolve(__dirname, "index.html"),
        dailyResearchCommand: resolve(__dirname, "daily-research-command/index.html"),
        managerSelection: resolve(__dirname, "manager-selection/index.html"),
      },
    },
  },
}));
