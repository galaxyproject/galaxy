<script setup lang="ts">
/**
 * Collapsible content container with animated height transition.
 * Opens and closes without the animation when the user prefers reduced motion.
 * Replaces bootstrap-vue's BCollapse for regular (non-navbar) usage.
 *
 * Uses height: 0 / overflow: hidden for the closed state so scrollHeight
 * is always readable (unlike display: none which returns 0).
 *
 * Supports both one-way `:visible` prop and two-way `v-model` binding.
 * Accordion groups ensure only one collapse is open at a time.
 */

import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

// Duration of the height transition in the style below
const TRANSITION_MS = 350;

// Module-level accordion registry: maps group name to the close callback of the currently open member
const accordionRegistry = new Map<string, () => void>();

const props = withDefaults(
    defineProps<{
        /** Two-way binding for open/closed state (v-model) */
        modelValue?: boolean;
        /** One-way visibility control */
        visible?: boolean;
        /** Accordion group name — only one in the group can be open */
        accordion?: string;
    }>(),
    {
        modelValue: undefined,
        visible: undefined,
        accordion: undefined,
    },
);

const emit = defineEmits<{
    (e: "update:modelValue", value: boolean): void;
    (e: "show"): void;
    (e: "shown"): void;
    (e: "hide"): void;
    (e: "hidden"): void;
}>();

const contentRef = ref<HTMLElement | null>(null);
const internalOpen = ref(false);
// Stays true during close animation so slot content can remain mounted
const contentActive = ref(false);
// True once fully expanded and no longer clipped (after the open transition ends)
const isShown = ref(false);

const isOpen = computed(() => {
    if (props.modelValue !== undefined) {
        return props.modelValue;
    }
    if (props.visible !== undefined) {
        return props.visible;
    }
    return internalOpen.value;
});

function closeSelf() {
    internalOpen.value = false;
    emit("update:modelValue", false);
}

// Sync: set contentActive true immediately so slot renders before post-flush animation
watch(
    isOpen,
    (open) => {
        isShown.value = false;
        if (open) {
            contentActive.value = true;
        }
    },
    { flush: "sync" },
);

onMounted(() => {
    const el = contentRef.value;
    if (isOpen.value) {
        contentActive.value = true;
        isShown.value = true;
        if (el) {
            el.style.height = "auto";
            el.style.overflow = "visible";
        }
        if (props.accordion) {
            accordionRegistry.set(props.accordion, closeSelf);
        }
    } else if (el) {
        el.style.display = "none";
    }
});

// Checked in script and not with a media query on the transition: without a transition there
// is no transitionend, and only that event finishes opening and closing.
function prefersReducedMotion() {
    return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

let stopFollowingContent = () => {};

function finishOpen(el: HTMLElement) {
    stopFollowingContent();
    el.style.height = "auto";
    el.style.overflow = "visible";
    isShown.value = true;
    emit("shown");
}

function finishClose(el: HTMLElement) {
    el.style.display = "none";
    el.style.height = "";
    el.style.overflow = "";
    contentActive.value = false;
    emit("hidden");
}

function onTransitionEnd(e: TransitionEvent) {
    const el = contentRef.value;
    if (!el || e.target !== el) {
        return;
    }
    if (isOpen.value) {
        finishOpen(el);
    } else {
        finishClose(el);
    }
}

/** Aim the open transition at the height of the content. */
function openToContent(el: HTMLElement) {
    if (el.scrollHeight > el.clientHeight) {
        el.style.height = el.scrollHeight + "px";
    } else {
        // Nothing is clipped: the content is empty, not rendered (hidden ancestor) or no higher than
        // the collapse is by now. There is no height left to animate, so no transitionend.
        finishOpen(el);
    }
}

/**
 * The open transition ends at a fixed pixel height. Content that changes size in the meantime (a
 * loading placeholder that is replaced) would be clipped, or leave a gap that closes with a jump
 * when the height becomes auto. So aim for the new height when the content changes. That restarts
 * the transition, so only do it for the time of one transition: content that keeps changing must
 * not keep the collapse from being shown.
 */
function followContent(el: HTMLElement) {
    if (typeof ResizeObserver === "undefined") {
        return;
    }
    const until = performance.now() + TRANSITION_MS;
    const onChange = () => {
        if (performance.now() < until) {
            openToContent(el);
        } else {
            stopFollowingContent();
        }
    };
    const resizeObserver = new ResizeObserver(onChange);
    const observeChildren = () => Array.from(el.children).forEach((child) => resizeObserver.observe(child));
    const childObserver = new MutationObserver(() => {
        observeChildren();
        onChange();
    });
    observeChildren();
    childObserver.observe(el, { childList: true });
    stopFollowingContent = () => {
        resizeObserver.disconnect();
        childObserver.disconnect();
        stopFollowingContent = () => {};
    };
}

let openFrame: number | undefined;

function cancelOpenFrame() {
    if (openFrame !== undefined) {
        cancelAnimationFrame(openFrame);
        openFrame = undefined;
    }
}

// Post-flush: run animations after DOM updates
watch(
    isOpen,
    (open) => {
        const el = contentRef.value;
        if (!el) {
            return;
        }
        if (open) {
            emit("show");
            if (props.accordion) {
                const existing = accordionRegistry.get(props.accordion);
                if (existing && existing !== closeSelf) {
                    existing();
                }
                accordionRegistry.set(props.accordion, closeSelf);
            }
            el.style.display = "";
            if (prefersReducedMotion()) {
                finishOpen(el);
                return;
            }
            // Switch from display:none to height:0/overflow:hidden so
            // scrollHeight is readable, then animate to full height.
            el.style.overflow = "hidden";
            el.style.height = "0px";
            cancelOpenFrame();
            openFrame = requestAnimationFrame(() => {
                openFrame = undefined;
                openToContent(el);
                if (!isShown.value) {
                    followContent(el);
                }
            });
        } else {
            emit("hide");
            cancelOpenFrame();
            stopFollowingContent();
            // Closing: start from current height, animate to 0
            el.style.overflow = "hidden";
            const height = el.offsetHeight;
            // A height of 0 has nothing to animate, so no transitionend
            if (height === 0 || prefersReducedMotion()) {
                finishClose(el);
                return;
            }
            el.style.height = height + "px";
            el.offsetHeight; // force reflow
            el.style.height = "0px";
        }
    },
    { flush: "post" },
);

onBeforeUnmount(() => {
    cancelOpenFrame();
    stopFollowingContent();
    if (props.accordion && accordionRegistry.get(props.accordion) === closeSelf) {
        accordionRegistry.delete(props.accordion);
    }
});
</script>

<template>
    <div
        ref="contentRef"
        class="g-collapse"
        :class="{ 'g-collapse-open': isOpen, 'g-collapse-shown': isShown }"
        @transitionend="onTransitionEnd">
        <slot :content-active="contentActive" />
    </div>
</template>

<style scoped>
.g-collapse {
    height: 0;
    overflow: hidden;
    /* TRANSITION_MS in the script */
    transition: height 0.35s ease;
}
</style>
