<script setup lang="ts">
import { faArchive, faBurn, faUsers } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";
import { useRouter } from "vue-router";

import { type HistorySummary, userOwnsHistory } from "@/api";
import { Toast } from "@/composables/toast";
import { useEventStore } from "@/stores/eventStore";
import { useHistoryStore } from "@/stores/historyStore";
import { useUserStore } from "@/stores/userStore";
import { errorMessageAsString } from "@/utils/simple-error";

import GBadge from "@/components/BaseComponents/GBadge.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const router = useRouter();
const historyStore = useHistoryStore();
const userStore = useUserStore();

interface Props {
    historyId: string;
    filters?: Record<string, string | boolean>;
    inline?: boolean;
    thin?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    filters: undefined,
    inline: false,
    thin: true,
});

const history = computed(() => historyStore.getHistoryById(props.historyId));

const canSwitch = computed(
    () =>
        !!history.value &&
        !history.value.archived &&
        !history.value.purged &&
        userOwnsHistory(userStore.currentUser, history.value),
);

const linkTitle = computed(() => {
    if (props.filters && history.value && userOwnsHistory(userStore.currentUser, history.value)) {
        return "Switch to history and view dataset";
    }

    if (historyStore.currentHistoryId === props.historyId) {
        return "This is your current history";
    }

    if (canSwitch.value) {
        return "Switch to this history";
    }

    return "View in new tab";
});

const tag = computed(() => {
    if (props.inline) {
        return "span";
    }
    return "div";
});

async function onClick(event: MouseEvent, history: HistorySummary) {
    const eventStore = useEventStore();
    // Always open in new tab for ctrl+click
    if (eventStore.isCtrlKey(event)) {
        viewHistoryInNewTab(history);
        return;
    }

    try {
        // Apply filters if available and user owns history
        if (props.filters && userOwnsHistory(userStore.currentUser, history)) {
            await historyStore.applyFilters(history.id, props.filters);
            return;
        }

        // If current history is selected, do nothing
        if (historyStore.currentHistoryId === history.id) {
            return;
        }

        // Switch to history if possible
        if (canSwitch.value) {
            await historyStore.setCurrentHistory(history.id);
            return;
        }

        // Fallback to open in new tab
        viewHistoryInNewTab(history);
    } catch (error) {
        Toast.error(errorMessageAsString(error));
    }
}

function viewHistoryInNewTab(history: HistorySummary) {
    const routeData = router.resolve(`/histories/view?id=${history.id}`);
    window.open(routeData.href, "_blank");
}

const linkClass = computed(() => {
    return props.inline ? ["history-link-inline"] : ["history-link"];
});
</script>

<template>
    <component :is="tag">
        <GBadge
            v-if="historyStore.getHistoryLoadError(props.historyId)"
            v-g-tooltip
            :title="errorMessageAsString(historyStore.getHistoryLoadError(props.historyId))"
            variant="danger">
            Error loading history
        </GBadge>
        <LoadingSpan v-else-if="!history" />
        <component :is="tag" v-else :class="linkClass" data-description="switch to history link">
            <GLink
                class="history-link-click"
                tooltip
                :thin="thin"
                data-description="switch to history link"
                :title="linkTitle"
                @click.stop="onClick($event, history)">
                <span class="history-link-name">{{ history.name }}</span>
            </GLink>

            <FontAwesomeIcon v-if="history.purged" :icon="faBurn" fixed-width />
            <FontAwesomeIcon v-else-if="history.archived" :icon="faArchive" fixed-width />

            <FontAwesomeIcon
                v-if="!userOwnsHistory(userStore.currentUser, history)"
                v-g-tooltip.hover
                title="You do not own this history"
                :icon="faUsers"
                fixed-width />
        </component>
    </component>
</template>

<style scoped>
.history-link {
    display: flex;
    gap: 1px;
    align-items: baseline;
}

.history-link :deep(.g-link) {
    text-align: start;
}
</style>
