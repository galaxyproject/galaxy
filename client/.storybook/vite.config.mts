import { resolve } from "node:path";

import { defineConfig } from "vite";

import appViteConfig from "../vite.config.mjs";

const clientDir = resolve(import.meta.dirname, "..");

// Only make sense for the Galaxy-served app.
const APP_ONLY_PLUGINS = ["galaxy-dev-server", "vite-plugin-build-metadata", "vite-plugin-galaxy-entry-loader"];

const storyAliasesPlugin = {
    name: "galaxy-story-aliases",
    // Vite prefers the aliases of the config hook that runs last, and these replace ones
    // from the app's plugins and from Storybook's vue-template-compilation plugin.
    enforce: "post" as const,
    config: () => ({
        resolve: {
            alias: [
                // The compat build the app runs on, but the full one (as in vitest.config.mts),
                // so story decorators may use templates.
                { find: /^vue$/, replacement: resolve(clientDir, "node_modules/@vue/compat/dist/vue.esm-bundler.js") },
                // The app picks its build config by NODE_ENV; stories have no Galaxy build behind them.
                { find: /^config$/, replacement: resolve(clientDir, "src/config/testing.js") },
            ],
        },
    }),
};

/**
 * The app's vite.config.mjs, adapted to serve stories. Storybook starts from it (main.ts),
 * and so does the vitest project that runs stories as tests (vitest.storybook.config.mts).
 */
export default defineConfig((env) => {
    // "serve", as for the dev server, so galaxy-api-client resolves to its source.
    // The app's build output and its proxy to a Galaxy server don't apply to stories.
    const { build: _build, server: _server, ...config } = appViteConfig({ ...env, command: "serve" });
    return {
        ...config,
        plugins: [...config.plugins.filter((plugin) => !APP_ONLY_PLUGINS.includes(plugin.name)), storyAliasesPlugin],
    };
});
