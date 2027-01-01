<script setup lang="ts">
import { faChevronDown, faChevronUp } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";

import GLink from "@/components/BaseComponents/GLink.vue";

interface Props {
    detailsShowing?: boolean;
}
const props = defineProps<Props>();

const emit = defineEmits<{
    (e: "show-details", show: boolean): void;
}>();

function showDetails() {
    if (props.detailsShowing === undefined) {
        emit("show-details", true);
    } else {
        emit("show-details", !props.detailsShowing);
    }
}
</script>

<template>
    <GLink
        data-description="toggle row details"
        :aria-expanded="props.detailsShowing === undefined ? undefined : String(props.detailsShowing)"
        @click.stop="showDetails">
        <FontAwesomeIcon
            :title="props.detailsShowing ? 'Hide details' : 'Show details'"
            size="lg"
            :icon="props.detailsShowing ? faChevronUp : faChevronDown" />
    </GLink>
</template>
