<script setup lang="ts">
import { computed } from "vue";

import type { PublishedItem } from "./models/PublishedItem";

import ActivityBar from "@/components/ActivityBar/ActivityBar.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import FlexPanel from "@/components/Panels/FlexPanel.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";

interface Props {
    item?: PublishedItem;
    overridePath?: string;
}

const props = defineProps<Props>();

const modelTitle = computed(() => {
    const modelClass = props.item?.model_class ?? "Item";
    if (modelClass == "StoredWorkflow") {
        return "Workflow";
    }
    return modelClass;
});

const plural = computed(() => {
    if (modelTitle.value === "History") {
        return "Histories";
    }
    if (modelTitle.value === "Page") {
        return "Notebooks";
    }
    return `${modelTitle.value}s`;
});

const pluralSlug = computed(() => {
    if (modelTitle.value === "History") {
        return "histories";
    }
    return `${modelTitle.value.toLowerCase()}s`;
});

const owner = computed(() => {
    if (props.item?.author_deleted) {
        return "Archived author";
    }
    return props.item?.owner ?? props.item?.username ?? "Unavailable";
});

const gravatarSource = computed(() => `https://secure.gravatar.com/avatar/${props.item?.email_hash}?d=identicon`);
const pluralPath = computed(() => props.overridePath ?? pluralSlug.value);
const publishedByUser = computed(() => `/${pluralPath.value}/list_published?f-username=${owner.value}`);
const urlAll = computed(() => `/${pluralPath.value}/list_published`);
</script>

<template>
    <div id="columns" class="d-flex">
        <ActivityBar />

        <div id="center" class="my-3 px-3 w-100 overflow-auto d-flex flex-column">
            <slot />
        </div>

        <FlexPanel side="right">
            <div v-if="modelTitle" class="m-3">
                <h1 class="h-sm">About this {{ modelTitle }}</h1>

                <h2 class="h-md text-break">{{ props.item?.title ?? props.item?.name }}</h2>

                <img :src="gravatarSource" alt="user avatar" />

                <StatelessTags v-if="props.item?.tags" class="tags mt-2" :model-value="props.item.tags" disabled />

                <br />

                <h2 class="h-sm">Author</h2>

                <div>{{ owner }}</div>

                <hr />

                <h2 class="h-sm">Related {{ plural }}</h2>

                <div>
                    <router-link class="d-inline-block py-1" :to="urlAll">All published {{ plural }}</router-link>
                </div>

                <div v-if="!props.item?.author_deleted">
                    <router-link class="d-inline-block py-1" :to="publishedByUser">
                        Published {{ plural }} by {{ owner }}
                    </router-link>
                </div>
            </div>
            <LoadingSpan v-else message="Loading item details" />

            <div class="flex-fill" />
        </FlexPanel>
    </div>
</template>
