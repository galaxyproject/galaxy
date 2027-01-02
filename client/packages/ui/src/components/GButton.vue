<script setup lang="ts">
/**
 * Button-like element that can be used for buttons, anchors, or router-links.
 * Defaults to button behavior.
 */

import type { Placement } from "@floating-ui/dom";
import { faSpinner } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref, useAttrs } from "vue";
import type { RouteLocationRaw, RouterLink } from "vue-router";

import { useClickableElement } from "../composables/clickableElement";
import { useCurrentTitle } from "../composables/currentTitle";
import { useResolveElement } from "../composables/resolveElement";
import { type ComponentColor, type ComponentSize, type ComponentVariantClassList, prefix } from "./componentVariants";

import GTooltip from "./GTooltip.vue";

const props = withDefaults(
    defineProps<{
        /** Href to set on the underlying 'a' element. Using this will turn the element into an anchor, not affecting the styling */
        href?: string;
        /** Router link "to" prop. Using this will turn the element into a router-link, not affecting the styling  */
        to?: RouteLocationRaw;
        /** Which color scheme to use for the component. Not setting this will make the button appear grey */
        color?: ComponentColor;
        /** Outline variant of the button. Can be used together with the `pressed` state */
        outline?: boolean;
        /** Disabled state. Changes appearance, and will no longer accept or forward clicks */
        disabled?: boolean;
        /** Title attribute, or tooltip text */
        title?: string;
        /** Alternative title to be displayed in a disabled state */
        disabledTitle?: string;
        /** Displayed size of the component */
        size?: ComponentSize;
        /** When set, uses a tooltip for the "title" prop, instead of the native title attribute */
        tooltip?: boolean;
        /** Controls the positioning of the tooltip, if a tooltip is active */
        tooltipPlacement?: Placement;
        /** Inline variant of the button. Affects buttons size, and positioning */
        inline?: boolean;
        /** Small, icon-only variant of the button */
        iconOnly?: boolean;
        /** Variant of the button without background or outline. Can be used together with the `pressed` state */
        transparent?: boolean;
        /** Variant of the button with more rounded corners */
        pill?: boolean;
        /** Pressed state of a toggle button, exposed as aria-pressed. Omit it on a button that is not a toggle: no aria-pressed is set. For use with the outline and transparent variants */
        pressed?: boolean;
        /** Busy state. Shows a spinner and ignores clicks while keeping the button's color, so it reads as working rather than unavailable */
        loading?: boolean;
    }>(),
    {
        href: undefined,
        to: undefined,
        color: undefined,
        title: undefined,
        disabledTitle: undefined,
        size: undefined,
        tooltipPlacement: undefined,
        // An absent Boolean prop would cast to false; undefined marks a button that is not a toggle.
        pressed: undefined,
    },
);

const emit = defineEmits<{
    (e: "click", event: PointerEvent): void;
    (e: "update:pressed", pressed: boolean): void;
}>();

function onClick(event: PointerEvent) {
    if (props.disabled || props.loading) {
        // Mirror a native disabled control, which dispatches no click event at all:
        // without stopping propagation the click still bubbles to clickable ancestors
        // and any `.stop`/`.prevent` modifier the caller put on this component is dead.
        event.preventDefault();
        event.stopPropagation();
    } else {
        emit("click", event);
        emit("update:pressed", !props.pressed);
    }
}

const variantClasses = computed(() => {
    const classObject = {} as ComponentVariantClassList;
    classObject[prefix(props.color ?? "grey")] = true;
    classObject[prefix(props.size ?? "medium")] = true;
    return classObject;
});

const styleClasses = computed(() => {
    return {
        "g-outline": props.outline,
        "g-disabled": props.disabled,
        "g-icon-only": props.iconOnly,
        "g-inline": props.inline,
        "g-pill": props.pill,
        "g-transparent": props.transparent,
        "g-pressed": props.pressed,
        "g-loading": props.loading,
    };
});

// A loading button is as inert as a disabled one, so it renders as a plain button too: a
// RouterLink would navigate before onClick could ignore the click.
const baseComponent = useClickableElement({
    get to() {
        return props.to;
    },
    get href() {
        return props.href;
    },
    get disabled() {
        return props.disabled || props.loading;
    },
});

// Only a plain anchor takes our href. A RouterLink builds its own, including the router
// base Galaxy may be served under, and any `href` key passed down -- even undefined --
// replaces it.
const anchorAttributes = computed(() => (baseComponent.value === "a" ? { href: props.href } : {}));
const currentTitle = useCurrentTitle(props);

