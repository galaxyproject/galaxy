<script setup lang="ts">
import { faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";

import { type AnyUser, GalaxyApi, type HistorySummary, userOwnsHistory } from "@/api";
import { useToast } from "@/composables/toast";
import { useHistoryStore } from "@/stores/historyStore";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import UtcDate from "@/components/UtcDate.vue";

interface Props {
    history: HistorySummary & { scheduled_deletion_time?: string | null };
    currentUser: AnyUser;
}

const props = defineProps<Props>();

const historyStore = useHistoryStore();
const toast = useToast();

const keeping = ref(false);

// Only the owner can keep the history, and a deleted history is no longer scheduled for deletion.
const scheduledDeletionTime = computed(() =>
    userOwnsHistory(props.currentUser, props.history) && !props.history.deleted
        ? props.history.scheduled_deletion_time
        : null,
);

async function keepHistory() {
    keeping.value = true;
    try {
        const { error } = await GalaxyApi().PUT("/api/histories/{history_id}/keep", {
            params: { path: { history_id: props.history.id } },
        });
        if (error) {
            toast.error(errorMessageAsString(error), localize("Failed to keep the history"));
            return;
        }
        // Reload the history so the scheduled deletion time is cleared and the banner disappears.
        await historyStore.loadHistoryById(props.history.id);
        toast.success(localize("This history will not be deleted."));
    } finally {
        keeping.value = false;
    }
}
</script>

<template>
    <div v-if="scheduledDeletionTime" class="mx-3 mt-2" data-description="history deletion banner">
        <GAlert variant="warning" show>
            <div class="d-flex align-items-center flex-gapx-1">
                <span class="flex-grow-1">
                    <FontAwesomeIcon :icon="faTrash" fixed-width />
                    {{ localize("This history is scheduled for deletion on") }}
                    <UtcDate :date="scheduledDeletionTime" mode="pretty" />.
                </span>
                <GButton
                    size="small"
                    color="blue"
                    :disabled="keeping"
                    data-description="keep history button"
                    @click="keepHistory">
                    {{ localize("Keep this history") }}
                </GButton>
            </div>
        </GAlert>
    </div>
</template>
