<script setup lang="ts">
import { faExclamation, faLink, faUnlink } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { useIntersectionObserver } from "@vueuse/core";
import { computed, onMounted, type Ref, ref, watch } from "vue";

import {
    type DCESummary,
    type HDAObject,
    type HistoryItemSummary,
    isCollectionElement,
    isDatasetElement,
    isDCE,
    isHistoryItem,
    type SampleSheetColumnDefinition,
} from "@/api";
import type { CollectionType } from "@/api/datasetCollections";
import type { HistoryContentType } from "@/api/datasets";
import { getGalaxyInstance } from "@/app";
import type { CollectionBuilderType } from "@/components/Collections/common/buildCollectionModal";
import { COLLECTION_TYPE_SHORT_LABELS } from "@/components/Collections/common/knownCollectionTypes";
import { useDatatypesMapper } from "@/composables/datatypesMapper";
import { useUid } from "@/composables/utils/uid";
import { type EventData, useEventStore } from "@/stores/eventStore";
import localize from "@/utils/localization";
import { orList } from "@/utils/strings";

import { matchCollectionType } from "./collectionMatch";
import type { DataOption, ExtendedCollectionType } from "./types";
import {
    containsDataOption,
    dataOptionFinder,
    DEFAULT_OPTIONS_PAGE_SIZE,
    findDataOption,
    isDataOption,
    isSameItem,
    itemUniqueKey,
    sameItemKey,
} from "./types";
import { BATCH, isBatchSelection, SOURCE, VARIANTS } from "./variants";

import FormSelection from "../FormSelection.vue";
import FormSelectionPreference from "../FormSelectionPreference.vue";
import FormDataContextButtons from "./FormDataContextButtons.vue";
import FormDataExtensions from "./FormDataExtensions.vue";
import FormDataSampleSheetSummary from "./FormDataSampleSheetSummary.vue";
import FormDataWorkflowRunTabs from "./FormDataWorkflowRunTabs.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import FormSelect from "@/components/Form/Elements/FormSelect.vue";
import HelpText from "@/components/Help/HelpText.vue";

type HistoryOrCollectionItem = HistoryItemSummary | DCESummary;

/**
 * These are raw API items that need to be converted to DataOption format.
 */
type SingleOrMultipleHistoryItems = HistoryOrCollectionItem | HistoryOrCollectionItem[];

/**
 * Response types from the data dialog callback.
 * DataOption[] is returned by the upload modal path for fresh uploads.
 * SingleOrMultipleHistoryItems (HistoryItemSummary and DCESummary) are returned for dataset/collection selection.
 */
type DialogResponse = DataOption[] | SingleOrMultipleHistoryItems;

type SelectOption = {
    label: string;
    value: DataOption | null;
};

type OptionsMetaEntry = {
    offset: number;
    limit: number;
    total_estimate?: number;
    has_more: boolean;
};

const props = withDefaults(
    defineProps<{
        loading?: boolean;
        multiple?: boolean;
        optional?: boolean;
        defaultLocation?: string;
        options: Record<string, Array<DataOption>>;
        pinned?: Record<string, Array<DataOption>>;
        optionsMeta?: Record<string, OptionsMetaEntry>;
        name?: string;
        modelValue?: {
            values: Array<DataOption>;
        };
        extensions?: Array<string>;
        type?: "data" | "data_collection";
        collectionTypes?: Array<CollectionType>;
        flavor?: string;
        tag?: string;
        userDefinedTitle?: string;
        workflowRun?: boolean;
        extendedCollectionType?: ExtendedCollectionType;
    }>(),
    {
        loading: false,
        multiple: false,
        optional: false,
        defaultLocation: undefined,
        modelValue: undefined,
        extensions: () => [],
        type: "data",
        collectionTypes: () => [],
        flavor: undefined,
        tag: undefined,
        userDefinedTitle: undefined,
        extendedCollectionType: () => ({}) as ExtendedCollectionType,
        pinned: () => ({}) as Record<string, Array<DataOption>>,
        optionsMeta: () => ({}) as Record<string, OptionsMetaEntry>,
        name: undefined,
    },
);

const eventStore = useEventStore();
const { datatypesMapper } = useDatatypesMapper();

/** An empty selection is valid for optional inputs and for inputs with a default file. */
const acceptsEmpty = computed(() => props.optional || Boolean(props.defaultLocation));

const $emit = defineEmits(["update:modelValue", "alert", "focus", "load-more", "search-change"]);

/** Active backend search query for this parameter. Updated when the user types
 * in the dropdown's search box (debounced upstream by ``FormSelect``). Sent in
 * both the ``search-change`` and the subsequent ``load-more`` payloads so the
 * server keeps filtering as the user paginates. */
const searchQuery = ref("");

// Determines wether values should be processed as linked or unlinked
const currentLinked = ref(true);

// Indicates which of the select field from the set of variants is currently shown
const currentField = ref(0);

// Field highlighting status
const currentHighlighting: Ref<string | null> = ref(null);

// Drag/Drop related values
const dragData: Ref<EventData[]> = ref([]);
const dragTarget: Ref<EventTarget | null> = ref(null);

const workflowTab = ref("");

const restrictsExtensions = computed(() => {
    const extensions = props.extensions;
    if (!extensions || extensions.length == 0 || extensions.indexOf("data") >= 0) {
        return false;
    } else {
        return true;
    }
});

/** Store options which need to be preserved **/
const keepOptions: Record<string, SelectOption> = {};

/** Update counter for keep-options, used to trigger a re-compute of `formattedOptions` */
const keepOptionsUpdate = ref(0);

/**
 * Determine whether the file dialog can be used or not
 */
const canBrowse = computed(() => variant.value && !!variant.value.find((v) => v.src === SOURCE.DATASET));

/**
 * A list of valid `src`s for the variant
 */
const validSrcs = computed(() => {
    return variant.value ? variant.value.map((v) => v.src) : [];
});

/**
 * Collection types a collection input is restricted to, or null (unset or empty) if it accepts any collection
 */
const restrictedCollectionTypes = computed(() => (props.collectionTypes?.length ? props.collectionTypes : null));

/**
 * Provides the currently shown source type
 */
const currentSource = computed(() => (currentVariant.value ? currentVariant.value.src : null));

/**
 * Interface between incoming input value and select field value
 */