const attrs = useAttrs();

// String: compat drops a `false` attribute. Skipped on links (not allowed) and on disclosures, whose state is aria-expanded.
const ariaPressed = computed(() => {
    const isDisclosure = attrs["aria-expanded"] !== undefined || attrs["aria-haspopup"] !== undefined;
    if (baseComponent.value !== "button" || props.pressed === undefined || isDisclosure) {
        return undefined;
    }
    return String(props.pressed);
});

const showTooltip = computed(() => props.tooltip && currentTitle.value);

const buttonRef = ref<HTMLElement | InstanceType<typeof RouterLink> | null>(null);
const buttonElementRef = useResolveElement(buttonRef);
</script>

<template>
    <component
        :is="baseComponent"
        v-bind="anchorAttributes"
        ref="buttonRef"
        class="g-button"
        :data-title="currentTitle"
        :class="{ ...variantClasses, ...styleClasses }"
        :to="!props.disabled && !props.loading ? props.to : ''"
        :type="baseComponent === 'button' ? ($attrs.type ?? 'button') : undefined"
        :title="props.tooltip ? undefined : currentTitle"
        :aria-disabled="props.disabled || undefined"
        :aria-busy="props.loading || undefined"
        :aria-pressed="ariaPressed"
        @click="onClick">
        <template v-if="props.loading">
            <FontAwesomeIcon :icon="faSpinner" spin aria-hidden="true" />{{ " " }}
        </template>
        <slot />

        <!-- TODO: make tooltip a sibling in Vue 3 -->
        <GTooltip
            v-if="showTooltip"
            :reference="buttonElementRef"
            :text="currentTitle"
            :placement="props.tooltipPlacement" />
    </component>
</template>

<style scoped lang="scss">
@use "../styles/focus-ring" as *;
@use "../styles/touch-target" as *;

