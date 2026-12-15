import type { InjectionKey } from "vue";

/**
 * Translates the few strings galaxy-ui renders itself (such as a badge's hidden tone label).
 * An app provides its own with `app.provide(localizeKey, fn)`; without one, the English text stays.
 */
export const localizeKey: InjectionKey<(text: string) => string> = Symbol("g-localize");
