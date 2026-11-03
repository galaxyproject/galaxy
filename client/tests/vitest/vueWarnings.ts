// Which of Vue's compat deprecation warnings Galaxy expects. Shared by the unit
// test setup (./setup.ts) and Storybook's preview, which both fail on any other
// console warning.
import type { ComponentPublicInstance } from "vue";

import { GLOBAL_COMPAT_CONFIG } from "@/compat-config";
import { LEGACY_COMPAT_CONFIG } from "@/legacy-libraries";

// Vue warns once per component and deprecation when compat keeps a Vue 2
// behavior on. That happens only where it's on by choice: in the Vue 2 library
// components (LEGACY_COMPAT_CONFIG) and for the flags compat-config.js turns on
// globally. Galaxy code hitting a Vue 2 behavior that is off gets the Vue 3
// behavior or an error, never one of these warnings; an error still fails the test.
const ENABLED_COMPAT_DEPRECATIONS = new Set(
    [...Object.entries(LEGACY_COMPAT_CONFIG), ...Object.entries(GLOBAL_COMPAT_CONFIG)]
        .filter(([, value]) => value === true)
        .map(([flag]) => flag),
);
// Compat reads this global flag without looking at the component, so Galaxy
// components get Vue 2's deep data merge too. Let its warning through only when
// the component merging its data is a Vue 2 library one.
const LIBRARY_ONLY_DEPRECATIONS = new Set(["OPTIONS_DATA_MERGE"]);
const COMPAT_DEPRECATION = /^(?:\[Vue warn\]: )?\(deprecation ([A-Z_]+)\)/;

function compatDeprecationFlag(message: string) {
    return COMPAT_DEPRECATION.exec(message)?.[1];
}

function isLibraryComponent(instance: ComponentPublicInstance | null) {
    return (instance?.$.type as { compatConfig?: unknown } | undefined)?.compatConfig === LEGACY_COMPAT_CONFIG;
}

/** Whether a console warning is a compat deprecation for a Vue 2 behavior that is on by choice. */
export function isEnabledCompatDeprecation(message: string) {
    const flag = compatDeprecationFlag(message);
    return flag !== undefined && ENABLED_COMPAT_DEPRECATIONS.has(flag) && !LIBRARY_ONLY_DEPRECATIONS.has(flag);
}

/**
 * An app `warnHandler` that logs Vue's warnings as the plain strings Vue already
 * has. By default Vue passes the component props to console.warn as raw objects,
 * and whatever formats every argument can overflow on a big enough props object.
 */
export function logVueWarning(message: string, instance: ComponentPublicInstance | null, trace: string) {
    const flag = compatDeprecationFlag(message);
    if (flag && LIBRARY_ONLY_DEPRECATIONS.has(flag) && isLibraryComponent(instance)) {
        return;
    }
    console.warn(`[Vue warn]: ${message}${trace ? `\n${trace}` : ""}`);
}