const currentValue = computed({
    get: () => {
        const value: Array<DataOption> = [];
        if (props.modelValue) {
            for (const v of props.modelValue.values) {
                const foundEntry = findDataOption(formattedOptions.value, v, (entry) => entry.value);
                if (foundEntry && foundEntry.value) {
                    value.push(foundEntry.value);
                    if (!currentVariant.value?.multiple) {
                        break;
                    }
                }
            }
            if (value.length > 0) {
                return value;
            }
        }
        if (!currentVariant.value?.multiple && !acceptsEmpty.value && formattedOptions.value.length > 0) {
            const firstEntry = formattedOptions.value && formattedOptions.value[0];
            if (firstEntry && firstEntry.value) {
                value.push(firstEntry.value);
                return value;
            }
        }
        return undefined;
    },
    set: (val) => {
        $emit("update:modelValue", createValue(val));
    },
});

/**
 * Returns the variant i.e. attributes, of the shown select field.
 */
const currentVariant = computed(() => {
    if (variant.value && currentField.value < variant.value.length) {
        return variant.value[currentField.value];
    } else {
        return null;
    }
});

/**
 * Whether a selected value is flagged for map over, e.g. a `list:paired` collection selected for a
 * `paired` collection input. Tool form only: workflow run forms set a `flavor`, and a collection
 * given to a workflow input is passed to the workflow whole.
 */
const selectionMapsOver = computed(() => !props.flavor && !!currentValue.value?.some((v) => !!v.map_over_type));

/**
 * Whether the input is mapped over this tool: a collection on a `data` input, or a selection
 * flagged for map over
 */
const mapsOver = computed(
    () => (props.type == "data" && currentVariant.value?.src == SOURCE.COLLECTION) || selectionMapsOver.value,
);

/**
 * What each mapped over job receives for a single selected collection; unknown for multiple selections
 */
const mapOverUnit = computed((): MapOverUnit | null => {
    const [single, ...rest] = currentValue.value ?? [];
    if (!mapsOver.value || !single || rest.length > 0) {
        return null;
    }
    return mapOverUnitFor(single.map_over_type);
});

/**
 * Show batch info for a batch variant or a selection mapped over this tool
 */
const showBatchInfo = computed(
    () => !!currentVariant.value && (currentVariant.value.batch !== BATCH.DISABLED || selectionMapsOver.value),
);

/**
 * Converts and populates options for the shown select field
 */
const formattedOptions = computed(() => {
    // When the keepOptionsUpdate value changes, this computed property is re-evaluated
    keepOptionsUpdate.value;

    if (currentSource.value && currentSource.value in props.options) {
        // Map incoming values to available options. Pinned entries are
        // forced-include items returned by the server (selected values that
        // landed outside the current page window, or rerun inputs that no
        // longer exist in the active history). Treat them as keep-options.
        const pinnedForSource = (props.pinned && props.pinned[currentSource.value]) || [];
        const options = [...pinnedForSource, ...(props.options[currentSource.value] || [])];
        const result: Array<SelectOption> = [];
        options.forEach((option) => {
            const newOption = {
                label: `${option.hid}: ${option.name}${mapOverSuffix(option)}`,
                value: option || null,
            };
            if (option.keep) {
                keepOptions[itemUniqueKey(option)] = newOption;
            } else {
                const accepted = !props.tag || option.tags?.includes(props.tag);
                if (accepted) {
                    result.push(newOption);
                }
            }
        });
        // Add keep-options from other sources (page + pinned).
        const otherSources = [SOURCE.COLLECTION_ELEMENT, SOURCE.LIBRARY_DATASET];
        for (const otherSource of otherSources) {
            const pinnedForOther = (props.pinned && props.pinned[otherSource]) || [];
            const otherOptions = [...pinnedForOther, ...(props.options[otherSource] || [])];
            if (Array.isArray(otherOptions)) {
                otherOptions.forEach((option) => {
                    const keepKey = itemUniqueKey(option);
                    const sourceLabel = getSourceLabel(getSourceType(option));
                    // the server lists a selected element without the map-over type it was dropped with
                    const mapOverType = option.map_over_type || keepOptions[keepKey]?.value?.map_over_type;
                    const newOption = {
                        label: `${option.name} (as ${sourceLabel})`,
                        value: mapOverType ? { ...option, map_over_type: mapOverType } : option,
                    };
                    keepOptions[keepKey] = newOption;
                });
            }
        }
        // Populate keep-options from cache. A batch selection can carry many
        // keep-options, so look options up by key instead of scanning the list.
        // New keep-options go in front, the latest first.
        const prepended: Array<SelectOption> = [];
        const prependedIndex = new Map<string, number>();
        const resultIndex = new Map<string, number>();
        const listedItems = new Set<string>();
        result.forEach((v, index) => {
            if (v.value) {
                const key = itemUniqueKey(v.value);
                if (!resultIndex.has(key)) {
                    resultIndex.set(key, index);
                }
                listedItems.add(sameItemKey(v.value));
            }
        });
        Object.values(keepOptions).forEach((option) => {
            const keepValue = option.value;
            if (keepValue && getSourceType(keepValue) === currentSource.value) {
                // check if the same option is already listed, if yes replace it with keepOption
                const key = itemUniqueKey(keepValue);
                const prependedAt = prependedIndex.get(key);
                const target = prependedAt !== undefined ? prepended : result;
                const existingOptionIndex = prependedAt ?? resultIndex.get(key);
                if (existingOptionIndex !== undefined) {
                    const existingOption = target[existingOptionIndex];
                    if (existingOption?.value && shouldPreferCanonicalOption(existingOption.value, keepValue)) {
                        return;
                    }
                    target[existingOptionIndex] = option;
                } else if (!listedItems.has(sameItemKey(keepValue))) {
                    // the server's entry for the same item knows how it maps over, so it stands in for this one
                    prependedIndex.set(key, prepended.length);
                    prepended.push(option);
                    listedItems.add(sameItemKey(keepValue));
                }
            }
        });
        const merged = prepended.reverse().concat(result);
        // Add optional entry
        if (!currentVariant.value?.multiple && acceptsEmpty.value) {
            merged.unshift({
                label: props.defaultLocation ? "Use default file" : "Nothing selected",
                value: null,
            });
        }
        return merged;
    } else {
        return [];
    }
});

/**
 * Provides placeholder label for select field
 */
