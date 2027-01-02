<script setup lang="ts">
import { ref, watch } from "vue";

import { useCompactShell } from "@/composables/useCompactShell";
import { useNarrowTouchViewport } from "@/composables/useCompactViewport";

import type { PublishedItem } from "./models/PublishedItem";

import PublishedItemAbout from "./PublishedItemAbout.vue";
import ActivityBar from "@/components/ActivityBar/ActivityBar.vue";
import FlexPanel from "@/components/Panels/FlexPanel.vue";

interface Props {
    item?: PublishedItem;
    overridePath?: string;
}

const props = defineProps<Props>();

const { isCompact } = useCompactShell();

// An upright tablet has no room for the details next to the item and the activity bar's panel.
const { isNarrowTouch } = useNarrowTouchViewport();
const aboutPanel = ref<InstanceType<typeof FlexPanel> | null>(null);
const aboutShownWhenWide = ref(true);
watch(isNarrowTouch, (narrow) => {
    if (aboutPanel.value) {
        if (narrow) {
            aboutShownWhenWide.value = aboutPanel.value.show;
        }
        aboutPanel.value.show = !narrow && aboutShownWhenWide.value;
    }
});
</script>

<template>
    <div id="columns" class="d-flex" :class="{ 'compact-shell': isCompact }">
        <ActivityBar />

        <div id="center" class="my-3 px-3 w-100 overflow-auto d-flex flex-column">
            <slot />

            <!-- A side panel would cover the item on a compact viewport: the details follow it instead. -->
            <PublishedItemAbout
                v-if="isCompact"
                class="border-top mt-3 pt-3"
                :item="props.item"
                :override-path="props.overridePath" />
        </div>

        <FlexPanel v-if="!isCompact" ref="aboutPanel" side="right" :initially-shown="!isNarrowTouch">
            <PublishedItemAbout class="m-3" :item="props.item" :override-path="props.overridePath" />

            <div class="flex-fill" />
        </FlexPanel>
    </div>
</template>

<style scoped lang="scss">
// The item keeps its height and the details follow it, instead of both sharing one screen.
.compact-shell #center > :deep(*) {
    flex-shrink: 0;
}
</style>
