<script setup lang="ts">
import { faSearch } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import GButton from "@/components/BaseComponents/GButton.vue";

/**
 * Shows and hides a search field kept behind a toggle, see `useCollapsibleSearch`.
 *
 * It sits with the other filters of its list. Where those follow the search field, the field has
 * the class `collapsible-search-field` in a `collapsible-search-group`, which opens it under them.
 */
const props = defineProps<{
    /** Whether the search field is shown */
    pressed: boolean;
    /** Whether a query filters the list. Marked on the toggle, which is all that says so while the field is hidden */
    active?: boolean;
}>();

const emit = defineEmits<{
    (e: "toggle"): void;
}>();

const title = computed(() => {
    if (props.pressed) {
        return "Hide search";
    }
    return props.active ? "Search (a filter is active)" : "Search";
});
</script>

<template>
    <GButton
        class="search-toggle"
        size="small"
        :pressed="pressed"
        :title="title"
        data-description="toggle search"
        :data-active="active ? 'true' : 'false'"
        @click="emit('toggle')">
        <span class="search-toggle-icon">
            <FontAwesomeIcon :icon="faSearch" fixed-width />
            <span v-if="active && !pressed" class="search-toggle-mark" />
        </span>
    </GButton>
</template>

<style scoped lang="scss">
.search-toggle-icon {
    position: relative;
    display: inline-flex;
}

.search-toggle-mark {
    position: absolute;
    top: -0.3rem;
    right: -0.35rem;
    width: 0.55rem;
    height: 0.55rem;
    border: 1px solid var(--background-color);
    border-radius: 50%;
    background-color: var(--color-orange-600);
}
</style>

<style lang="scss">
@import "@/style/scss/_breakpoints.scss";

// The search opens under the row of its toggle, not above it: the toggle stays where it was tapped.
@include compact-viewport {
    .collapsible-search-group {
        display: flex;
        flex-direction: column;

        > .collapsible-search-field {
            order: 1;
        }
    }
}
</style>