const placeholder = computed(() => getSourceLabel(currentSource.value));

/**
 * Visible-source ``has_more`` flag — drives the "Load more" sentinel rendered
 * inside the dropdown when the server reports the page is incomplete.
 */
const hasMoreInCurrentSource = computed(() => {
    if (!currentSource.value || !props.optionsMeta) {
        return false;
    }
    const meta = props.optionsMeta[currentSource.value];
    return Boolean(meta && meta.has_more);
});

/**
 * Count of options loaded for the current source — used to label the sentinel.
 */
const currentSourceLoadedCount = computed(() => {
    if (!currentSource.value) {
        return 0;
    }
    return (props.options[currentSource.value] || []).length;
});

const currentSourceTotalEstimate = computed(() => {
    if (!currentSource.value || !props.optionsMeta) {
        return null;
    }
    return props.optionsMeta[currentSource.value]?.total_estimate ?? null;
});

function onLoadMore() {
    if (!props.name || !currentSource.value) {
        return;
    }
    const src = currentSource.value;
    const meta = props.optionsMeta?.[src];
    const limit = meta?.limit ?? DEFAULT_OPTIONS_PAGE_SIZE;
    // Advance the server's cursor rather than measuring ``options`` — the
    // loaded list is a union of every page fetched so far (including pages
    // fetched under a different search), so its length is not an offset into
    // the currently filtered result set.
    $emit("load-more", {
        name: props.name,
        src,
        offset: (meta?.offset ?? 0) + limit,
        limit,
        search: searchQuery.value || undefined,
    });
}

/** Forward the dropdown's typed search to the parent so it can refetch the
 * options list against the backend (filtered by name/hid). Always emits — the
 * parent treats an empty query as "reset to default page 0". */
function onSearchChange(query: string) {
    if (!props.name || !currentSource.value) {
        return;
    }
    searchQuery.value = query;
    const src = currentSource.value;
    const limit = props.optionsMeta?.[src]?.limit ?? DEFAULT_OPTIONS_PAGE_SIZE;
    $emit("search-change", {
        name: props.name,
        src,
        query,
        limit,
    });
}

/** Sentinel rendered inside the multiselect's ``after-list`` slot — when it
 * scrolls into view and ``has_more`` is still true, fetch the next page.
 * The observer only fires on intersection-state changes, so each scroll-into-
 * view triggers at most one load-more for the current offset.
 */
const loadMoreSentinel = ref<HTMLElement | null>(null);
useIntersectionObserver(loadMoreSentinel, ([entry]) => {
    if (entry?.isIntersecting && hasMoreInCurrentSource.value && !props.loading) {
        onLoadMore();
    }
});

/**
 * Provides the array of available variants associated with a specific form data type
 */
const variant = computed(() => {
    const flavorKey = props.flavor ? `${props.flavor}_` : "";
    const multipleKey = props.multiple ? `_multiple` : "";
    const variantKey = `${flavorKey}${props.type}${multipleKey}`;
    return VARIANTS[variantKey];
});

const formSelectionRef = ref<InstanceType<typeof FormSelection> | null>(null);
/**
 * Determines if the `FormSelection` field is a simple select or a column select field
 */
const usingSimpleSelect = computed(
    () =>
        !formSelectionRef.value ||
        ("displayMany" in formSelectionRef.value && formSelectionRef.value.displayMany === false),
);

/** The view and create buttons of a column select sit in a row above it, not in a column beside it */
const toolbarAbove = computed(() => props.workflowRun && !usingSimpleSelect.value);

/**
 * Mirrors `FormSelection`'s simple/column select preference so the control can be
 * rendered below the "accepted formats" row instead of inside the select field.
 */
const formSelectionPreference = ref({ showManyButton: false, showMultiButton: false });

function onPreferenceChange(state: { showManyButton: boolean; showMultiButton: boolean }) {
    formSelectionPreference.value = state;
}

function setFormSelectionUseMany(value: boolean) {
    formSelectionRef.value?.setUseMany(value);
}

const showSelectionPreference = computed(
    () =>
        Boolean(currentVariant.value?.multiple) &&
        (formSelectionPreference.value.showManyButton || formSelectionPreference.value.showMultiButton),
);

/**
 * Clears highlighting with delay
 */
function clearHighlighting(timeout = 1000) {
    setTimeout(() => {
        $emit("alert", undefined);
        currentHighlighting.value = null;
    }, timeout);
}

/**
 * Create final input element value
 */
function createValue(val?: Array<DataOption> | DataOption | null) {
    if (val) {
        let values = Array.isArray(val) ? val : [val];

        // Remove duplicates
        values = values.filter(
            (value, index, self) => index === self.findIndex((v) => itemUniqueKey(v) === itemUniqueKey(value)),
        );

        if (variant.value && values.length > 0 && values[0]) {
            const isMultiple = values.length > 1;

            // Determine source representation (uses only the initial value)
            const sourceType = getSourceType(values[0]);

            // Identify matching variant
            const variantIndex = variant.value.findIndex(
                (v) => (!isMultiple || v.multiple === isMultiple) && v.src === sourceType,
            );

            // Determine batch mode
            let batch: string = BATCH.DISABLED;
            if (variantIndex >= 0) {
                const variantDetails = variant.value[variantIndex];
                if (variantDetails) {
                    // Switch to another field type if source differs from current field
                    if (isMultiple || (currentVariant.value && currentVariant.value.src !== sourceType)) {
                        currentField.value = variantIndex;
                        batch = variantDetails.batch;
                    } else {
                        batch = (currentVariant.value && currentVariant.value.batch) || BATCH.DISABLED;
                    }
                }
            }
            // Emit new value
            return {
                batch: isBatchSelection(batch, values),
                product: batch === BATCH.ENABLED && !currentLinked.value,
                values: values.map((entry) => ({
                    id: entry.id,
                    src: entry.src,
                    map_over_type: entry.map_over_type || null,
                })),
            };
        }
    } else {
        return null;
    }
}

type MapOverUnit = { code?: string; text: string };

/**
 * What each mapped over job receives for a map-over type, e.g. a "dataset pair", a
 * `paired_or_unpaired` (`code`) collection or a dataset
 */
