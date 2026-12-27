<script setup lang="ts">
import { faCheckSquare, faSquare } from "@fortawesome/free-regular-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { refDebounced } from "@vueuse/core";
import { computed, type ComputedRef, onMounted, type PropType, ref, watch } from "vue";
import Multiselect from "vue-multiselect";

import { useFilterObjectArray } from "@/composables/filter";
import { uid } from "@/utils/utils";

import { type DataOption, isDataOption, itemUniqueKey } from "./FormData/types";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";

// vue-multiselect's types only allow a string here, but at runtime an explicit null
// (not just omitting the prop) suppresses the label instead of falling back to its
// default text -- its .d.ts doesn't account for that.
const noLabel = null as unknown as string;

type SelectValue = Record<string, unknown> | string | number | null;
type ValueWithTags = SelectValue & { tags: string[] };

interface SelectOption {
    label: string;
    value: SelectValue;
    key?: string;
}

const props = defineProps({
    // Factory so each instance gets its own id; a literal default is evaluated once per module.
    id: { type: String, default: () => `form-select-${uid()}` },
    disabled: {
        type: Boolean,
        default: false,
    },
    multiple: {
        type: Boolean,
        default: false,
    },
    optional: {
        type: Boolean,
        default: false,
    },
    /** A required select without a value starts on its first option unless this is false. */
    defaultToFirstOption: {
        type: Boolean,
        default: true,
    },
    options: {
        type: Array as PropType<Array<SelectOption>>,
        required: true,
    },
    placeholder: {
        type: String,
        default: "Select Value",
    },
    modelValue: {
        type: [String, Number, Object, Array] as PropType<SelectValue | SelectValue[]>,
        default: null,
    },
});

const emit = defineEmits<{
    (e: "update:modelValue", value: SelectValue | Array<SelectValue>): void;
    (e: "search-change", query: string): void;
}>();

const filter = ref("");
const { filtered: filteredOptions, pending: filterPending } = useFilterObjectArray(() => props.options, filter, [
    "label",
    ["value", "tags"],
]);

// Debounced upward emit so consumers (e.g. ``FormData`` paginating against the
// backend) can refetch on typing without firing on every keystroke. The local
// ``filter`` ref still updates immediately so ``filteredOptions`` provides
// instant client-side narrowing within already-loaded options while the
// backend round-trip is in flight.
const debouncedFilter = refDebounced(filter, 300);
watch(debouncedFilter, (value) => {
    emit("search-change", value);
});

/**
 * When there are more options than this, push selected options to the end
 */
const optionReorderThreshold = 8;

const reorderedOptions = computed(() => {
    let result;
    if (!props.multiple || filteredOptions.value.length <= optionReorderThreshold) {
        result = filteredOptions.value;
    } else {
        const selectedOptions: SelectOption[] = [];
        const unselectedOptions: SelectOption[] = [];

        filteredOptions.value.forEach((option) => {
            if (isSelected(option.value)) {
                selectedOptions.push(option);
            } else {
                unselectedOptions.push(option);
            }
        });

        result = [...unselectedOptions, ...selectedOptions];
    }
    return result.map(getSelectOption);
});

/**
 * Tracks if the select field has options
 */
const hasOptions: ComputedRef<Boolean> = computed(() => {
    return props.options.length > 0;
});

/**
 * Provides initial value if necessary
 */
const initialValue: ComputedRef<SelectValue> = computed(() => {
    if (props.modelValue === null && !props.optional && props.defaultToFirstOption && hasOptions.value) {
        const v = props.options[0];
        if (v) {
            return v.value;
        }
    }
    return null;
});

/**
 * Configure selected label
 */
const selectedLabel: ComputedRef<string> = computed(() => {
    return props.multiple ? "Selected" : "";
});

/**
 * Tracks selected values
 */
const selectedValues = computed(() => (Array.isArray(props.modelValue) ? props.modelValue : [props.modelValue]));

/**
 * Tracks selected keys in case of form data options
 */
const selectedKeys = computed(() => {
    return selectedValues.value
        .map((v) => (isDataOptionObject(v) ? itemUniqueKey(v) : undefined))
        .filter((v) => v !== undefined);
});

/**
 * Whether current value(s) will be tracked by key or value
 */
const trackBy = computed(() => {
    return selectedKeys.value.length > 0 ? "key" : "value";
});

/**
 * Tracks current value and emits changes
 */
