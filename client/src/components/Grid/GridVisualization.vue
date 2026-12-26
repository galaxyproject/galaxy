<script setup lang="ts">
import { BNav, BNavItem } from "bootstrap-vue";
import { ref } from "vue";

import visualizationsGridConfig from "@/components/Grid/configs/visualizations";
import visualizationsPublishedGridConfig from "@/components/Grid/configs/visualizationsPublished";
import visualizationsSharedGridConfig from "@/components/Grid/configs/visualizationsShared";
import { useUserStore } from "@/stores/userStore";

import Heading from "@/components/Common/Heading.vue";
import LoginRequired from "@/components/Common/LoginRequired.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import GridList from "@/components/Grid/GridList.vue";

const userStore = useUserStore();
const grid = ref<InstanceType<typeof GridList> | null>(null);

interface Props {
    activeList?: "my" | "shared" | "published";
    username?: string;
}

const props = withDefaults(defineProps<Props>(), {
    activeList: "my",
    username: undefined,
});
</script>

<template>
    <div class="d-flex flex-column">
        <div class="d-flex">
            <Heading h1 separator inline size="lg" class="flex-grow-1 mb-2">Visualizations</Heading>
            <SearchToggle
                v-if="grid?.searchCollapsible"
                class="mb-2"
                outline
                color="blue"
                :pressed="grid.searchVisible"
                :active="grid.searchActive"
                @toggle="grid.toggleSearch()" />
        </div>
        <BNav pills justified class="mb-2">
            <BNavItem
                id="visualizations-my-tab"
                :active="activeList === 'my'"
                :disabled="userStore.isAnonymous"
                to="/visualizations/list">
                My Visualizations
                <LoginRequired
                    v-if="userStore.isAnonymous"
                    target="visualizations-my-tab"
                    title="Manage your Visualizations" />
            </BNavItem>
            <BNavItem
                id="visualizations-shared-tab"
                :active="activeList === 'shared'"
                :disabled="userStore.isAnonymous"
                to="/visualizations/list_shared">
                Shared with Me
                <LoginRequired
                    v-if="userStore.isAnonymous"
                    target="visualizations-shared-tab"
                    title="Manage your Visualizations" />
            </BNavItem>
            <BNavItem :active="activeList === 'published'" to="/visualizations/list_published">
                Public Visualizations
            </BNavItem>
        </BNav>
        <GridList v-if="activeList === 'my'" ref="grid" :grid-config="visualizationsGridConfig" embedded />
        <GridList
            v-else-if="activeList === 'shared'"
            ref="grid"
            :grid-config="visualizationsSharedGridConfig"
            embedded />
        <GridList
            v-else
            ref="grid"
            :grid-config="visualizationsPublishedGridConfig"
            embedded
            :username-search="props.username" />
    </div>
</template>