function mapOverUnitFor(mapOverType?: string | null): MapOverUnit {
    // ``single_datasets`` is also the server's map-over type for a plain list fed to a ``paired_or_unpaired`` input
    if (!mapOverType || mapOverType === "single_datasets") {
        return { text: localize("dataset") };
    }
    const label = COLLECTION_TYPE_SHORT_LABELS[mapOverType];
    return label ? { text: localize(label) } : { code: mapOverType, text: localize("collection") };
}

/**
 * Tells a collection input's map-over option apart from its direct option. Collections on a
 * dataset input all map over, so they carry no suffix.
 */
function mapOverSuffix(option: DataOption): string {
    if (props.type !== "data_collection" || !option.map_over_type) {
        return "";
    }
    const { code, text } = mapOverUnitFor(option.map_over_type);
    return ` (${localize("one job per")} ${code ? `${code} ` : ""}${text})`;
}

/**
 * Return user-friendly data source label
 */
function getSourceLabel(src: string | null) {
    return src === SOURCE.DATASET ? "dataset" : "dataset collection";
}

/**
 * Determine source type of a given value
 */
function getSourceType(val: DataOption) {
    if (val.src === SOURCE.COLLECTION_ELEMENT) {
        return val.is_dataset ? SOURCE.DATASET : SOURCE.COLLECTION;
    } else if (val.src === SOURCE.LIBRARY_DATASET) {
        return SOURCE.DATASET;
    } else {
        return val.src;
    }
}

/**
 * Handle incoming data from sources that require validation and transformation.
 * This includes drag-drop operations and data dialog selections.
 * Validates datatype compatibility, source type compatibility, and converts to DataOption format.
 *
 * @param incoming - The incoming data objects to process
 * @param partial - If true, merge with existing selection; if false, replace selection
 * @returns true if processing succeeded, false otherwise
 */
function handleIncoming(incoming: SingleOrMultipleHistoryItems, partial = true) {
    if (incoming) {
        const values = Array.isArray(incoming) ? incoming : [incoming];

        // ensure all incoming values are isHistoryOrCollectionItem
        if (!values.every(isHistoryOrCollectionItem)) {
            return false;
        }

        const extensions = Array.from(
            new Set(
                values
                    .map(getExtensionsForItem)
                    .flat()
                    .filter((v) => v !== null && v !== undefined),
            ),
        ) as string[];

        if (!canAcceptDatatype(extensions)) {
            return false;
        }
        if (
            values.some((v) => {
                const { historyContentType, collectionType, columnDefinitions } = getElementAttributes(v);
                return !canAcceptSrc(historyContentType, collectionType, columnDefinitions);
            })
        ) {
            return false;
        }
        if (values.length > 0) {
            const incomingValues: Array<DataOption> = [];
            values.forEach((currVal) => {
                // Map incoming objects to data option values
                const newValue = toDataOption(currVal);
                if (!newValue) {
                    return false;
                }
                // Add the server-listed option (which knows how it maps over), keeping unlisted ones
                incomingValues.push(normalizeOption(newValue));
            });
            let hasDuplicates = false;
            if (incomingValues.length > 0 && incomingValues[0]) {
                // Set new value
                const config = currentVariant.value;
                const firstValue = incomingValues[0];
                if (config && config.src == firstValue.src && partial) {
                    if (config.multiple) {
                        const newValues = currentValue.value ? currentValue.value.slice() : [];
                        incomingValues.forEach((v) => {
                            if (containsDataOption(newValues, v)) {
                                hasDuplicates = true;
                            } else {
                                newValues.push(v);
                            }
                        });
                        currentValue.value = newValues;
                    } else {
                        if (containsDataOption(currentValue.value ?? [], firstValue)) {
                            hasDuplicates = true;
                        }
                        currentValue.value = [firstValue];
                    }
                } else {
                    currentValue.value = incomingValues;
                }
            }
            if (hasDuplicates) {
                return false;
            }
        }
    }
    return true;
}

function toDataOption(item: HistoryOrCollectionItem): DataOption | null {
    const { newSrc, datasetCollectionDataset, collectionType } = getElementAttributes(item);

    // for name, somehow even though schema says otherwise, DCESummary can return a name
    const newName = "name" in item && typeof item.name === "string" ? item.name : null;

    let v: HistoryOrCollectionItem | HDAObject;
    if (datasetCollectionDataset) {
        v = datasetCollectionDataset;
    } else {
        v = item;
    }
    const newHid = isHistoryItem(v) ? v.hid : undefined;
    const newId = v.id;
    const newValue: DataOption = {
        id: newId,
        src: newSrc,
        batch: false,
        map_over_type: undefined,
        hid: newHid,
        name: newName || newId,
        keep: true,
        tags: [],
    };
    if (collectionType && restrictedCollectionTypes.value) {
        const match = matchCollectionType(collectionType, restrictedCollectionTypes.value);
        if (!match) {
            return null;
        }
        if (match.mapOverType) {
            newValue["batch"] = true;
            newValue["map_over_type"] = match.mapOverType;
        }
    }
    return newValue;
}

/** Server-listed option for a value built on the client, preferring one mapped over the same way */
function findExistingOption(value: DataOption): DataOption | undefined {
    return findDataOption(props.options?.[value.src] ?? [], value, (option) => option);
}

/**
 * Normalize an uploaded option by finding matching options in existing props.
 * Returns the canonical option if found, otherwise returns the uploaded option.
 */
function normalizeOption(option: DataOption): DataOption {
    const foundOption = findExistingOption(option);

    if (foundOption) {
        return foundOption;
    }

    // Cache new option in keepOptions if not already present
    const keepKey = itemUniqueKey(option);
    if (!isInKeepOptions(keepKey, option)) {
        keepOptions[keepKey] = {
            label: `${option.hid || "Selected"}: ${option.name}${mapOverSuffix(option)}`,
            value: option,
        };
        keepOptionsUpdate.value++;
    }

    return option;
}

/**
 * Normalize an array of uploaded options, preferring existing matches.
 */
function normalizeUploadedOptions(options: DataOption[]): DataOption[] {
    return options.map(normalizeOption);
}

/**
 * Update currentValue based on the current variant configuration.
 * For multiple dataset fields, merges new options. Otherwise, selects the first option.
 */
