/// <reference types="vitest" />
import vue from "@vitejs/plugin-vue";
import path from "path";
import { fileURLToPath } from "url";
import { defineConfig } from "vite";

import { i18nPlugin } from "./tests/vitest/test-plugin";
import { yamlPlugin } from "./tests/vitest/yaml-plugin";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

// List of modules that need to be transformed
const modulesToTransform = [
    "axios",
    "bootstrap-vue",
    "portal-vue",
    "pretty-bytes",
    "@fortawesome",
    "ro-crate-zip-explorer",
    "yaml",
    // Vitest treats node_modules packages as SSR-external by default, which
    // resolves their own `import ... from "vue"` via plain Node resolution
    // instead of the `vue: "@vue/compat"` alias below. That gives these
    // packages a second, separate Vue module instance -- so a ref they create
    // (test-utils' app/renderer, a Pinia store's state, vue-router's route)
    // tracks dependents through a different reactivity graph than the one
    // components render with, and mutating it never triggers a re-render even
    // though reads see the new value. Inlining them routes their "vue" import
    // through the same alias as everything else.
    "@vue/test-utils",
    "vue-router",
    "pinia",
    "@pinia/testing",
    // @vueuse reaches Vue through vue-demi's `export * from "vue"`.
    "vue-demi",
    "@vueuse",
    // Icons call `inject()`, which only finds the rendering component through
    // the same Vue instance.
    "@lucide/vue",
    // The `vue` alias below points at compat's ESM build; inline it too so it's
    // one transformed module (with plugin-vue's feature-flag defines) rather
    // than a second copy Node loads on its own.
    "@vue/compat",
];

export default defineConfig({
    plugins: [
        vue({
            template: {
                compilerOptions: {
                    // Match the app build, see vite.config.mjs.
                    comments: false,
                    compatConfig: {
                        MODE: 3,
                    },
                },
            },
        }),
        i18nPlugin(),
        yamlPlugin(),
    ],
    test: {
        globals: false,
        environment: "happy-dom",
        setupFiles: ["./tests/vitest/setup.ts"],
        environmentOptions: {
            happyDOM: {
                url: "http://localhost/",
                // happy-dom 21 disables iframe loading by default; visualization tests read iframe documents.
                settings: { enableIframePageLoading: true },
            },
        },
        coverage: {
            provider: "v8",
            reporter: ["text", "json", "html"],
            exclude: [
                "node_modules/",
                "tests/",
                "dist/",
                "**/*.d.ts",
                "**/*.test.{js,ts}",
                "**/mock*.{js,ts}",
                "**/__mocks__/",
            ],
        },
        // Transform modules that need it
        server: {
            deps: {
                inline: modulesToTransform,
            },
        },
        // Use thread pool for faster test execution
        pool: "threads",
        // Test file patterns
        include: ["src/**/*.test.{js,ts}", "tests/vitest/**/*.test.{js,ts}", "packages/*/src/**/*.test.{js,ts}"],
        // Exclude patterns
        exclude: ["node_modules", "dist", "**/dist/**"],
        // "unit" is this config, in happy-dom. "storybook" runs every story in a real
        // browser; it builds on the app's vite.config.mjs instead of this file.
        projects: [{ extends: true, test: { name: "unit" } }, "./vitest.storybook.config.mts"],
    },
    resolve: {
        alias: {
            // galaxy-ui resolves through the workspace symlink and its exports
            // map, so it needs no alias entry here.
            // Vue Test Utils adapter - wraps mount/shallowMount to handle old v1 patterns
            "@vue/test-utils": path.resolve(__dirname, "./tests/vitest/__mocks__/vue-test-utils-adapter.ts"),
            // Vue Router adapter - provides both VR3 (default export, constructor) and VR4 APIs
            "vue-router": path.resolve(__dirname, "./tests/vitest/__mocks__/vue-router-adapter.ts"),
            // Use @vue/compat for Vue 3 compatibility mode. Point at its ESM build:
            // the package's Node entry is CJS, which re-export-all modules like
            // vue-demi can't see through. The full build, since some tests
            // compile templates at runtime.
            vue: path.resolve(__dirname, "node_modules/@vue/compat/dist/vue.esm-bundler.js"),
            // Use ESM version of bootstrap-vue so Vite can transform its imports
            "bootstrap-vue": path.resolve(__dirname, "node_modules/bootstrap-vue/esm/index.js"),
            // vue-fontawesome's Node entry is CJS, whose require("vue") loads a second Vue
            // instance, so icons never re-render. Its ESM build imports the aliased Vue.
            "@fortawesome/vue-fontawesome": path.resolve(
                __dirname,
                "node_modules/@fortawesome/vue-fontawesome/index.es.js",
            ),
            // @lucide/vue's Node entry is CJS too, whose `require("vue")` skips the `vue` alias.
            "@lucide/vue": path.resolve(__dirname, "node_modules/@lucide/vue/dist/esm/lucide-vue.mjs"),
            // portal-vue (bootstrap-vue's toasts) resolves to its UMD build here, which reads
            // `Vue.extend` off the `vue` module namespace. Its ESM build, which the app uses,
            // imports compat's default export instead.
            "portal-vue": "portal-vue/dist/portal-vue.esm.js",
            // Match former Jest's module name mapping
            "@": path.resolve(__dirname, "./src"),
            "@tests": path.resolve(__dirname, "./tests"),
            config: path.resolve(__dirname, "./tests/vitest/__mocks__/config.js"),
            config$: path.resolve(__dirname, "./tests/vitest/__mocks__/config.js"),
            "utils/localization$": path.resolve(__dirname, "./tests/vitest/__mocks__/localization.js"),
            "viz/trackster$": path.resolve(__dirname, "./tests/vitest/__mocks__/trackster.js"),
            // Handle i18n imports
            "^i18n!(.*)": path.resolve(__dirname, "./tests/vitest/__mocks__/localization.js"),
        },
        // Ensure .vue files are resolved
        extensions: [".js", ".ts", ".json", ".vue", ".yml", ".txt"],
    },
    // CSS handling
    css: {
        modules: {
            // Mock CSS modules like Jest does
            generateScopedName: "[local]",
        },
    },
    // Build optimizations for test mode
    optimizeDeps: {
        include: ["vue", "@vue/test-utils", ...modulesToTransform],
    },
});
