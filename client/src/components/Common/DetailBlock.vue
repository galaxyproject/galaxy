<script setup lang="ts">
/**
 * Styled component for displaying an icon alongside a title and optional collapsible content,
 * with the icon and title placed on one line and the content placed in the same column as
 * the title. (A two-row, two-column layout with the icon and title in the first row and the
 * content in the second row.)
 *
 * The content is optionally collapsible.
 * The content by default is placed in a `GCard` but can be overloaded by providing a
 * `custom-content` slot.
 *
 * @component DetailBlock
 * @example
 * <DetailBlock :header-icon="faInfoCircle" title="Job Information" :collapsible="true">
 *     <template v-slot:custom-content>
 *         <p>This is the custom content for the detail block.</p>
 *     </template>
 * </DetailBlock>
 */

import type { IconDefinition } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";

import GCollapse from "@/components/BaseComponents/GCollapse.vue";
import GCard from "@/components/Common/GCard.vue";
import Heading from "@/components/Common/Heading.vue";

const props = withDefaults(
    defineProps<{
        /** The icon to display in the detail block header */
        headerIcon: IconDefinition;
        /** The title to display in the detail block header */
        title: string;
        /** If `true`, the content is collapsible */
        collapsible?: boolean;
        /** Controls collapse state externally (e.g. to persist it). Omit to manage it internally. */
        collapsed?: boolean;
    }>(),
    // `collapsed` must default to `undefined` (not Vue's implicit `false` for booleans) so that
    // omitting it actually leaves the collapse state uncontrolled.
    { collapsed: undefined },
);

const emit = defineEmits<{
    (e: "update:collapsed", value: boolean): void;
}>();

const internalCollapsed = ref(false);
const isControlled = computed(() => props.collapsed !== undefined);
const collapsed = computed(() => (isControlled.value ? props.collapsed! : internalCollapsed.value));

const collapseState = computed<"open" | "closed" | "none">(() => {
    if (!props.collapsible) {
        return "none";
    }
    return collapsed.value ? "closed" : "open";
});

function toggleCollapse() {
    if (!props.collapsible) {
        return;
    }
    const next = !collapsed.value;
    if (isControlled.value) {
        emit("update:collapsed", next);
    } else {
        internalCollapsed.value = next;
    }
}
</script>

<template>
    <div>
        <div class="detail-block">
            <div class="detail-block-icon">
                <FontAwesomeIcon :icon="props.headerIcon" />
            </div>
            <div class="detail-block-header d-flex flex-gapx-1">
                <Heading
                    class="flex-grow-1"
                    inline
                    size="sm"
                    bold
                    separator
                    :collapse="collapseState"
                    @click="toggleCollapse">
                    {{ props.title }}
                </Heading>
                <slot name="header-indicators" />
            </div>

            <div class="detail-block-spacer" />
            <GCollapse class="detail-block-content" :visible="collapseState !== 'closed'">
                <slot name="custom-content">
                    <GCard>
                        <slot />
                    </GCard>
                </slot>
            </GCollapse>
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

// 2x2 grid: icon | heading (row 1), empty spacer | content (row 2)
.detail-block {
    display: grid;
    grid-template-columns: auto 1fr;
    align-items: center;
    row-gap: 0.5rem;
    column-gap: 0.5rem;

    .detail-block-icon {
        width: 30px;
        height: 30px;
        display: flex;
        align-items: center;
        justify-content: center;
        flex-shrink: 0;
        background: var(--color-blue-100);
        border: 1px solid var(--color-grey-200);
        border-radius: 8px;
        color: var(--color-blue-600);
    }

    .detail-block-spacer {
        align-self: stretch;
    }

    .heading {
        margin-bottom: 0;
    }

    // TODO: Maybe we need to max-width all poppers to 70vw globally?
    :deep(.popper-element) {
        max-width: 70vw;
        text-align: left;
        white-space: normal !important;
    }

    // A phone has no width to spare for an icon column next to the content, nor for a title
    // squeezed between a stripe and the indicators: the content spans the block, and the
    // indicators go below the title when they do not fit next to it.
    @include compact-viewport {
        .detail-block-icon {
            align-self: start;
        }

        .detail-block-spacer {
            display: none;
        }

        .detail-block-content {
            grid-column: 1 / -1;
            min-width: 0;

            :deep(.g-card) {
                padding-left: 0 !important;
                padding-right: 0 !important;
            }
        }

        .detail-block-header {
            flex-wrap: wrap;
            align-items: center;
            row-gap: 0.25rem;
            min-width: 0;
        }

        :deep(.separator.heading) {
            display: flex;
            gap: 0.5rem;

            > .stripe:first-child {
                display: none;
            }

            > .stripe:last-child {
                flex: 1 1 0;
            }
        }
    }
}
</style>
