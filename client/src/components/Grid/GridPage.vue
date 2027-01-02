<script setup lang="ts">
import { faPlus } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BNav, BNavItem } from "bootstrap-vue";
import { ref } from "vue";

import pagesGridConfig from "@/components/Grid/configs/pages";
import pagesPublishedGridConfig from "@/components/Grid/configs/pagesPublished";
import { GRID_LABELS } from "@/components/Page/constants";
import { useUserStore } from "@/stores/userStore";

import GButton from "@/components/BaseComponents/GButton.vue";
import Heading from "@/components/Common/Heading.vue";
import LoginRequired from "@/components/Common/LoginRequired.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import GridList from "@/components/Grid/GridList.vue";

const userStore = useUserStore();
const grid = ref<InstanceType<typeof GridList> | null>(null);

interface Props {
    activeList?: "my" | "published";
    username?: string;
}

const props = withDefaults(defineProps<Props>(), {
    activeList: "my",
});
</script>

<template>
    <div class="d-flex flex-column">
        <div class="d-flex">
            <Heading h1 separator inline size="lg" class="flex-grow-1 mb-2">{{ GRID_LABELS.heading }}</Heading>
            <SearchToggle
                v-if="grid?.searchCollapsible"
                class="mb-2 mr-1"
                outline
                color="blue"
                :pressed="grid.searchVisible"
                :active="grid.searchActive"
                @toggle="grid.toggleSearch()" />
            <div v-if="!userStore.isAnonymous">
                <GButton id="page-create" size="small" outline color="blue" to="/pages/create">
                    <FontAwesomeIcon :icon="faPlus" />
                    <span>{{ GRID_LABELS.createButton }}</span>
                </GButton>
            </div>
        </div>
        <BNav pills justified class="mb-2">
            <BNavItem
                id="pages-my-tab"
                :active="activeList === 'my'"
                :disabled="userStore.isAnonymous"
                to="/pages/list">
                {{ GRID_LABELS.myTab }}
                <LoginRequired v-if="userStore.isAnonymous" target="pages-my-tab" :title="GRID_LABELS.loginRequired" />
            </BNavItem>
            <BNavItem :active="activeList === 'published'" to="/pages/list_published">
                {{ GRID_LABELS.publicTab }}
            </BNavItem>
        </BNav>
        <GridList v-if="activeList === 'my'" ref="grid" :grid-config="pagesGridConfig" embedded />
        <GridList
            v-else
            ref="grid"
            :grid-config="pagesPublishedGridConfig"
            :username-search="props.username"
            embedded />
    </div>
</template>
