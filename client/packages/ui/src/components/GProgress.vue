<script setup lang="ts">
/**
 * Progress track. With `value` and no content it shows one bar and gives it `ariaLabel` /
 * `ariaLabelledby`; with GProgressBar children the bars stack in one track against its `max`, and
 * the track becomes a labelled group. Bars take `max`, `variant`, `striped`, `animated`,
 * `showProgress`, `showValue`, `subtle` and `precision` from here unless they set their own.
 *
 * Attributes such as `class` land on the track.
 */

import { computed, provide } from "vue";

import { progressKey, type ProgressVariant, toNumber } from "./progressContext";

import GProgressBar from "./GProgressBar.vue";

interface Props {
    /** Value of the single bar, when there are no GProgressBar children */
    value?: number | string;
    /** Maximum value of the bars */
    max?: number | string;
    /** Bar colour */
    variant?: ProgressVariant;
    /** Visible text of the single bar, also announced as aria-valuetext */
    label?: string;
    /** Pale fills for bars that sit behind dark text, such as a note laid over the bar */
    subtle?: boolean;
    /** Diagonal stripes */
    striped?: boolean;
    /** Moving stripes (implies striped); still under prefers-reduced-motion */
    animated?: boolean;
    /** Show the percentage on the bars; on by default, false hides the percentage */
    showProgress?: boolean;
    /** Show the value on the bars instead of the percentage */
    showValue?: boolean;
    /** Decimal places of the shown percentage or value */
    precision?: number | string;
    /** Track height, as a CSS length */
    height?: string;
    /** Plain track: no outline, so the fill is as tall as `height`, and no end marker on the fills; for thin bars and bars with text laid over them */
    borderless?: boolean;
    /** Accessible name: of the single bar, or of the group of stacked bars */
    ariaLabel?: string;
    /** ID of the element naming the single bar or the group */
    ariaLabelledby?: string;
}

const props = withDefaults(defineProps<Props>(), {
    value: 0,
    max: 100,
    variant: undefined,
    label: undefined,
    subtle: false,
    showProgress: undefined,
    showValue: undefined,
    precision: 0,
    height: undefined,
    borderless: false,
    ariaLabel: undefined,
    ariaLabelledby: undefined,
});

const max = computed(() => {
    const max = toNumber(props.max, 100);
    return max > 0 ? max : 100;
});

provide(progressKey, {
    max,
    variant: computed(() => props.variant),
    subtle: computed(() => props.subtle),
    striped: computed(() => props.striped),
    animated: computed(() => props.animated),
    showProgress: computed(() => props.showProgress),
    showValue: computed(() => props.showValue),
    borderless: computed(() => props.borderless),
    precision: computed(() => Math.max(Math.floor(toNumber(props.precision, 0)), 0)),
});
</script>

<template>
    <div
        class="g-progress"
        :class="{ 'g-progress-borderless': props.borderless }"
        :style="{ height: props.height }"
        :role="$slots.default && (props.ariaLabel || props.ariaLabelledby) ? 'group' : undefined"
        :aria-label="$slots.default ? props.ariaLabel : undefined"
        :aria-labelledby="$slots.default ? props.ariaLabelledby : undefined">
        <slot>
            <GProgressBar
                :value="props.value"
                :label="props.label"
                :aria-label="props.ariaLabel"
                :aria-labelledby="props.ariaLabelledby" />
        </slot>
    </div>
</template>

<style scoped lang="scss">
.g-progress {
    display: flex;
    box-sizing: border-box;
    overflow: hidden;
    // The outline, not the grey-200 fill, gives the track 3:1 against the page
    border: 1px solid var(--color-grey-400);
    border-radius: var(--spacing-1);
    background-color: var(--color-grey-200);
    font-size: var(--font-size-small);
    line-height: 0;
}

// An outline would eat half of a 4px bar, so the fill gets the whole track height
.g-progress-borderless {
    border: none;
}

// Zero specificity, so a consumer's own class on the track sets its height whatever the CSS order
:where(.g-progress) {
    height: 1rem;
}
</style>
