<script setup lang="ts">
import type { IconDefinition } from "@fortawesome/fontawesome-svg-core";
import { faCaretDown, faCaretRight, faFile, faFolder } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, type ComputedRef, onMounted, ref } from "vue";

import localize from "@/utils/localization";

import { getAllValues, type Option } from "./utilities";

import FormDrilldownList from "./FormDrilldownList.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GRadio from "@/components/BaseComponents/GRadio.vue";

interface Props {
    currentValue: string[];
    option: Option;
    handleClick: Function;
    multiple: boolean;
    name?: string;
    showIcons?: boolean;
    leafIcon?: IconDefinition;
    branchIcon?: IconDefinition;
}

const props = withDefaults(defineProps<Props>(), {
    name: undefined,
    leafIcon: () => faFile,
    branchIcon: () => faFolder,
});

const showChildren = ref(false);

const hasOptions: ComputedRef<boolean> = computed(() => {
    return props.option.options.length > 0;
});

// indicates if the value has been selected or not
const isChecked: ComputedRef<boolean> = computed(() => {
    const optionValue = props.option.value;
    return props.currentValue.includes(optionValue);
});

// determine required input element type
const isComponent = computed(() => {
    return props.multiple ? GCheckbox : GRadio;
});

function toggleChildren(): void {
    showChildren.value = !showChildren.value;
}

function toggleInitialization(): void {
    const childValues = getAllValues(props.option.options);
    for (const childValue of childValues) {
        if (props.currentValue.includes(childValue)) {
            showChildren.value = true;
            break;
        }
    }
}

function getOptionIcon(option: Option) {
    return option.leaf ? props.leafIcon : props.branchIcon;
}

onMounted(() => {
    toggleInitialization();
});
</script>

<template>
    <div>
        <GButton
            v-if="hasOptions"
            color="blue"
            transparent
            icon-only
            class="p-0"
            :aria-label="`${localize('Options under')} ${option.name}`"
            :aria-expanded="showChildren ? 'true' : 'false'"
            @click="toggleChildren">
            <FontAwesomeIcon v-if="showChildren" :icon="faCaretDown" class="align-checkbox" />
            <FontAwesomeIcon v-else :icon="faCaretRight" class="align-checkbox" />
        </GButton>
        <span v-if="!hasOptions" class="align-indent"></span>
        <!-- GCheckbox emits its checked state, GRadio its value (true) once selected -->
        <component
            :is="isComponent"
            :id="`drilldown-option-${option.name}`"
            class="drilldown-option"
            :disabled="option.disabled"
            :model-value="isChecked"
            :name="multiple ? undefined : name"
            :value="true"
            @update:model-value="handleClick(option.value, $event)">
            <FontAwesomeIcon v-if="props.showIcons" :icon="getOptionIcon(option)" />
            {{ option.name }}
        </component>
        <FormDrilldownList
            v-if="hasOptions"
            v-show="showChildren"
            class="indent"
            :show-icons="props.showIcons"
            :current-value="currentValue"
            :multiple="multiple"
            :name="name"
            :options="option.options"
            :handle-click="handleClick" />
    </div>
</template>

<style lang="scss" scoped>
@import "@/style/scss/theme/blue.scss";
.ui-drilldown {
    $ui-drilldown-padding: 1rem;
    $ui-drilldown-border: 0.5px solid $gray-500;

    .indent {
        padding-left: calc($ui-drilldown-padding + $ui-drilldown-padding/2);
    }
    .align-indent {
        display: inline-block;
        // As wide as the expand button, so options line up with or without children
        width: 24px;
        border-bottom: $ui-drilldown-border;
    }
    .align-checkbox {
        width: $ui-drilldown-padding;
    }
}
</style>
