<script setup lang="ts">
withDefaults(
    defineProps<{
        layout?: "buttons" | "small" | "wide";
    }>(),
    { layout: "buttons" },
);
</script>

<template>
    <div class="tool-option" :class="layout">
        <slot />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";

.tool-option {
    display: flex;
    flex-direction: column;
    position: relative;

    &.small {
        width: 6rem;
    }

    &.wide {
        width: 12rem;
    }

    &.buttons {
        flex-direction: row;
        align-items: center;
    }

    &:not(:last-child)::after {
        content: "";
        position: absolute;
        top: 0.5rem;
        bottom: 0.5rem;
        width: 0;
        right: calc(-0.5rem - 1px);
        align-self: stretch;
        border: 1px solid $border-color;
    }

    :deep(label) {
        margin-bottom: 0;
    }

    :deep(.button) {
        height: 2rem;
        padding: 0 0.5rem;
    }
}
</style>