function updateCurrentValue(options: DataOption[]): void {
    const config = currentVariant.value;

    if (config?.src === SOURCE.DATASET && config.multiple) {
        // Merge new options into existing selection, avoiding duplicates
        const merged = currentValue.value ? [...currentValue.value] : [];
        for (const option of options) {
            if (!containsDataOption(merged, option)) {
                merged.push(option);
            }
        }
        currentValue.value = merged;
    } else {
        // Single selection: use first option
        currentValue.value = [options[0]!];
    }
}

/**
 * Handle data options freshly uploaded through the upload dialog.
 * Normalizes options against existing props and updates the current selection.
 */
function handleUploadedDataOptions(uploadedOptions: DataOption[]): void {
    if (!uploadedOptions?.length) {
        return;
    }

    const normalized = normalizeUploadedOptions(uploadedOptions);
    updateCurrentValue(normalized);
}

/**
 * Forget a history item that can no longer become a valid input, such as a collection
 * whose data import failed after it was selected.
 */
function handleFailedData(failed: Pick<DataOption, "id" | "src">): void {
    if (currentValue.value?.some((value) => isSameItem(value, failed))) {
        const remaining = currentValue.value.filter((value) => !isSameItem(value, failed));
        currentValue.value = remaining.length > 0 ? remaining : undefined;
    }
    let changed = false;
    for (const [key, option] of Object.entries(keepOptions)) {
        if (option.value && isSameItem(option.value, failed)) {
            delete keepOptions[key];
            changed = true;
        }
    }
    if (changed) {
        keepOptionsUpdate.value++;
    }
}

function isUnavailableName(name: string | undefined): boolean {
    return Boolean(name && name.toLowerCase().startsWith("(unavailable)"));
}

function shouldPreferCanonicalOption(canonical: DataOption, keep: DataOption): boolean {
    return (isUnavailableName(keep.name) && !isUnavailableName(canonical.name)) || (!keep.hid && !!canonical.hid);
}

/**
 * Check if the new value is already in the keepOptions.
 * This doesn't only check if the value is already stored by the `keepKey`, but also if the new value
 * has a `hid` and the existing value doesn't. This is to ensure that values with `hid` are preferred.
 */
function isInKeepOptions(keepKey: string, newValue: DataOption): boolean {
    if (keepKey in keepOptions) {
        const existingOption = keepOptions[keepKey];
        if (!existingOption?.value || (!!newValue.hid && !existingOption.value.hid)) {
            return false;
        }
        return true;
    }
    return false;
}

/**
 * Callback handler for the data dialog.
 * Routes responses to appropriate handlers based on their type.
 *
 * @param response - The response from the data dialog
 */
function onDataDialogResponse(response: DialogResponse): void {
    // The data dialog's upload modal path returns DataOption[] directly
    if (isDataOptionArray(response)) {
        handleUploadedDataOptions(response);
        return;
    }
    // Handle responses that require validation and transformation
    handleIncoming(response, false);
}

/**
 * Open file dialog for data selection or upload.
 */
function onBrowse() {
    if (currentVariant.value) {
        const library = !!currentVariant.value.library;
        const multiple = !!currentVariant.value.multiple;
        const options = {
            allowUpload: true,
            format: null,
            library,
            multiple,
        };
        getGalaxyInstance().data.dialog(onDataDialogResponse, options);
    }
}

function canAcceptDatatype(itemDatatypes: string | Array<string>) {
    // TODO: Shouldn't we enforce a datatype (at least "data") because of the case:
    // What if the drop item is a `DCESummary`, then it has no extension (?) and we
    // pass it as a valid item regardless of its elements' datatypes.
    if (!(props.extensions?.length > 0) || props.extensions.includes("data")) {
        return true;
    }
    let datatypes: Array<string>;
    if (!Array.isArray(itemDatatypes)) {
        datatypes = [itemDatatypes];
    } else {
        datatypes = itemDatatypes;
    }
    const incompatibleItem = datatypes.find(
        (extension) => !datatypesMapper.value?.isSubTypeOfAny(extension, props.extensions),
    );
    if (incompatibleItem) {
        return false;
    }
    return true;
}

/**
 * Given an element, determine the source and content type.
 * Also returns the collection element dataset object if it exists.
 */
function getElementAttributes(element: HistoryOrCollectionItem): {
    historyContentType: HistoryContentType;
    newSrc: string;
    datasetCollectionDataset: HDAObject | undefined;
    collectionType?: string;
    columnDefinitions?: SampleSheetColumnDefinition[] | null;
} {
    let historyContentType: HistoryContentType;
    let newSrc: string;
    let datasetCollectionDataset: HDAObject | undefined;
    let collectionType: string | undefined;
    let columnDefinitions: SampleSheetColumnDefinition[] | null | undefined;
    if (isDCE(element)) {
        if (isDatasetElement(element)) {
            historyContentType = "dataset";
            newSrc = SOURCE.DATASET;
            datasetCollectionDataset = element.object;
        } else {
            historyContentType = "dataset_collection";
            newSrc = SOURCE.COLLECTION_ELEMENT;
            // we already know it is a collection element by this point
            if (isCollectionElement(element)) {
                collectionType = element.object.collection_type;
                // Cast needed: schema has two structurally identical SampleSheetColumnDefinition types
                columnDefinitions = element.object.column_definitions as
                    | SampleSheetColumnDefinition[]
                    | null
                    | undefined;
            }
        }
    } else {
        historyContentType = element.history_content_type;
        collectionType = "collection_type" in element && element.collection_type ? element.collection_type : undefined;
        columnDefinitions =
            "column_definitions" in element ? (element.column_definitions as SampleSheetColumnDefinition[]) : undefined;
        newSrc =
            "src" in element && typeof element.src === "string"
                ? element.src
                : historyContentType === "dataset_collection"
                  ? SOURCE.COLLECTION
                  : SOURCE.DATASET;
    }
    return { historyContentType, newSrc, datasetCollectionDataset, collectionType, columnDefinitions };
}

/**
 * Check if collection's column definitions exactly match required column definitions.
 * Requires same number of columns, same names in same order, and matching types.
 */
function columnDefinitionsCompatible(
    collectionColumns: SampleSheetColumnDefinition[] | null | undefined,
    requiredColumns: SampleSheetColumnDefinition[] | undefined,
): boolean {
    if (!requiredColumns || requiredColumns.length === 0) {
        return true;
    }
    if (!collectionColumns) {
        return false;
    }
    // Must have same number of columns
    if (collectionColumns.length !== requiredColumns.length) {
        return false;
    }
    // Check each column matches in order
    for (let i = 0; i < requiredColumns.length; i++) {
        if (collectionColumns[i]!.name !== requiredColumns[i]!.name) {
            return false;
        }
        if (collectionColumns[i]!.type !== requiredColumns[i]!.type) {
            return false;
        }
    }
    return true;
}

