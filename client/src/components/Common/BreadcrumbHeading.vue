<script setup lang="ts">
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import type { RouteLocationRaw } from "vue-router";
import { useRoute, useRouter } from "vue-router";

import type { BreadcrumbItem } from "@/components/Common/index";
import localize from "@/utils/localization";

import GLink from "@/components/BaseComponents/GLink.vue";
import Heading from "@/components/Common/Heading.vue";

interface Props {
    /** Array of items to display in the breadcrumb */
    items: BreadcrumbItem[];
}

const props = defineProps<Props>();

const router = useRouter();
const route = useRoute();

function isPathActive(path: RouteLocationRaw): boolean {
    return route.path === router.resolve(path).path;
}

// GLink takes a path string, while items may pass a named route location
function resolvePath(path: RouteLocationRaw): string {
    return typeof path === "string" ? path : router.resolve(path).fullPath;
}
</script>

<template>
    <div class="breadcrumb-heading mb-2">
        <Heading h1 separator inline size="lg" class="breadcrumb-heading-header mr-2 mb-0">
            <span v-for="(item, index) in props.items" :key="index" class="breadcrumb-heading-crumb">
                <GLink
                    v-if="item.to && !isPathActive(item.to)"
                    v-g-tooltip.hover.bottom
                    class="breadcrumb-heading-header-active"
                    :title="`Go back to ${localize(item.title)}`"
                    :to="resolvePath(item.to)">
                    <FontAwesomeIcon v-if="item.icon" :icon="item.icon" />
                    {{ localize(item.title) }}
                </GLink>
                <span v-else class="breadcrumb-heading-header-inactive">
                    <FontAwesomeIcon v-if="item.icon" :icon="item.icon" />
                    {{ localize(item.title) }}
                </span>

                <sup v-if="item.superText" class="breadcrumb-heading-header-beta">
                    {{ localize(item.superText) }}
                </sup>

                <span v-if="index < items.length - 1" class="breadcrumb-separator"> / </span>
            </span>
        </Heading>

        <slot />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

.breadcrumb-heading {
    display: flex;

    .breadcrumb-heading-header {
        flex-grow: 1;
        min-width: 0;

        :deep(.separator) {
            grid-template-columns: 1rem 1fr 1rem;
        }

        :deep(h1) {
            overflow: hidden;
        }

        // A crumb is a unit only when the trail wraps (compact viewports).
        .breadcrumb-heading-crumb {
            display: contents;
        }

        .breadcrumb-heading-header-active {
            // Same weight as the inactive crumbs and the heading around them
            font-weight: inherit;
            min-width: 0;
            overflow: hidden;
            white-space: nowrap;
            text-overflow: ellipsis;
            flex-shrink: 1;

            &:hover {
                cursor: pointer;
            }
        }

        .breadcrumb-heading-header-inactive {
            white-space: nowrap;
            flex-shrink: 0;
        }

        .breadcrumb-separator {
            flex-shrink: 0;
        }

        .breadcrumb-heading-header-beta {
            color: var(--color-grey-500);
            white-space: nowrap;
            flex-shrink: 0;
        }
    }

    // One line cannot hold the trail on a phone, and what it cut off was the current page: the
    // trail wraps between crumbs, the ancestors are shortened and the current page gets its lines.
    @include compact-viewport {
        flex-wrap: wrap;
        gap: 0.25rem 0.5rem;

        .breadcrumb-heading-header {
            flex-basis: 10rem;
            margin-right: 0 !important;

            :deep(.separator) {
                grid-template-columns: 0 1fr 0;
                gap: 0.25rem;
            }

            :deep(h1) {
                flex-wrap: wrap;
                row-gap: 0;
            }

            .breadcrumb-heading-crumb {
                display: flex;
                align-items: baseline;
                gap: 0.4em;
                min-width: 0;
            }

            .breadcrumb-heading-header-active {
                max-width: 9rem;
            }

            .breadcrumb-heading-header-inactive {
                // two lines at most: a long name would take the screen from the page below it
                display: -webkit-box;
                -webkit-box-orient: vertical;
                -webkit-line-clamp: 2;
                flex-shrink: 1;
                min-width: 0;
                overflow: hidden;
                white-space: normal;
                overflow-wrap: anywhere;
            }
        }

        // the buttons keep their height next to a title of two lines
        :slotted(*) {
            flex-shrink: 0;
            align-self: center;
        }
    }
}
</style>
