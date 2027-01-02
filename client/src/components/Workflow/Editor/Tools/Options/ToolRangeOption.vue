<script setup lang="ts">
import { computed } from "vue";

import { useUid } from "@/composables/utils/uid";

import ToolOption from "./ToolOption.vue";
import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";

const props = defineProps<{
    label: string;
    display: string;
    option: string;
    min: number;
    max: number;
    layout?: "small" | "wide";
}>();

const model = defineModel<number>({ required: true });

const id = useUid(`${props.option}-`);

const rangeValue = computed({
    get: () => `${model.value}`,
    set: (value: string) => {
        model.value = parseInt(value);
    },
});
</script>

<template>
    <ToolOption :layout="layout ?? 'small'">
        <label :for="id" class="range-label">
            <span class="font-weight-bold">{{ label }}</span>
            {{ display }}
        </label>
        <GFormInput :id="id" v-model="rangeValue" :data-option="option" type="range" :min="min" :max="max" step="1" />
    </ToolOption>
</template>

<style scoped lang="scss">
.range-label {
    display: flex;
    justify-content: space-between;
}
</style>