function canAcceptSrc(
    historyContentType: "dataset" | "dataset_collection",
    collectionType?: string,
    columnDefinitions?: SampleSheetColumnDefinition[] | null,
) {
    if (historyContentType === "dataset") {
        // HDA can only be fed into data parameters, not collection parameters
        if (props.type === "data") {
            return true;
        } else {
            $emit("alert", "dataset is not a valid input for dataset collection parameter.");
            return false;
        }
    } else if (historyContentType === "dataset_collection") {
        if (props.type === "data") {
            // if this input doesn't accept collections at all, return false
            if (!validSrcs.value.includes(SOURCE.COLLECTION)) {
                $emit("alert", "dataset collection is not a valid input for this dataset parameter.");
                return false;
            }
            // otherwise, collection can always be mapped over a data input ... in theory.
            // One day we should also validate the map over model
            return true;
        }
        if (!collectionType) {
            // Should always be set if item is dataset collection
            throw Error("Item is a dataset collection of unknown type.");
        }
        const inputTypes = restrictedCollectionTypes.value;
        if (!inputTypes) {
            // if no collection_type is set all collections are valid
            return true;
        }
        const match = matchCollectionType(collectionType, inputTypes);
        if (!match) {
            $emit(
                "alert",
                `${collectionTypeToText(collectionType)} dataset collection is not a valid input for ${orList(
                    inputTypes,
                )} type dataset collection parameter.`,
            );
            return false;
        }
        // like the server, only directly used sample sheets must have compatible column_definitions
        if (
            match.mapOverType === null &&
            props.extendedCollectionType?.columnDefinitions &&
            !columnDefinitionsCompatible(columnDefinitions, props.extendedCollectionType.columnDefinitions)
        ) {
            $emit("alert", "dataset collection has incompatible column definitions for this parameter.");
            return false;
        }
        return true;
    } else {
        throw Error("Unknown history content type.");
    }
}

/** The selected collection, when this input takes a sample sheet and one is used directly */
const selectedSampleSheetId = computed(() => {
    if (props.type !== "data_collection" || !props.collectionTypes?.some((t) => t.startsWith("sample_sheet"))) {
        return null;
    }
    const values = currentValue.value ?? [];
    const [single] = values;
    if (values.length !== 1 || !single || single.src !== SOURCE.COLLECTION || single.map_over_type) {
        return null;
    }
    return single.id;
});

const collectionTypesWithBuilders: CollectionBuilderType[] = [
    "list",
    "list:paired",
    "paired",
    "list:list",
    "list:list:paired",
    "list:paired_or_unpaired",
    "sample_sheet",
    "sample_sheet:paired",
    "sample_sheet:paired_or_unpaired",
    "sample_sheet:record",
];

/** Allowed collection types for collection creation */
const effectiveCollectionTypes = props.collectionTypes?.filter((collectionType: string) =>
    (collectionTypesWithBuilders as string[]).includes(collectionType),
);

const currentCollectionTypeTab = ref<CollectionBuilderType | undefined>(
    effectiveCollectionTypes?.[0] as CollectionBuilderType | undefined,
);

/**
 * Get the extension(s) for a given item
 */
function getExtensionsForItem(item: HistoryOrCollectionItem): string | string[] | null {
    return "extension" in item ? item.extension : "elements_datatypes" in item ? item.elements_datatypes : null;
}

function isHistoryOrCollectionItem(item: EventData): item is HistoryOrCollectionItem {
    return isHistoryItem(item) || isDCE(item);
}

function isDataOptionArray(value: unknown): value is DataOption[] {
    return Array.isArray(value) && value.every((item) => isDataOption(item as object));
}

/**
 * Helper function to handle collection type changes safely
 */
function handleCollectionTypeChange(value: string): void {
    // The API returns strings but we need to convert them to the correct type
    currentCollectionTypeTab.value = value as CollectionBuilderType;
}

function getNameForItem(item: HistoryOrCollectionItem): string {
    if (isHistoryItem(item)) {
        return item.name ?? `Item ${item.hid}`;
    } else if (isDCE(item)) {
        return item.element_identifier;
    } else {
        throw new Error("Unknown item type");
    }
}

// Drag/Drop event handlers
function onDragEnter(evt: DragEvent) {
    const eventData = eventStore.getDragItems();

    if (eventData?.length) {
        let highlightingState = "success";
        for (const item of eventData) {
            if (isHistoryOrCollectionItem(item)) {
                const extensions = getExtensionsForItem(item);
                const { historyContentType, collectionType, columnDefinitions } = getElementAttributes(item);

                if (extensions && !canAcceptDatatype(extensions)) {
                    highlightingState = "warning";
                    $emit("alert", `${extensions} is not an acceptable format for this parameter.`);
                } else if (!canAcceptSrc(historyContentType, collectionType, columnDefinitions)) {
                    highlightingState = "warning";
                    // `canAcceptSrc` already alerts if false so no need to alert again
                }
                // Check if the item is already in the current value
                const option = toDataOption(item);
                const listedOption = option && (findExistingOption(option) ?? option);
                const isAlreadyInValue = containsDataOption(currentValue.value ?? [], listedOption);
                if (isAlreadyInValue) {
                    highlightingState = "warning";
                    $emit("alert", `${getNameForItem(item)} is already selected.`);
                }
            }
        }
        currentHighlighting.value = highlightingState;
        dragTarget.value = evt.target;
        dragData.value = eventData;
    } else if (props.workflowRun && evt.dataTransfer?.items && workflowTab.value !== "upload") {
        // if any item in DataTransfer is a file
        const hasFiles = Array.from(evt.dataTransfer.items).some((item) => item.kind === "file");
        if (hasFiles) {
            currentHighlighting.value = "success";
            $emit("alert", "Drop files in the upload area below to create datasets.");
            workflowTab.value = "upload";
            dragTarget.value = evt.target;
        }
    }
}

