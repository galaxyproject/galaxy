<script setup lang="ts">
/**
 * Clickable inline text element that can be used for router links, anchors, or inline text buttons.
 * Defaults to button behavior.
 */

import type { Placement } from "@floating-ui/dom";
import { computed, ref } from "vue";
import type { RouteLocationRaw, RouterLink } from "vue-router";

import { useClickableElement } from "../composables/clickableElement";
import { useCurrentTitle } from "../composables/currentTitle";
import { useResolveElement } from "../composables/resolveElement";

import GTooltip from "./GTooltip.vue";

const props = defineProps<{
    /** Href to set on the underlying 'a' element. Using this will turn the element into an anchor, not affecting the styling */
    href?: string;
    /** Router link "to" prop. Using this will turn the element into a router-link, not affecting the styling  */
    to?: RouteLocationRaw;
    /** Disabled state. Changes appearance, and will no longer accept or forward clicks */
    disabled?: boolean;
    /** Title attribute, or tooltip text */
    title?: string;
    /** Alternative title to be displayed in a disabled state */
    disabledTitle?: string;
    /** When set, uses a tooltip for the "title" prop, instead of the native title attribute */
    tooltip?: boolean;
    /** Controls the positioning of the tooltip, if a tooltip is active */
    tooltipPlacement?: Placement;
    /** Dark variant, instead of default blue */
    dark?: boolean;
    /** Disables the default bold look of the link */
    thin?: boolean;
    /** Makes the link unselectable */
    unselectable?: boolean;
}>();

const emit = defineEmits<{
    (e: "click", event: PointerEvent): void;
}>();

function onClick(event: PointerEvent) {
    if (props.disabled) {
        // Mirror a native disabled control, which dispatches no click event at all:
        // without stopping propagation the click still bubbles to clickable ancestors
        // and any `.stop`/`.prevent` modifier the caller put on this component is dead.
        event.preventDefault();
        event.stopPropagation();
    } else {
        emit("click", event);
    }
}

const styleClasses = computed(() => {
    return {
        "g-dark": props.dark,
        "g-thin": props.thin,
        "g-disabled": props.disabled,
        "g-unselectable": props.unselectable,
    };
});

const baseComponent = useClickableElement(props);

// Only a plain anchor takes our href. A RouterLink builds its own, including the router
// base Galaxy may be served under, and any `href` key passed down -- even undefined --
// replaces it.
const anchorAttributes = computed(() => (baseComponent.value === "a" ? { href: props.href } : {}));
const currentTitle = useCurrentTitle(props);

const showTooltip = computed(() => props.tooltip && currentTitle.value);

const linkRef = ref<HTMLElement | InstanceType<typeof RouterLink> | null>(null);
const linkElementRef = useResolveElement(linkRef);
</script>

<template>
    <component
        :is="baseComponent"
        v-bind="anchorAttributes"
        ref="linkRef"
        class="g-link"
        :class="styleClasses"
        :data-title="currentTitle"
        :to="!props.disabled ? props.to : ''"
        :title="props.tooltip ? undefined : currentTitle"
        :type="baseComponent === 'button' ? ($attrs.type ?? 'button') : undefined"
        :aria-disabled="props.disabled || undefined"
        @click="onClick">
        <slot />

        <!-- TODO: make tooltip a sibling in Vue 3 -->
        <GTooltip
            v-if="showTooltip"
            :reference="linkElementRef"
            :text="currentTitle"
            :placement="props.tooltipPlacement" />
    </component>
</template>

<style scoped lang="scss">
@use "../styles/focus-ring" as *;
@use "../styles/touch-target" as *;

.g-link {
    border: none !important;
    background: none !important;
    padding: 0;

    // An <a> root is inline; a <button> root is a box of its own
    &:is(a) {
        @include touch-target-inline;
    }

    &:is(button) {
        @include touch-target;
    }

    color: var(--color-blue-600);
    display: inline;
    line-height: unset;
    vertical-align: unset;
    // A <button> root defaults to centered text, which would center wrapped lines
    text-align: inherit;
    user-select: text;
    font-weight: bold;
    text-decoration: none;

    &:hover,
    &:focus,
    &:focus-visible {
        text-decoration: underline;
    }

    // App-wide button styles can give a <button> root a focus shadow that outranks these scoped rules
    &:focus,
    &:active:focus {
        box-shadow: none !important;
    }

    &:focus-visible {
        @include focus-ring($important: true);
    }

    &.g-dark {
        color: var(--color-grey-700);
    }

    &.g-thin {
        font-weight: normal;
    }

    &.g-disabled {
        text-decoration: underline;
        color: var(--color-grey-500) !important;
        cursor: default;
    }

    &.g-unselectable {
        user-select: none;
        -webkit-user-select: none;
    }
}
</style>
