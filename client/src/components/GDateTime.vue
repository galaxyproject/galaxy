<script setup lang="ts">
import { BInputGroup } from "bootstrap-vue";
import type { Tuple } from "types/utilityTypes";
import { computed } from "vue";

import localize from "@/utils/localization";

import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";

/**
 * A date input and a time input for one moment. They are named only "Date" and "Time", so put it in a
 * labelled `<fieldset>`, such as a `BFormGroup` with a `label` and no `label-for`.
 */
const props = defineProps<{
    modelValue: Date;
}>();

const emit = defineEmits<{
    (e: "update:modelValue", value: Date): void;
}>();

const date = computed(() => {
    const year = props.modelValue.getFullYear().toString().padStart(4, "0");
    const month = (props.modelValue.getMonth() + 1).toString().padStart(2, "0");
    const day = props.modelValue.getDate().toString().padStart(2, "0");

    return `${year}-${month}-${day}`;
});

const time = computed(() => {
    const hours = props.modelValue.getHours().toString().padStart(2, "0");
    const minutes = props.modelValue.getMinutes().toString().padStart(2, "0");

    return `${hours}:${minutes}`;
});

function updateDate(newDate: string | null) {
    const matches = newDate?.match(/(\d{4})-(\d{2})-(\d{2})/);

    if (matches?.length && matches.length >= 4) {
        const [_v, year, month, day] = matches as Tuple<4, string>;

        const date = new Date(props.modelValue);

        try {
            date.setFullYear(parseInt(year));
            date.setDate(1);
            date.setMonth(0);
            date.setMonth(parseInt(month) - 1);
            date.setDate(parseInt(day));
        } finally {
            emit("update:modelValue", date);
        }
    }
}

function updateTime(newTime: string | null) {
    const matches = newTime?.match(/(\d{2}):(\d{2})/);

    if (matches?.length && matches.length >= 3) {
        const [_v, hours, minutes] = matches as Tuple<3, string>;

        const date = new Date(props.modelValue);

        try {
            date.setHours(parseInt(hours), parseInt(minutes));
        } finally {
            emit("update:modelValue", date);
        }
    }
}
</script>

<template>
    <BInputGroup>
        <GFormInput :model-value="date" type="date" :aria-label="localize('Date')" @update:model-value="updateDate" />
        <GFormInput :model-value="time" type="time" :aria-label="localize('Time')" @update:model-value="updateTime" />
    </BInputGroup>
</template>