function onDragLeave(evt: DragEvent) {
    if (dragTarget.value === evt.target) {
        if (props.workflowRun && evt.dataTransfer?.items) {
            setTimeout(() => {
                currentHighlighting.value = null;
                $emit("alert", undefined);
            }, 3000);
        } else {
            currentHighlighting.value = null;
            $emit("alert", undefined);
        }
    }
}

function onDrop(e: DragEvent) {
    if (dragData.value.length) {
        // Filter to only valid history/collection items
        const filteredItems = dragData.value.filter(isHistoryOrCollectionItem) as HistoryOrCollectionItem[];
        const partial = filteredItems.length === 1;
        if (handleIncoming(filteredItems, partial)) {
            currentHighlighting.value = "success";
            if (props.workflowRun) {
                workflowTab.value = "view";
            }
        } else {
            currentHighlighting.value = "warning";
        }
        dragData.value = [];
        clearHighlighting();
    } else if (props.workflowRun && e.dataTransfer?.files?.length) {
        $emit("alert", undefined);
        dragData.value = [];
        clearHighlighting();
    }
}

/**
 * Matches an array of values to available options
 */
const matchedValues = computed(() => {
    const values: Array<DataOption> = [];
    if (props.modelValue && props.modelValue.values.length > 0) {
        // Index options per source once; a batch selection can hold many
        // values. Page options win over pinned ones.
        const findersBySrc = new Map<string, ReturnType<typeof dataOptionFinder>>();
        const optionsFor = (src: string) => {
            let finder = findersBySrc.get(src);
            if (!finder) {
                const pinnedOptions = (props.pinned && props.pinned[src]) || [];
                finder = dataOptionFinder([...(props.options[src] || []), ...pinnedOptions]);
                findersBySrc.set(src, finder);
            }
            return finder;
        };
        props.modelValue.values.forEach((entry) => {
            if ("src" in entry && entry.src) {
                const option = optionsFor(entry.src)(entry);
                if (option) {
                    const accepted = !props.tag || option.tags?.includes(props.tag);
                    if (accepted) {
                        values.push({ ...option, name: option.name || entry.id });
                    }
                }
            }
        });
    }
    return values;
});

onMounted(() => {
    if (props.modelValue && matchedValues.value.length > 0) {
        $emit("update:modelValue", createValue(matchedValues.value));
    } else {
        $emit("update:modelValue", createValue(currentValue.value));
    }
});

/**
 * Watch and set current value if user switches to a different select field
 */
watch(
    () => [props.options, currentLinked.value, currentVariant.value],
    () => {
        $emit("update:modelValue", createValue(currentValue.value));
    },
);

const formatsVisible = ref(false);
const formatsButtonId = useUid("form-data-formats-");

function collectionTypeToText(collectionType: string): string {
    return COLLECTION_TYPE_SHORT_LABELS[collectionType] ?? collectionType;
}

const warningListAmount = 4;
const noOptionsWarningMessage = computed(() => {
    const itemType = props.type === "data" ? "datasets" : "dataset collections";
    const collectionTypeLabel = props.collectionTypes?.length
        ? `${orList(props.collectionTypes.map(collectionTypeToText))} `
        : "";
    if (!props.extensions || props.extensions.length === 0 || props.extensions.includes("data")) {
        return `No ${collectionTypeLabel}${itemType} available`;
    } else if (props.extensions.length <= warningListAmount) {
        return `No ${collectionTypeLabel}${itemType} with ${orList(props.extensions)} elements available`;
    } else {
        return `No compatible ${collectionTypeLabel}${itemType} available`;
    }
});
</script>