const currentValue = computed({
    get: () => {
        // Preserve the order of props.modelValue
        const values = Array.isArray(props.modelValue) ? props.modelValue : [props.modelValue];
        return values
            .map((val) => {
                // Find the matching option in props.options
                const option = props.options.find(
                    (opt) =>
                        isSelected(opt.value) &&
                        (isDataOptionObject(val)
                            ? isDataOptionObject(opt.value) && itemUniqueKey(opt.value) === itemUniqueKey(val)
                            : opt.value === val),
                );
                return option ? getSelectOption(option) : undefined;
            })
            .filter((v) => v !== undefined);
    },
    set: (val: Array<SelectOption> | SelectOption): void => {
        if (Array.isArray(val)) {
            if (val.length > 0) {
                const values: Array<SelectValue> = val.map((v: SelectOption) => v.value);
                emit("update:modelValue", values);
            } else {
                emit("update:modelValue", null);
            }
        } else {
            emit("update:modelValue", val ? val.value : null);
        }
    },
});

/**
 * Stable identifier for an option, so an option can be addressed by what it selects
 * rather than by its position in the list or its rendered label.
 */
function optionIdentifier(option: SelectOption): string {
    if (option.key !== undefined) {
        return option.key;
    }
    if (typeof option.value === "string" || typeof option.value === "number") {
        return String(option.value);
    }
    return option.label;
}

/**
 * Identifier of the selected option, exposed on the root element. Only meaningful
 * for single selects, where exactly one option can be selected.
 */
const selectedValueIdentifier = computed(() => {
    if (props.multiple) {
        return undefined;
    }
    const selected = currentValue.value[0];
    return selected ? optionIdentifier(selected) : undefined;
});

/**
 * Ensures that an initial value is selected for non-optional inputs
 */
function setInitialValue(): void {
    if (initialValue.value) {
        emit("update:modelValue", initialValue.value);
    }
}

function getSelectOption(option: SelectOption): SelectOption {
    if (isDataOptionObject(option.value)) {
        return {
            ...option,
            key: itemUniqueKey(option.value),
        };
    }
    return option;
}

/**
 * Watches changes in select options and adjusts initial value if necessary
 */
watch(
    () => props.options,
    () => {
        setInitialValue();
    },
);

/**
 * Sets initial value if necessary
 */
onMounted(() => {
    setInitialValue();
});

function isValueWithTags(item: SelectValue): item is ValueWithTags {
    return item !== null && typeof item === "object" && (item as ValueWithTags).tags !== undefined;
}

function isDataOptionObject(item: SelectValue): item is DataOption {
    return !!item && typeof item === "object" && isDataOption(item);
}

function onSearchChange(search: string): void {
    filter.value = search;
}

function isSelected(item: SelectValue): boolean {
    if (isDataOptionObject(item)) {
        return selectedKeys.value.includes(itemUniqueKey(item));
    }
    return selectedValues.value.includes(item);
}
</script>

<template>
    <div :data-selected-value="selectedValueIdentifier">
        <Multiselect
            v-if="hasOptions"
            :id="id"
            v-model="currentValue"
            :name="id"
            :data-filter-pending="filterPending ? 'true' : undefined"
            :allow-empty="optional || multiple"
            :close-on-select="!multiple"
            :disabled="disabled"
            :deselect-label="noLabel"
            label="label"
            :multiple="multiple"
            :options="reorderedOptions"
            :placeholder="placeholder"
            :selected-label="selectedLabel"
            :select-label="noLabel"
            :track-by="trackBy"
            :internal-search="false"
            @search-change="onSearchChange">
            <template v-slot:option="{ option }">
                <!-- Replace recycled option content when its identity changes. -->
                <div
                    :key="`${option.label}:${String(option.value)}`"
                    class="d-flex align-items-center justify-content-between"
                    :data-option-value="optionIdentifier(option)">
                    <div>
                        <span>{{ option.label }}</span>
                        <StatelessTags
                            v-if="isValueWithTags(option.value)"
                            class="tags mt-2"
                            :model-value="option.value.tags"
                            disabled />
                    </div>
                    <FontAwesomeIcon v-if="isSelected(option.value)" :icon="faCheckSquare" />
                    <FontAwesomeIcon v-else :icon="faSquare" />
                </div>
            </template>
            <template v-slot:afterList>
                <slot name="after-list" />
            </template>
        </Multiselect>
        <slot v-else name="no-options">
            <GAlert v-localize class="w-100" variant="warning" show> No options available. </GAlert>
        </slot>
    </div>
</template>
