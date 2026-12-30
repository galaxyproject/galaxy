import type { StorybookConfig } from "@storybook/vue3-vite";

const config: StorybookConfig = {
    framework: {
        name: "@storybook/vue3-vite",
        options: {
            // vue-docgen-api can't parse the BaseComponents wrappers around galaxy-ui and
            // fails the module, so there are no autodocs or inferred controls.
            docgen: false,
            builder: { viteConfigPath: ".storybook/vite.config.mts" },
        },
    },
    addons: ["msw-storybook-addon", "@storybook/addon-vitest", "@storybook/addon-a11y"],
    stories: ["../src/**/*.stories.ts"],
    staticDirs: ["./public"],
    core: { disableTelemetry: true },
};

export default config;
