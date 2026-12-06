<script setup lang="ts">
import { faArchive, faBurn, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";

import { type HistorySummary, userOwnsHistory } from "@/api";
import { useUserStore } from "@/stores/userStore";
import localize from "@/utils/localization";

import UtcDate from "../UtcDate.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";

const userStore = useUserStore();
const { currentUser } = storeToRefs(userStore);

const props = defineProps<{
    history: HistorySummary;
    includeCount?: boolean;
    detailedTime?: boolean;
}>();
</script>

<template>
    <div class="d-flex align-items-center flex-gapx-1">
        <GBadge v-if="props.includeCount" pill :title="localize('Amount of items in history')">
            {{ history.count }} {{ localize("items") }}
        </GBadge>
        <GBadge v-if="history.update_time" pill :title="localize('Last edited')">
            <span v-if="props.detailedTime" v-localize>last edited </span>
            <UtcDate :date="history.update_time" mode="elapsed" />
        </GBadge>
        <GBadge v-if="props.history.purged" pill title="Permanently deleted" variant="warning" :status-icon="false">
            <FontAwesomeIcon :icon="faBurn" fixed-width />
            <span class="sr-only">{{ localize("Permanently deleted") }}</span>
        </GBadge>
        <GBadge v-else-if="history.deleted" pill title="Deleted" variant="danger" :status-icon="false">
            <FontAwesomeIcon :icon="faTrash" fixed-width />
            <span class="sr-only">{{ localize("Deleted") }}</span>
        </GBadge>
        <GBadge v-if="history.archived && userOwnsHistory(currentUser, props.history)" pill title="Archived">
            <FontAwesomeIcon :icon="faArchive" fixed-width />
            <span class="sr-only">{{ localize("Archived") }}</span>
        </GBadge>
    </div>
</template>
