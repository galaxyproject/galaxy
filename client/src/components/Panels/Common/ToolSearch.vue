<script setup lang="ts">
import { storeToRefs } from "pinia";
import { nextTick } from "vue";
import { onMounted, onUnmounted, type PropType, ref, watch } from "vue";

import { FAVORITES_KEYS, MIN_TOOL_QUERY_LENGTH, searchTools } from "@/components/Panels/utilities";
import { type Tool, type ToolPanelItem, type ToolSection, useToolStore } from "@/stores/toolStore";
import { useUserStore } from "@/stores/userStore";
import _l from "@/utils/localization";
import { toRawDeep } from "@/utils/toRawDeep";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import DelayedInput from "@/components/Common/DelayedInput.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const props = defineProps({
    currentPanelView: {
        type: String,
        required: true,
    },
    placeholder: {
        type: String,
        default: "search tools",
    },
    query: {
        type: String,
        default: null,
    },
    queryPending: {
        type: Boolean,
        default: false,
    },
    toolsList: {
        type: Array as PropType<Tool[]>,
        required: true,
    },
    currentPanel: {
        type: Object as PropType<Record<string, ToolPanelItem>>,
        required: true,
    },
    useWorker: {
        type: Boolean,
        default: false,
    },
});

const emit = defineEmits<{
    (
        e: "onResults",
        filtered: string[] | null,
        sectioned: Record<string, Tool | ToolSection> | null,
        closestValue: string | null,
    ): void;
    (e: "onQuery", query: string): void;
}>();

const delayedInput = ref<InstanceType<typeof DelayedInput> | null>(null);

const { currentFavorites } = storeToRefs(useUserStore());
const toolStore = useToolStore();
const { searchWorker } = storeToRefs(toolStore);

interface RequestPayload {
    tools: Tool[];
    query: string;
    currentPanel: Record<string, ToolPanelItem>;
    favoriteToolIds: string[];
}

interface SearchEventQuery {
    type: "searchTools";
    payload: RequestPayload;
}

interface SearchEventClear {
    type: "clearFilter";
}

interface SearchEventFavorite {
    type: "favoriteTools";
}

type SearchEventData = SearchEventQuery | SearchEventClear | SearchEventFavorite;

interface SearchEvent {
    data: SearchEventData;
}

interface ResponsePayloadResults {
    type: "searchToolsByKeysResult";
    payload: string[];
    query: string;
    closestTerm: string | null;
    sectioned: Record<string, Tool | ToolSection> | null;
}

interface ResponseClearFilter {
    type: "clearFilterResult";
}

interface ResponseFavoriteTools {
    type: "favoriteToolsResult";
}

interface ResponseFavoriteSearchResults {
    type: "favoriteSearchToolsResult";
    payload: string[];
    query: string;
    closestTerm: string | null;
    sectioned: Record<string, Tool | ToolSection> | null;
}

type ResponsePayloadData =
    | ResponsePayloadResults
    | ResponseClearFilter
    | ResponseFavoriteTools
    | ResponseFavoriteSearchResults;

interface ResponsePayload {
    type: "message";
    data: ResponsePayloadData;
}

function parseFavoritesQuery(query: string) {
    const trimmedQuery = query.trim();
    const favoritesToken = FAVORITES_KEYS.find((token) => trimmedQuery.toLowerCase().startsWith(token));
    if (!favoritesToken) {
        return null;
    }

    const remainder = trimmedQuery
        .slice(favoritesToken.length)
        .trim()
        .replace(/^AND\s+/i, "")
        .trim();
    return {
        isFavoritesOnly: remainder.length === 0,
        remainder,
    };
}