<template>
    <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -->
    <div
        class="form-data"
        :class="currentHighlighting && `ui-dragover-${currentHighlighting}`"
        @dragenter.prevent="onDragEnter"
        @dragleave.prevent="onDragLeave"
        @dragover.prevent
        @drop.prevent="onDrop">
        <div
            class="d-flex flex-gapx-1"
            :class="{
                'form-data-field-toolbar': toolbarAbove,
                'form-data-field-buttons-beside': props.workflowRun && !toolbarAbove,
            }">
            <FormDataContextButtons
                v-model:workflow-tab="workflowTab"
                :variant="variant"
                :current-field="currentField"
                :can-browse="canBrowse"
                :loading="props.loading"
                :workflow-run="props.workflowRun"
                :collection-types="props.collectionTypes"
                :current-source="currentSource || undefined"
                :is-populated="currentValue && currentValue.length > 0"
                :extensions="props.extensions"
                :multiple="Boolean(currentVariant?.multiple)"
                show-field-options
                :show-view-create-options="toolbarAbove"
                :toolbar="toolbarAbove"
                @create-collection-type="handleCollectionTypeChange"
                @uploaded-data="handleUploadedDataOptions"
                @on-browse="onBrowse"
                @set-current-field="(value: number) => (currentField = value)" />

            <div class="form-data-field-select w-100 d-flex flex-gapx-1">
                <FormSelect
                    v-if="currentVariant && !currentVariant.multiple"
                    v-model="currentValue"
                    class="w-100"
                    :class="{
                        'form-select': props.workflowRun,
                        'align-self-start': !props.workflowRun,
                    }"
                    :multiple="currentVariant.multiple"
                    :optional="currentVariant.multiple || acceptsEmpty"
                    :options="formattedOptions"
                    :placeholder="`Select a ${placeholder}`"
                    @search-change="onSearchChange">
                    <template v-slot:no-options>
                        <GAlert class="form-data-no-options-alert" variant="warning" show>
                            {{ noOptionsWarningMessage }}
                        </GAlert>
                    </template>
                    <template v-if="hasMoreInCurrentSource" v-slot:after-list>
                        <div ref="loadMoreSentinel" class="form-data-load-more-sentinel text-muted text-center py-2">
                            <small v-if="currentSourceTotalEstimate">
                                Loading more… ({{ currentSourceLoadedCount }} of {{ currentSourceTotalEstimate }})
                            </small>
                            <small v-else>Loading more…</small>
                        </div>
                    </template>
                </FormSelect>
                <FormSelection
                    v-else-if="currentVariant?.multiple"
                    ref="formSelectionRef"
                    v-model="currentValue"
                    class="w-100"
                    :data="formattedOptions"
                    :total-estimate="currentSourceTotalEstimate"
                    defer-preference
                    optional
                    multiple
                    @preference-change="onPreferenceChange"
                    @search-change="onSearchChange">
                    <template v-slot:no-options>
                        <GAlert class="form-data-no-options-alert" variant="warning" show>
                            {{ noOptionsWarningMessage }}
                        </GAlert>
                    </template>
                    <template v-if="hasMoreInCurrentSource" v-slot:after-list>
                        <div ref="loadMoreSentinel" class="form-data-load-more-sentinel text-muted text-center py-2">
                            <small v-if="currentSourceTotalEstimate">
                                Loading more… ({{ currentSourceLoadedCount }} of {{ currentSourceTotalEstimate }})
                            </small>
                            <small v-else>Loading more…</small>
                        </div>
                    </template>
                </FormSelection>
            </div>

            <FormDataContextButtons
                v-if="props.workflowRun && usingSimpleSelect"
                v-model:workflow-tab="workflowTab"
                compact
                :collection-types="props.collectionTypes"
                :current-source="currentSource || undefined"
                :is-populated="currentValue && currentValue.length > 0"
                :extensions="props.extensions"
                :multiple="Boolean(currentVariant?.multiple)"
                show-view-create-options
                @create-collection-type="handleCollectionTypeChange"
                @uploaded-data="handleUploadedDataOptions" />
        </div>

        <div v-if="defaultLocation" class="default-file-location mt-2" role="status" aria-live="polite">
            <strong>{{ currentValue?.length ? "Using selected dataset" : "Using default file" }}</strong>
            <div class="text-muted"><span v-if="currentValue?.length">Default file: </span>{{ defaultLocation }}</div>
        </div>

        <div v-if="restrictsExtensions || showSelectionPreference" class="d-flex align-items-center flex-gapx-1 mt-1">
            <FormDataExtensions
                v-if="restrictsExtensions"
                v-model:formats-visible="formatsVisible"
                :extensions="props.extensions"
                :formats-button-id="formatsButtonId" />

            <FormSelectionPreference
                v-if="showSelectionPreference"
                :show-many-button="formSelectionPreference.showManyButton"
                :show-multi-button="formSelectionPreference.showMultiButton"
                @use-many="setFormSelectionUseMany" />
        </div>

        <FormDataSampleSheetSummary v-if="selectedSampleSheetId" :collection-id="selectedSampleSheetId" />

        <div :class="{ 'd-flex justify-content-between': props.workflowRun }">
            <div v-if="showBatchInfo">
                <GCheckbox
                    v-if="currentVariant?.batch === BATCH.ENABLED"
                    v-model="currentLinked"
                    class="checkbox no-highlight"
                    switch>
                    <span v-if="currentLinked">
                        <FontAwesomeIcon :icon="faLink" />
                        <b v-localize class="mr-1">Linked:</b>
                        <span v-localize>Datasets will be run in matched order with other datasets.</span>
                    </span>
                    <span v-else>
                        <FontAwesomeIcon :icon="faUnlink" />
                        <b v-localize class="mr-1">Unlinked:</b>
                        <span v-localize>Dataset will be run against *all* other datasets.</span>
                    </span>
                </GCheckbox>
                <div class="info text-info">
                    <FontAwesomeIcon :icon="faExclamation" />
                    <span v-if="mapsOver" class="ml-1">
                        The supplied input will be <HelpText text="mapped over" uri="galaxy.collections.mapOver" /> this
                        tool<template v-if="mapOverUnit"
                            >: {{ localize("one job per") }}
                            <code v-if="mapOverUnit.code">{{ mapOverUnit.code }}</code>
                            {{ mapOverUnit.text }}</template
                        >.
                    </span>
                    <span v-else v-localize class="ml-1">
                        This is a batch mode input field. Individual jobs will be triggered for each dataset.
                    </span>
                </div>
            </div>
        </div>

        <FormDataWorkflowRunTabs
            v-if="props.workflowRun"
            v-model:workflow-tab="workflowTab"
            class="mt-3"
            :current-value="currentValue"
            :current-variant="currentVariant"
            :can-browse="canBrowse"
            :extensions="props.extensions"
            :collection-type="currentCollectionTypeTab"
            :extended-collection-type="extendedCollectionType"
            :step-title="props.userDefinedTitle"
            @focus="$emit('focus')"
            @uploaded-data="handleUploadedDataOptions"
            @failed-data="handleFailedData" />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

.form-data {
    .form-data-field-toolbar {
        flex-direction: column;
        gap: var(--spacing-2);
    }

    // Between two groups of buttons the select is too narrow on a phone to read a dataset name.
    @include compact-viewport {
        .form-data-field-buttons-beside {
            flex-wrap: wrap;
            align-items: center;
            row-gap: var(--spacing-1);

            .form-data-field-select {
                order: 1;
            }

            .form-data-context:last-child {
                margin-left: auto;
            }
        }
    }

    .default-file-location {
        border-left: 3px solid var(--brand-primary, #2c6087);
        padding-left: 0.75rem;
        overflow-wrap: anywhere;
    }

    .checkbox {
        grid-column: span 2;
    }

    .info {
        grid-column: span 2;
    }
}
</style>

<style lang="scss">
// To ensure the field options, select field and the workflow run options are all the same height
.form-data {
    .form-select {
        .multiselect,
        .multiselect__tags {
            height: 100%;
            min-height: auto;
            padding-top: 0;
            padding-bottom: 0;
        }
        .multiselect {
            // the caret-down button
            .multiselect__select {
                height: 100%;
                padding: 0;
            }
            // the selector containing the current value
            .multiselect__tags {
                .multiselect__single {
                    margin-top: 5px;
                }
            }
        }
        .multiselect--active {
            // the search input field
            .multiselect__input {
                height: 100%;
                padding-left: 5px;
            }
        }
    }

    .form-data-no-options-alert {
        display: flex;
        align-items: center;
        width: 100%;
        // Match the adjacent context-button / select control height so the warning
        // aligns with the row instead of over-filling it (multiple mode pushes the
        // "switch to column select" control below) or leaving default alert padding.
        min-height: 2.125rem;
        margin: 0;
        padding-top: 0;
        padding-bottom: 0;
    }
}

.form-data-extensions-tooltip {
    display: flex;
    flex-wrap: wrap;
    column-gap: 0.25rem;
    font-size: 0.8rem;

    span::after {
        content: ", ";
    }

    span:last-child::after {
        content: none;
    }
}
</style>
