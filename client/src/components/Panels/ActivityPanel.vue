<script setup lang="ts">
import { computed } from "vue";

import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";

interface Props {
    title: string;
    goToAllTitle?: string;
    href?: string;
    goToAllDataDescription?: string;
}

const props = withDefaults(defineProps<Props>(), {
    goToAllTitle: undefined,
    href: undefined,
    goToAllDataDescription: undefined,
});

const emit = defineEmits(["goToAll"]);

const hasGoToAll = computed(() => props.goToAllTitle && props.href);
</script>

<template>
    <div class="activity-panel" :data-description="props.title" aria-labelledby="activity-panel-heading">
        <div class="activity-panel-header">
            <nav unselectable="on" class="activity-panel-header-top">
                <slot name="activity-panel-header-top">
                    <h2 id="activity-panel-heading" v-localize class="activity-panel-heading h-sm">
                        {{ props.title }}
                    </h2>
                </slot>

                <GButtonGroup>
                    <slot name="header-buttons" />
                </GButtonGroup>
            </nav>

            <slot name="header" class="activity-panel-header-description" />
            <GButton
                v-if="hasGoToAll"
                class="activity-panel-footer"
                color="blue"
                :data-description="goToAllDataDescription"
                :to="props.href"
                size="small"
                @click="emit('goToAll')">
                {{ props.goToAllTitle }}
            </GButton>
        </div>

        <div class="activity-panel-body">
            <slot />
        </div>
    </div>
</template>

<style lang="scss" scoped>
@import "@/style/scss/theme/blue.scss";

.activity-panel {
    height: 100%;
    display: flex;
    flex-flow: column;
    padding: 0.5rem 1rem;
    background-color: $brand-light;

    .activity-panel-header {
        padding-bottom: 0.5rem;

        .activity-panel-header-top {
            display: flex;
            align-items: center;
            justify-content: space-between;
            min-height: 2rem;

            .activity-panel-heading {
                margin: 0;
            }
        }
    }

    .activity-panel-body {
        display: flex;
        flex-direction: column;
        flex-grow: 1;
        overflow-y: auto;
        position: relative;
        // Room for the 4px focus ring (2px offset + 2px outline) that overflow would clip at the panel edge
        padding-inline: 0.25rem;
        margin-inline: -0.25rem;
    }

    .activity-panel-footer {
        margin-top: 0.5rem;
        width: 100%;
        font-weight: bold;
    }
}
</style>
