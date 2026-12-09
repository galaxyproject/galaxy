<script setup lang="ts">
import { BLink } from "bootstrap-vue";
import { storeToRefs } from "pinia";
import { ref, watch } from "vue";

import { useUserFlagsStore } from "@/stores/userFlagsStore";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GProgress from "@/components/BaseComponents/GProgress.vue";

interface Props {
    querySelectionBreak: boolean;
}

const props = defineProps<Props>();

const userFlagsStore = useUserFlagsStore();
const { showSelectionQueryBreakWarning } = storeToRefs(useUserFlagsStore());

const dismissSecs = ref(10);
const dismissCountDown = ref(0);

function onDismissed() {
    dismissCountDown.value = 0;
}

function onDoNotShowAgain() {
    onDismissed();
    userFlagsStore.ignoreSelectionQueryBreakWarning();
}

watch(
    () => props.querySelectionBreak,
    () => {
        dismissCountDown.value = showSelectionQueryBreakWarning.value ? dismissSecs.value : 0;
    },
);
</script>

<template>
    <GAlert
        class="m-2"
        variant="info"
        :show="dismissCountDown"
        dismissible
        fade
        @dismissed="onDismissed"
        @dismiss-count-down="dismissCountDown = $event">
        <b>Please notice your selection has changed.</b> Manually unselecting items or adding new ones will disable the
        `select all` status.
        <GProgress
            aria-label="Time left before this notice closes"
            height="4px"
            borderless
            variant="primary"
            :max="dismissSecs"
            :show-progress="false"
            :value="dismissCountDown" />
        <BLink @click="onDoNotShowAgain">Do not show again</BLink>
    </GAlert>
</template>
