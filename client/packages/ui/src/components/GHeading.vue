<script setup lang="ts">
import { faAngleDoubleDown, faAngleDoubleUp } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, nextTick, onMounted, onUpdated, ref } from "vue";

import type { IconLike } from "./iconTypes";

import GButton from "./GButton.vue";

interface Props {
    h1?: boolean;
    h2?: boolean;
    h3?: boolean;
    h4?: boolean;
    h5?: boolean;
    h6?: boolean;
    bold?: boolean;
    separator?: boolean;
    inline?: boolean;
    size?: "xs" | "sm" | "md" | "lg" | "xl" | "text";
    icon?: IconLike;
    truncate?: boolean;
    clamp?: number;
    collapse?: "open" | "closed" | "none";
}

const props = withDefaults(defineProps<Props>(), {
    collapse: "none",
    icon: undefined,
    size: "lg",
});

defineEmits(["click"]);

const sizeClass = computed(() => `h-${props.size}`);
const collapsible = computed(() => props.collapse !== "none");
const collapsed = computed(() => props.collapse === "closed");

const element = computed(() => {
    for (const key of ["h1", "h2", "h3", "h4", "h5", "h6"]) {
        if (props[key as keyof typeof props]) {
            return key;
        }
    }
    return "h1";
});

const headingRef = ref<HTMLElement | null>(null);
const isClamped = ref(false);

function checkClamped() {
    if (headingRef.value && props.clamp) {
        isClamped.value = headingRef.value.scrollHeight > headingRef.value.clientHeight;
    } else {
        isClamped.value = false;
    }
}

const clampTooltip = computed(() => {
    if (isClamped.value) {
        return headingRef.value?.textContent?.trim() ?? null;
    }
    return null;
});

const clampStyle = computed(() => {
    if (props.clamp) {
        return { webkitLineClamp: props.clamp };
    }
    return undefined;
});

onMounted(checkClamped);
onUpdated(() => nextTick(checkClamped));
</script>

<template>
    <div v-if="props.separator" class="separator heading word-wrap-break">
        <GButton
            v-if="collapsible"
            :aria-label="collapsed ? 'Expand section' : 'Collapse section'"
            :aria-expanded="collapsed ? 'false' : 'true'"
            transparent
            size="small"
            icon-only
            inline
            @click="$emit('click')">
            <FontAwesomeIcon v-if="collapsed" fixed-width :icon="faAngleDoubleDown" />
            <FontAwesomeIcon v-else fixed-width :icon="faAngleDoubleUp" />
        </GButton>
        <div v-else class="stripe"></div>
        <component
            :is="element"
            ref="headingRef"
            :title="clampTooltip"
            :class="[
                sizeClass,
                props.bold ? 'font-weight-bold' : '',
                collapsible ? 'collapsible' : '',
                props.truncate ? 'truncate' : '',
                props.clamp ? 'clamp' : '',
            ]"
            :style="clampStyle"
            @click="$emit('click')">
            <slot />
        </component>
        <div class="stripe"></div>
    </div>
    <component
        :is="element"
        v-else
        ref="headingRef"
        :title="clampTooltip"
        class="heading word-wrap-break"
        :class="[
            sizeClass,
            props.bold ? 'font-weight-bold' : '',
            props.inline ? 'inline' : '',
            collapsible ? 'collapsible' : '',
            props.truncate ? 'truncate' : '',
            props.clamp ? 'clamp' : '',
        ]"
        :style="clampStyle"
        @click="$emit('click')">
        <GButton
            v-if="collapsible"
            :aria-label="collapsed ? 'Expand section' : 'Collapse section'"
            :aria-expanded="collapsed ? 'false' : 'true'"
            transparent
            size="small"
            icon-only
            inline>
            <FontAwesomeIcon v-if="collapsed" fixed-width :icon="faAngleDoubleDown" />
            <FontAwesomeIcon v-else fixed-width :icon="faAngleDoubleUp" />
        </GButton>
        <template v-if="props.icon"><FontAwesomeIcon :icon="props.icon" fixed-width />{{ " " }}</template>
        <slot />
    </component>
</template>

<style lang="scss" scoped>
// prettier-ignore
h1, h2, h3, h4, h5, h6 {
    &:not(.truncate):not(.clamp) {
        display: flex;
    }
    align-items: center;
    gap: 0.4em;

    &.inline {
        display: inline-flex;
        margin-bottom: 0;
    }

    &.truncate {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }

    &.clamp {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        overflow: hidden;
    }
}

// Heading scale, matching the theme's $font-size-base (0.85rem) times
// its h1-h4 ratios. The client also defines these as global .h-*
// utilities; carrying them here keeps a heading the right size for consumers
// that only load the package, which otherwise fall back to the browser default.
.h-xl {
    font-size: 1.7rem;
}

.h-lg {
    font-size: 1.4875rem;
}

.h-md {
    font-size: 1.275rem;
}

.h-sm {
    font-size: 1.0625rem;
}

.h-text {
    font-size: 0.85rem;
}

.collapsible {
    cursor: pointer;
}

.separator {
    display: grid;
    grid-template-columns: 1rem auto 1fr;
    gap: 1rem;
    align-items: center;
    margin-bottom: 0.5rem;

    // prettier-ignore
    h1, h2, h3, h4, h5, h6 {
        margin: 0;
    }

    .stripe {
        display: block;
        height: 1px;
        background-color: var(--color-grey-200);
    }
}
</style>
