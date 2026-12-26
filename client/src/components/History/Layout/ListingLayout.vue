<script setup lang="ts">
import { nextTick, ref, watch } from "vue";

import IntersectionObservable from "./IntersectionObservable.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const props = defineProps<{
    items: any[];
    queryKey?: string;
    dataKey?: string;
    loading?: boolean;
    offset?: number;
}>();

const emit = defineEmits<{
    (e: "scroll", currentOffset: number): void;
}>();

const root = ref<HTMLDivElement>();
const currentOffset = ref(0);

watch(
    () => currentOffset.value,
    (offset) => emit("scroll", offset),
);

watch(
    () => props.queryKey,
    () => {
        root.value?.scrollTo({
            top: 0,
        });
    },
);

watch(
    () => props.offset,
    async (offset) => {
        await nextTick();
        if (offset !== undefined) {
            scrollToOffset(offset);
        }
    },
    { immediate: true },
);

function scrollToOffset(offset: number) {
    const element = root.value?.querySelector(`.listing-layout-item[data-index="${offset}"]`);
    element?.scrollIntoView();
}

// The observer only reports rows whose visibility changed, so the rows in view are tracked across callbacks.
const visibleRows = new Set<Element>();

const observer = new IntersectionObserver(
    (entries) => {
        for (const entry of entries) {
            if (entry.isIntersecting) {
                visibleRows.add(entry.target);
            } else {
                visibleRows.delete(entry.target);
            }
        }
        for (const row of visibleRows) {
            // Unmounted rows are unobserved and never reported as leaving the view.
            if (!row.isConnected) {
                visibleRows.delete(row);
            }
        }
        const indices = Array.from(visibleRows, (row) => parseInt(row.getAttribute("data-index") ?? "0"));
        currentOffset.value = indices.length > 0 ? Math.min(...indices) : 0;
    },
    { root: root.value },
);

function getKey(item: unknown, index: number): PropertyKey {
    if (props.dataKey) {
        return (item as Record<string, PropertyKey>)[props.dataKey] ?? index;
    } else {
        return index;
    }
}

const internalItems = ref<any>([]);
let renderedQueryKey: string | undefined;

// About one collapsed row: a user scrolled less than this is still watching the top of the list.
const NEAR_TOP_PX = 40;

async function forceItemsRefresh() {
    internalItems.value = [];
    await nextTick();
    internalItems.value = props.items;
}

watch(
    () => props.items,
    async () => {
        if (props.queryKey === renderedQueryKey) {
            // New or changed items of the listing on screen, e.g. from polling: patch the rows in
            // place. Recreating them would drop the row the browser anchors the scroll position
            // to, and the rows the user is reading would jump down whenever new items arrive.
            const firstKey = internalItems.value.length ? getKey(internalItems.value[0], 0) : undefined;
            const nearTop = (root.value?.scrollTop ?? 0) < NEAR_TOP_PX;
            internalItems.value = props.items;
            if (nearTop && props.items.length && getKey(props.items[0], 0) !== firstKey) {
                // Keeping the rows in view in place would hide new items at the top from a user
                // who scrolled only a few pixels down, so show them instead.
                await nextTick();
                root.value?.scrollTo({ top: 0 });
            }
            return;
        }
        renderedQueryKey = props.queryKey;
        // A different listing, e.g. another history, filter or drilled-down collection: recreate
        // all rows so the IntersectionObserver reports the new items. Otherwise a stale offset
        // from the previous listing can survive and the wrong range of items gets fetched.
        await forceItemsRefresh();
    },
    { immediate: true },
);
</script>

<template>
    <div ref="root" class="listing-layout">
        <IntersectionObservable
            v-for="(item, i) in internalItems"
            :key="getKey(item, i)"
            class="listing-layout-item"
            :data-index="i"
            :observer="observer">
            <slot name="item" :item="item" :current-offset="i" />
        </IntersectionObservable>
        <LoadingSpan v-if="props.loading" class="m-2" message="Loading" />
    </div>
</template>

<style scoped lang="scss">
.listing-layout {
    position: absolute;
    width: 100%;
    height: 100%;
    overflow-y: scroll;
}
</style>