// Text on a filled button. The pale red shade is only 4.4:1 against red-600, white is 4.7:1
@function fill-text-color($color) {
    @if $color == "red" {
        @return var(--color-danger-foreground);
    }
    @return var(--color-#{$color}-100);
}

.g-button {
    @include touch-target;

    display: inline-flex;
    gap: var(--spacing-1);
    align-items: center;
    // Centres the label or glyph when the button is wider than its content (full width or fixed size)
    justify-content: center;
    margin: 0;
    border: 1px solid;
    border-radius: var(--spacing-1);
    text-decoration: none;
    vertical-align: middle;
    cursor: pointer;

    transition:
        color 0.15s ease-in-out,
        background-color 0.15s ease-in-out,
        border-color 0.15s ease-in-out,
        box-shadow 0.15s ease-in-out;

    @media (prefers-reduced-motion) {
        transition: none;
    }

    &:focus {
        outline: none;
        box-shadow: 0 0 0 0.2rem rgb(from var(--color-blue-400) r g b / 0.33);
        z-index: 999;
    }

    &:focus-visible {
        @include focus-ring;
        z-index: 999;
    }

    // sizes
    &.g-small {
        font-size: var(--font-size-small);
        padding: var(--spacing-1) var(--spacing-2);
    }

    &.g-medium {
        font-size: var(--font-size-medium);
        padding: var(--spacing-1) var(--spacing-2);
    }

    &.g-large {
        font-size: var(--font-size-large);
        padding: var(--spacing-2) var(--spacing-3);
    }

    // colors
    &.g-grey {
        background-color: var(--color-grey-200);
        border-color: var(--color-grey-300);
        color: var(--color-grey-800);

        // No focus fill or border: a darker focused button would read as pressed, and the ring shows focus
        &:hover {
            background-color: var(--color-grey-300);
            border-color: var(--color-grey-400);
        }

        &:hover:active,
        &:focus-visible:active {
            background-color: var(--color-grey-400);
            border-color: var(--color-grey-600);
        }

        // Dark fill keeps >= 3:1 against unpressed and hovered neighbours; out-ranks the hover rule above, so hover is restated
        &.g-pressed:not(.g-outline):not(.g-transparent) {
            background-color: var(--color-grey-600);
            border-color: var(--color-grey-800);
            color: var(--color-grey-100);

            &:hover {
                background-color: var(--color-grey-700);
            }
        }

        &.g-outline.g-pressed {
            background-color: var(--color-grey-600);
            color: var(--color-grey-100);
            border-color: var(--color-grey-800);
        }
    }

    @each $color in "blue", "green", "red", "yellow", "orange" {
        &.g-#{$color} {
            background-color: var(--color-#{$color}-600);
            border-color: var(--color-#{$color}-600);
            color: fill-text-color($color);

            &:hover,
            &:focus-visible {
                background-color: var(--color-#{$color}-700);
                border-color: var(--color-#{$color}-700);

                &:active {
                    background-color: var(--color-#{$color}-600);
                    color: fill-text-color($color);
                }
            }

            &:focus-visible {
                border-color: var(--color-#{$color}-900);
            }

            // Out-ranks the hover / focus-visible rule above, so both are restated here.
            // Unlike grey, focus still darkens the fill: -900 stays darker than a focused unpressed -700.
            &.g-pressed:not(.g-outline):not(.g-transparent) {
                background-color: var(--color-#{$color}-700);
                border-color: var(--color-#{$color}-900);

                &:hover,
                &:focus-visible {
                    background-color: var(--color-#{$color}-900);
                }
            }
        }

        &.g-outline:not(.g-pressed).g-#{$color} {
            border-color: var(--color-#{$color}-600);
            color: var(--color-#{$color}-600);

            &:hover {
                background-color: var(--color-#{$color}-600);
                border-color: var(--color-#{$color}-600);
                color: fill-text-color($color);
            }

            &:focus-visible {
                border-color: var(--color-#{$color}-900);
                background-color: var(--color-#{$color}-200);
                color: var(--color-#{$color}-700);
            }
        }
    }

    &.g-outline:not(.g-pressed) {
        background-color: var(--background-color);
    }

    &.g-loading {
        cursor: progress;
    }

    &.g-disabled {
        background-color: var(--color-grey-100) !important;
        border-color: var(--color-grey-200) !important;
        color: var(--color-grey-500) !important;
        // No `pointer-events: none` here: clicks/routing are already blocked in JS, and
        // suppressing pointer events would also kill hover, hiding the `disabledTitle` tooltip.
        cursor: default;

        &:focus-visible {
            border-color: var(--color-grey-500) !important;
        }

        &.g-outline {
            background-color: var(--background-color) !important;
            border-color: var(--color-grey-400) !important;
            color: var(--color-grey-400) !important;

            &:focus-visible {
                border-color: var(--color-grey-800) !important;
                background-color: var(--background-color) !important;
                color: var(--color-grey-500) !important;
            }
        }

        &.g-transparent {
            background-color: rgb(100% 100% 100% / 0) !important;
        }
    }

    // variants
    &.g-inline {
        display: inline;
        padding-top: 0;
        padding-bottom: 0;
    }

    &.g-pill {
        border-radius: 100rem;
    }

    &.g-icon-only {
        display: inline-flex;
        justify-content: center;

        &.g-small,
        &.g-medium {
            padding: var(--spacing-1);
        }

        &.g-large {
            padding: var(--spacing-2);
        }

        &.g-inline {
            padding: 2px;
        }

        // WCAG 2.2 target size
        &:not(.g-inline) {
            min-height: 24px;
            min-width: 24px;
        }
    }

    &.g-transparent:not(.g-pressed) {
        border: 1px solid rgb(100% 100% 100% / 0) !important;
        background-color: rgb(100% 100% 100% / 0);

        color: var(--color-grey-700);

        &:hover,
        &:focus-visible {
            background-color: var(--color-grey-200);
        }

        @each $color in "blue", "green", "red", "yellow", "orange" {
            &.g-#{$color} {
                color: var(--color-#{$color}-600);

                &:hover,
                &:focus-visible {
                    background-color: var(--color-#{$color}-600);
                    color: fill-text-color($color);
                }
            }
        }
    }
}
</style>

<style lang="scss">
// Layout for a GButton inside an input group's append or prepend wrapper
.input-group-append .g-button,
.input-group-prepend .g-button {
    // Prevents horizontal scrolling issues caused by flex layout conflicts
    flex-shrink: 0;
    overflow: hidden;

    // Lifts the focus ring above the adjacent input
    position: relative;
    z-index: 2;
}

// Square off the edge that meets the input, so there is no seam against the control
.input-group-append .g-button {
    border-top-left-radius: 0;
    border-bottom-left-radius: 0;
}

.input-group-prepend .g-button {
    border-top-right-radius: 0;
    border-bottom-right-radius: 0;
}
</style>
