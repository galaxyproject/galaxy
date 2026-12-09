import type { ComputedRef, InjectionKey } from "vue";

import type { ColorVariant } from "./componentVariants";

/** Bar colours. No `light`: its fill would disappear into the light track. */
export type ProgressVariant = Exclude<ColorVariant, "light">;

/** What a GProgress shares with its GProgressBar children; each bar's own props win. */
export interface ProgressContext {
    max: ComputedRef<number>;
    variant: ComputedRef<ProgressVariant | undefined>;
    subtle: ComputedRef<boolean>;
    striped: ComputedRef<boolean>;
    animated: ComputedRef<boolean>;
    showProgress: ComputedRef<boolean | undefined>;
    showValue: ComputedRef<boolean | undefined>;
    precision: ComputedRef<number>;
    borderless: ComputedRef<boolean>;
}

export const progressKey: InjectionKey<ProgressContext> = Symbol("g-progress");

export function toNumber(value: number | string | undefined, fallback: number): number {
    const number = typeof value === "string" ? parseFloat(value) : value;
    return number === undefined || Number.isNaN(number) ? fallback : number;
}
