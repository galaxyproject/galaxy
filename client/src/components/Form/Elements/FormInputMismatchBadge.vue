<script setup lang="ts">
import { faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";

import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

const emit = defineEmits(["stop-flagging"]);
</script>

<template>
    <GBadge class="form-input-changed-input-badge" pill variant="info">
        <span v-localize v-g-tooltip.hover title="This input has a different value than in the original run">
            Changed Input
        </span>
        <GButton
            class="p-0"
            transparent
            size="small"
            icon-only
            pill
            title="Stop flagging inputs that do not match the original run"
            tooltip
            @click="emit('stop-flagging')">
            <FontAwesomeIcon :icon="faTimes" fixed-width />
        </GButton>
    </GBadge>
</template>

<style scoped lang="scss">
.form-input-changed-input-badge {
    display: flex;
    gap: 0.25rem;
    align-items: center;
}
</style>