function handlePost(event: SearchEvent) {
    const { type } = event.data;
    if (type === "searchTools") {
        const { tools, query, currentPanel, favoriteToolIds } = event.data.payload;
        const favoritesQuery = parseFavoritesQuery(query);
        if (favoritesQuery && !favoritesQuery.isFavoritesOnly) {
            const favoriteToolIdSet = new Set(currentFavorites.value.tools);
            // Narrow to favorites before searching, so lineage de-duplication cannot drop a favorited version.
            const favoriteTools = tools.filter((tool) => favoriteToolIdSet.has(tool.id));
            const { results, resultPanel, closestTerm } = searchTools(
                favoriteTools,
                favoritesQuery.remainder,
                currentPanel,
            );
            onMessage({
                data: {
                    type: "favoriteSearchToolsResult",
                    payload: results,
                    sectioned: resultPanel,
                    query,
                    closestTerm,
                },
            } as unknown as MessageEvent);
            return;
        }
        const { results, resultPanel, closestTerm } = searchTools(tools, query, currentPanel, favoriteToolIds);
        // send the result back to the main thread
        onMessage({
            data: {
                type: "searchToolsByKeysResult",
                payload: results.slice(),
                sectioned: resultPanel,
                query: query,
                closestTerm: closestTerm,
            },
        } as unknown as MessageEvent);
    } else if (type === "clearFilter") {
        onMessage({ data: { type: "clearFilterResult" } } as unknown as MessageEvent);
    } else if (type === "favoriteTools") {
        onMessage({ data: { type: "favoriteToolsResult" } } as unknown as MessageEvent);
    }
}

function onMessage(event: MessageEvent) {
    const type = (event as unknown as ResponsePayload).data.type;
    if (type === "searchToolsByKeysResult") {
        const data = event.data as ResponsePayloadResults;
        const { payload, sectioned, query, closestTerm } = data;
        if (query === props.query) {
            emit("onResults", payload, sectioned, closestTerm);
        }
    } else if (type === "favoriteSearchToolsResult") {
        const data = event.data as ResponseFavoriteSearchResults;
        const { payload, sectioned, query, closestTerm } = data;
        if (query === props.query) {
            emit("onResults", payload, sectioned, closestTerm);
        }
    } else if (type === "clearFilterResult") {
        emit("onResults", null, null, null);
    } else if (type === "favoriteToolsResult") {
        emit("onResults", currentFavorites.value.tools, null, null);
    }
}

onMounted(() => {
    if (props.useWorker) {
        // initialize worker
        if (!searchWorker.value) {
            searchWorker.value = new Worker(new URL("../toolSearch.worker.js", import.meta.url), { type: "module" });
        }
        searchWorker.value.onmessage = onMessage;
    }
});

onUnmounted(() => {
    // The worker is not terminated but it will not be listening to messages
    if (searchWorker.value?.onmessage) {
        searchWorker.value.onmessage = null;
    }
});

watch(
    () => currentFavorites.value.tools,
    () => {
        // Plain searches re-run too, since favorites decide which tool version is shown.
        if (!props.query || props.query.trim().length < MIN_TOOL_QUERY_LENGTH) {
            return;
        }
        const favoritesQuery = parseFavoritesQuery(props.query);
        if (favoritesQuery?.isFavoritesOnly) {
            post({ type: "favoriteTools" });
        } else {
            post({
                type: "searchTools",
                payload: {
                    tools: props.toolsList,
                    query: props.query,
                    currentPanel: props.currentPanel,
                    favoriteToolIds: [...currentFavorites.value.tools],
                },
            });
        }
    },
);

function checkQuery(q: string) {
    emit("onQuery", q);
    if (q.trim() && q.trim().length >= MIN_TOOL_QUERY_LENGTH) {
        const favoritesQuery = parseFavoritesQuery(q);
        if (favoritesQuery?.isFavoritesOnly) {
            post({ type: "favoriteTools" });
        } else {
            post({
                type: "searchTools",
                payload: {
                    tools: props.toolsList,
                    query: q,
                    currentPanel: props.currentPanel,
                    favoriteToolIds: [...currentFavorites.value.tools],
                },
            });
        }
    } else {
        post({ type: "clearFilter" });
    }
}

function post(message: object) {
    if (props.useWorker) {
        searchWorker.value?.postMessage(toRawDeep(message));
    } else {
        nextTick(() => {
            handlePost({ data: message as SearchEventData });
        });
    }
}

defineExpose({
    focusInput: () => delayedInput.value?.focusInput(),
});
</script>

<template>
    <div v-if="searchWorker || !props.useWorker">
        <DelayedInput
            ref="delayedInput"
            class="mb-3"
            :model-value="props.query"
            :delay="200"
            :loading="queryPending"
            :placeholder="placeholder"
            @change="checkQuery" />
    </div>
    <GAlert v-else class="mb-3" variant="info" show>
        <LoadingSpan message="Loading Tool Search" />
    </GAlert>
</template>
