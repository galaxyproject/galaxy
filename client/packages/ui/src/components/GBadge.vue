<script setup lang="ts">
/**
 * Small inline label for a count, status or tag. Renders a span by default, a router-link
 * for `to`, an anchor for `href`, or a button for `button`. Solid warning and danger badges lead
 * with a status icon and a hidden tone label, so the tone does not rest on colour alone; the
 * outline variants carry only the label.
 */

import { faExclamationCircle, faExclamationTriangle, type IconDefinition } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, inject, useAttrs } from "vue";
import { type RouteLocationRaw, RouterLink } from "vue-router";

import type { BadgeVariant, ColorVariant } from "./componentVariants";
import { localizeKey } from "./localizeContext";

const STATUS_ICONS: Partial<Record<ColorVariant, IconDefinition>> = {
    warning: faExclamationTriangle,
    danger: faExclamationCircle,
};

const TONE_LABELS: Partial<Record<ColorVariant, string>> = {
    warning: "Warning:",
    danger: "Danger:",
};

const props = withDefaults(
    defineProps<{
        /** Color scheme; `outline-*` draws the color as border and text on the page background. Defaults to secondary */
        variant?: BadgeVariant;
        /** Fully rounded ends */
        pill?: boolean;
        /** Router link "to" prop. Renders the badge as a router-link */
        to?: RouteLocationRaw;
        /** Href for an anchor. Renders the badge as an anchor */
        href?: string;
        /** Renders the badge as a `type="button"` button, for badges that act on click */
        button?: boolean;
        /**
         * Leading warning (triangle) or danger (circle) icon on the solid variants; the outline variants carry only
         * the hidden tone label. Set false when the content brings its own icon
         * @default true
         */
        statusIcon?: boolean;
    }>(),
    {
        href: undefined,
        to: undefined,
        variant: "secondary",
        statusIcon: true,
    },
);

const attrs = useAttrs();

const localize = inject(localizeKey, (text: string) => text);

const baseComponent = computed(() => {
    if (props.button) {
        return "button" as const;
    } else if (props.to) {
        return RouterLink;
    } else if (props.href) {
        return "a" as const;
    } else {
        return "span" as const;
    }
});

// Only a plain anchor takes our href and only a RouterLink our `to`: a RouterLink builds its
// own href, including the router base, and any `href` key passed down replaces it.
const elementAttributes = computed(() => {
    if (baseComponent.value === "button") {
        return { type: "button" };
    } else if (baseComponent.value === "a") {
        // Keeps a new tab from reaching window.opener; a rel passed by the caller falls through and wins.
        return { href: props.href, rel: attrs.target === "_blank" ? "noopener" : undefined };
    } else if (props.to) {
        return { to: props.to };
    }
    return {};
});

const parsedVariant = computed(() => {
    const variant = props.variant;
    const outline = variant.startsWith("outline-");
    const color = (outline ? variant.slice("outline-".length) : variant) as ColorVariant;
    return { color, outline };
});

const variantClasses = computed(() => ({
    [`g-${parsedVariant.value.color}`]: true,
    "g-outline": parsedVariant.value.outline,
    "g-pill": props.pill,
}));

const statusIconDefinition = computed(() => {
    const { color, outline } = parsedVariant.value;
    // Outline badges are quiet markers; the hidden tone label still names the tone.
    if (!props.statusIcon || outline) {
        return undefined;
    }
    return STATUS_ICONS[color];
});

// The trailing space keeps the label apart from the content in the accessible name.
const toneLabel = computed(() => {
    const label = TONE_LABELS[parsedVariant.value.color];
    return label ? `${localize(label)} ` : undefined;
});
</script>

<template>
    <component :is="baseComponent" class="g-badge" :class="variantClasses" v-bind="elementAttributes">
        <span v-if="toneLabel" class="g-badge-sr-only">{{ toneLabel }}</span>
        <FontAwesomeIcon
            v-if="statusIconDefinition"
            class="g-badge-status-icon"
            fixed-width
            aria-hidden="true"
            :icon="statusIconDefinition" />
        <slot />
    </component>
</template>

<style scoped lang="scss">
@use "../styles/focus-ring" as *;
@use "../styles/touch-target" as *;

.g-badge {
    display: inline-block;
    margin: 0;
    padding: 0.25em 0.4em;
    // Transparent on solid badges, so forced-colors mode still draws an edge.
    border: 1px solid transparent;
    border-radius: var(--spacing-1);
    font-family: inherit;
    font-size: var(--font-size-small);
    font-weight: bold;
    line-height: 1;
    text-align: center;
    text-decoration: none;
    white-space: nowrap;
    vertical-align: baseline;

    &.g-pill {
        padding-right: 0.6em;
        padding-left: 0.6em;
        border-radius: 10rem;
    }

    .g-badge-status-icon {
        margin-right: 0.25em;
    }

    // Own visually-hidden rule: not every consumer loads a global sr-only class (the Tool Shed)
    .g-badge-sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        padding: 0;
        margin: -1px;
        overflow: hidden;
        clip: rect(0, 0, 0, 0);
        white-space: nowrap;
        border: 0;
    }
}

a.g-badge,
button.g-badge {
    cursor: pointer;

    @include touch-target {
        display: inline-flex;
        // the space between an icon and the text, which is white space otherwise
        gap: 0.25em;
        align-items: center;
        justify-content: center;
    }

    &:hover {
        text-decoration: underline;
    }

    &:focus {
        outline: none;
    }

    &:focus-visible {
        @include focus-ring;
    }
}

// Every text/background pair below has a contrast ratio of at least 4.5:1.
.g-badge {
    &.g-primary {
        background-color: var(--color-blue-600);
        color: var(--color-blue-100);
    }

    &.g-secondary {
        background-color: var(--color-grey-200);
        color: var(--color-grey-800);
    }

    &.g-success {
        background-color: var(--color-green-700);
        color: var(--color-green-100);
    }

    // Soft fills, so status labels read as tone rather than as buttons: 6.90:1 and 6.11:1.
    &.g-danger {
        background-color: var(--color-red-200);
        color: var(--color-red-700);
    }

    &.g-warning {
        background-color: var(--color-orange-200);
        color: var(--color-orange-700);
    }

    &.g-info {
        background-color: var(--color-blue-200);
        border-color: var(--color-blue-300);
        color: var(--color-blue-600);
    }

    &.g-light {
        background-color: var(--color-grey-100);
        border-color: var(--color-grey-200);
        color: var(--color-grey-800);
    }

    &.g-dark {
        background-color: var(--color-blue-700);
        color: var(--color-grey-100);
    }

    &.g-outline {
        background-color: var(--background-color);

        &.g-primary {
            border-color: var(--color-blue-600);
            color: var(--color-blue-600);
        }

        &.g-secondary {
            border-color: var(--color-grey-400);
            color: var(--color-grey-600);
        }

        &.g-success {
            border-color: var(--color-green-600);
            color: var(--color-green-700);
        }

        &.g-danger {
            border-color: var(--color-red-600);
            color: var(--color-red-700);
        }

        &.g-warning {
            border-color: var(--color-orange-600);
            color: var(--color-orange-700);
        }

        // A light fill keeps outline-info apart from outline-primary, which shares its text color.
        &.g-info {
            background-color: var(--color-blue-100);
            border-color: var(--color-blue-400);
            color: var(--color-blue-600);
        }

        &.g-light {
            border-color: var(--color-grey-300);
            color: var(--color-grey-500);
        }

        &.g-dark {
            border-color: var(--color-blue-700);
            color: var(--color-blue-700);
        }
    }
}
</style>
