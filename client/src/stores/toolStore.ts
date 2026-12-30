/**
 * Requests tools, and various panel views
 */

import axios, { type AxiosResponse } from "axios";
import { defineStore } from "pinia";
import { computed, type Ref, ref, shallowRef } from "vue";

import { GalaxyApi } from "@/api";
import {
    MY_PANEL_VIEW_DESCRIPTION,
    MY_PANEL_VIEW_ID,
    MY_PANEL_VIEW_NAME,
    MY_PANEL_VIEW_TYPE,
} from "@/components/Panels/panelViews";
import { FAVORITES_KEYS, filterTools, type types_to_icons } from "@/components/Panels/utilities";
import { parseHelpForSummary } from "@/components/ToolsList/utilities";
import { useUserLocalStorage } from "@/composables/userLocalStorage";
import { getAppRoot } from "@/onload/loadConfig";
import { rethrowSimple } from "@/utils/simple-error";

/** Tool ids per `GET /api/tools/entries` request, so the URL stays well below common server limits. */
const TOOL_ENTRIES_BATCH_SIZE = 50;

export type FilterValue = string | string[] | undefined;

export interface FilterSettings {
    [key: string]: FilterValue;
    name?: string;
    section?: string;
    ontology?: string;
    id?: string;
    owner?: string;
    help?: string;
    tag?: string[];
}

export interface Panel {
    id: string;
    model_class: string;
    name: string;
    description: string;
    view_type: keyof typeof types_to_icons;
    searchable: boolean;
}

// TODO: Once the backend models are typed, we will replace these with the generated types from the schema.
export interface Tool {
    model_class: string;
    id: string;
    name: string;
    version: string;
    description: string;
    labels: string[];
    edam_operations: string[];
    edam_topics: string[];
    tool_tags?: string[];
    hidden: "" | boolean;
    is_workflow_compatible: boolean;
    xrefs: string[];
    config_file: string;
    link: string;
    panel_section_id: string;
    panel_section_name: string | null;
    form_style: string;
    disabled?: boolean;
    icon?: string;
    tool_shed_repository?: {
        name: string;
        owner: string;
        changeset_revision: string;
        tool_shed: string;
    };
    help?: string;
}

export interface ToolSection {
    model_class: "ToolSection";
    id: string;
    name: string;
    title?: string;
    version?: string;
    description?: string;
    links?: Record<string, string>;
    tools?: (string | ToolSectionLabel)[];
    elems?: (Tool | ToolSection)[]; // TODO: Are we sure that a `ToolSection` can have `ToolSection` children?
}

export interface ToolSectionLabel {
    model_class: "ToolSectionLabel";
    id: string;
    text: string;
    version?: string;
    description?: string | null;
    links?: Record<string, string> | null;
}

export type ToolPanelItem = Tool | ToolSection | ToolSectionLabel;

export type ToolHelpData = {
    help?: string;
    helpFormat?: string;
    summary?: string;
    failed?: boolean;
};

type ToolHelpResponse = {
    help?: string;
    help_format?: string;
};

const MY_PANEL_VIEW: Panel = {
    id: MY_PANEL_VIEW_ID,
    model_class: "MyToolsToolPanelView",
    name: MY_PANEL_VIEW_NAME,
    description: MY_PANEL_VIEW_DESCRIPTION,
    view_type: MY_PANEL_VIEW_TYPE,
    searchable: true,
};

const DEFAULT_PANEL_VIEW_ID = "default";

const NO_TOOL_TAGS: string[] = [];

export const useToolStore = defineStore("toolStore", () => {
    // Set only by the bulk load: `toolsById` can also hold single tools from `fetchToolForId`.
    const allToolsLoaded = ref(false);
    // Shared by concurrent callers so the bulk list is downloaded once.
    let allToolsRequest: Promise<void> | null = null;
    // The request loading each id `fetchMissingTools` has asked for. An id is requested
    // once, even if it doesn't resolve, and later callers wait for the same request.
    const missingToolRequests = new Map<string, Promise<void>>();
    // Ids lookups missed during the current task, loaded together in one request.
    const queuedMissingToolIds = new Set<string>();
    const currentPanelView: Ref<string> = useUserLocalStorage("tool-store-view", "");
    const defaultPanelView: Ref<string> = ref("");
    const loading = ref(false);
    const panels = ref<Record<string, Panel>>({});
    const searchWorker = ref<Worker | undefined>(undefined);
    const toolTagsById = shallowRef<Record<string, string[]> | null>(null);
    const toolTagsLoaded = computed(() => toolTagsById.value !== null);
    const rawToolsById = shallowRef<Record<string, Tool>>({});
    // Tool definitions and curated tags are independent resources. Decorate on read,
    // so replacing the mapping also removes tags that no longer exist. Decorated tools
    // are reused while their definition and tags are unchanged, so saving one tool
    // doesn't hand every consumer a new object for every other tool.
    const decoratedTools = new WeakMap<Tool, Tool>();
    const toolsById = computed((): Record<string, Tool> => {
        const mapping = toolTagsById.value;
        if (mapping === null) {
            return rawToolsById.value;
        }
        const decorated: Record<string, Tool> = {};
        for (const [id, tool] of Object.entries(rawToolsById.value)) {
            const tags = mapping[id] ?? NO_TOOL_TAGS;
            let decoratedTool = decoratedTools.get(tool);
            if (decoratedTool?.tool_tags !== tags) {
                decoratedTool = { ...tool, tool_tags: tags };
                decoratedTools.set(tool, decoratedTool);
            }
            decorated[id] = decoratedTool;
        }
        return decorated;
    });
    const toolTagNames = computed(() => {
        const tagLists =
            toolTagsById.value === null
                ? Object.values(rawToolsById.value).map((tool) => tool.tool_tags ?? [])
                : Object.values(toolTagsById.value);
        return [...new Set(tagLists.flat())].sort((left, right) => left.localeCompare(right));
    });
    let toolTagsRequest: Promise<void> | null = null;
    const toolResults = ref<Record<string, string[]>>({});
    const toolSections = ref<Record<string, Record<string, ToolPanelItem>>>({});
    const fetchedHelpIds = ref<Map<string, Promise<void>>>(new Map());
    /** In-flight tool requests by id, so concurrent `fetchToolForId` callers share one request */
    const toolFetches = new Map<string, Promise<void>>();
    const helpDataCached = ref<Record<string, ToolHelpData>>({});

    const currentToolSections = computed(() => {
        const effectiveView = currentPanelView.value;
        return toolSections.value[effectiveView] || {};
    });

    const getLinkById = computed(() => {
        return (toolId: string) => {
            const tool = toolsById.value[toolId];
            const appRoot = getAppRoot();
            if (tool && tool.model_class === "DataSourceTool") {
                return `${appRoot}tool_runner/data_source_redirect?tool_id=${encodeURIComponent(toolId)}`;
            } else if (tool?.model_class) {
                return `${appRoot}?tool_id=${encodeURIComponent(toolId)}&version=latest`;
            } else {
                // accommodates hacky toolbox markdown directive overload
                return undefined;
            }
        };
    });

    const getTargetById = computed(() => {
        return (toolId: string) => {
            const tool = toolsById.value[toolId];
            return tool?.model_class === "DataSourceTool" ? "_top" : "galaxy_main";
        };
    });

    const getToolsById = computed(() => {
        return (q?: string) => {
            if (!q?.trim()) {
                return toolsById.value;
            } else {
                // own-property check: "constructor" must not reach filterTools from the prototype;
                // `in` comes first because Vue tracks it, so results added for `q` later trigger an update
                const results =
                    q in toolResults.value && Object.hasOwn(toolResults.value, q) ? toolResults.value[q] : undefined;
                return filterTools(toolsById.value, results || []);
            }
        };
    });

    const getInteractiveTools = computed(() => {
        return () => {
            return Object.values(toolsById.value).filter((tool) => tool.model_class === "InteractiveTool");
        };
    });

    /**
     * The tool with this exact id, or `undefined` while it is unknown. An id the bulk
     * list leaves out, such as an older version a favorite or a job refers to, is
     * loaded with `fetchMissingTools`, and the result updates once it arrives.
     */
    const getToolForId = computed(() => {
        return (toolId: string): Tool | undefined => {
            const tool = toolsById.value[toolId];
            if (!tool && allToolsLoaded.value) {
                queueMissingTool(toolId);
            }
            return tool;
        };
    });

    /** The name of the tool with this exact id, or `defaultValue` while it is unknown (see `getToolForId`). */
    const getToolNameById = computed(() => {
        return (toolId: string, defaultValue = "...") => getToolForId.value(toolId)?.name || defaultValue;
    });

    /**
     * Get the IDs of tools whose name matches the given query string.
     * @param queryName A name query to filter tools by.
     * @param exact Whether to match the name exactly (user typed in quoted '' name). Defaults to `false`.
     *
     *              Function is **case-insensitive** for `exact = true` on purpose because we're not expecting
     *              users to type tool names with exact casing, but rather to match only the tool they are looking for.
     *              For e.g.: There are two tools, "Advanced Cut" and "Cut", and the user types `"'cut'"`, it should
     *              only match "Cut". If `exact = false`, it would match both "Advanced Cut" and "Cut".
     * @returns An array of tool IDs whose names match the given query.
     */
    const getToolIdsByName = computed(() => {
        return (queryName: string, exact = false) => {
            function matches(name: string) {
                return exact ? name === lowerQuery : name.includes(lowerQuery);
            }

            const lowerQuery = queryName.trim().toLowerCase();
            return Object.values(toolsById.value)
                .filter((tool) => matches(tool.name.toLowerCase()))
                .map((tool) => tool.id);
        };
    });

    const isPanelPopulated = computed(() => {
        return Object.keys(toolsById.value).length > 0 && Object.keys(currentToolSections.value).length > 0;
    });

    /** These are filtered tool sections (`ToolSection[]`) for the `currentPanel`;
     * Only sections that are typically referenced by `Tool.panel_section_id`
     * are included for the `default` view, while for ontologies, only ontologies are
     * included and `Uncategorized` section is skipped.
     */
    const panelSections = computed(() => {
        return (panelView: string) => {
            return Object.values(toolSections.value[panelView] || {}).filter((section) => {
                const sec = section as ToolSection;
                return (
                    sec.tools &&
                    sec.tools.length > 0 &&
                    sec.id !== "uncategorized" &&
                    sec.id !== "builtin_converters" &&
                    sec.name !== undefined
                );
            }) as ToolSection[];
        };
    });

    const sectionDatalist = computed(() => {
        return (panelView: string) => {
            return panelSections.value(panelView).map((section) => {
                return { value: section.id, text: section.name };
            });
        };
    });

    async function fetchToolSections(panelView: string) {
        if (!panelView || toolSections.value[panelView]) {
            return;
        }
        try {
            loading.value = true;
            const { data } = await axios.get(`${getAppRoot()}api/tool_panels/${panelView}`);
            saveToolSections(panelView, data);
        } catch (e) {
            rethrowSimple(e);
        } finally {
            loading.value = false;
        }
    }

    async function fetchPanels() {
        try {
            if (!defaultPanelView.value || Object.keys(panels.value).length === 0) {
                const { data } = await axios.get(`${getAppRoot()}api/tool_panels`);
                defaultPanelView.value = data.default_panel_view;
                panels.value = {
                    ...data.views,
                    ...(data.views[MY_PANEL_VIEW_ID] ? {} : { [MY_PANEL_VIEW_ID]: MY_PANEL_VIEW }),
                };
            }
        } catch (e) {
            rethrowSimple(e);
        }
    }

    async function fetchToolForId(toolId: string) {
        if (toolsById.value[toolId]) {
            return;
        }
        const existing = toolFetches.get(toolId);
        if (existing) {
            return existing;
        }
        const promise = (async () => {
            try {
                const { data } = await axios.get(`${getAppRoot()}api/tools/${toolId}`);
                saveToolForId(toolId, data);
            } catch (e) {
                rethrowSimple(e);
            } finally {
                toolFetches.delete(toolId);
            }
        })();
        toolFetches.set(toolId, promise);
        return promise;
    }

    async function fetchTools(q?: string) {
        try {
            loading.value = true;
            // Backend search
            if (q?.trim()) {
                // We have either cached the backend search result,
                // or it is a favorites search (which we always repeat for changes).
                // Own-property check: a query like "constructor" must not resolve
                // through the prototype chain and pass as a cached result.
                const cached = Object.hasOwn(toolResults.value, q) ? toolResults.value[q] : undefined;
                if (!cached || FAVORITES_KEYS.includes(q.trim())) {
                    const { data } = await axios.get(`${getAppRoot()}api/tools`, { params: { q } });
                    saveToolResults(q, data);
                }
            }

            // Fetch all tools by IDs if not already fetched.
            if (!allToolsLoaded.value) {
                await fetchAllTools();
            }
        } catch (e) {
            rethrowSimple(e);
        } finally {
            loading.value = false;
        }
    }

    function fetchAllTools(): Promise<void> {
        if (!allToolsRequest) {
            allToolsRequest = (async () => {
                try {
                    // The newest version of each tool; `fetchMissingTools` loads other
                    // versions when something refers to them.
                    const { data } = await axios.get(`${getAppRoot()}api/tools`, {
                        params: { in_panel: false, latest_only: true },
                    });
                    saveAllTools(data as Tool[]);
                } finally {
                    allToolsRequest = null;
                }
            })();
        }
        return allToolsRequest;
    }

    /**
     * Add the tool versions that `toolIds` name but the bulk list (newest
     * versions only) leaves out, such as an older version a favorite refers to.
     * Does nothing until the bulk list is loaded, since every id would look
     * missing before that. Each id is requested once, unless the request fails;
     * resolves once every id has been answered, including ids another caller
     * requested.
     */
    async function fetchMissingTools(toolIds: string[]) {
        if (!allToolsLoaded.value) {
            return;
        }
        const wanted = [...new Set(toolIds)].filter((toolId) => !rawToolsById.value[toolId]);
        const missing = wanted.filter((toolId) => !missingToolRequests.has(toolId));
        for (let start = 0; start < missing.length; start += TOOL_ENTRIES_BATCH_SIZE) {
            const batch = missing.slice(start, start + TOOL_ENTRIES_BATCH_SIZE);
            const request = fetchToolEntries(batch);
            batch.forEach((toolId) => missingToolRequests.set(toolId, request));
        }
        await Promise.all(new Set(wanted.map((toolId) => missingToolRequests.get(toolId))));
    }

    /** Load these tool versions. Never rejects: a failed request is forgotten, so a later call retries its ids. */
    async function fetchToolEntries(toolIds: string[]) {
        let entries: unknown[] | undefined;
        try {
            const { data } = await GalaxyApi().GET("/api/tools/entries", {
                params: { query: { tool_ids: toolIds } },
            });
            // An error response resolves without `data`.
            entries = data;
        } catch {
            // A network failure rejects.
        }
        if (!entries) {
            toolIds.forEach((toolId) => missingToolRequests.delete(toolId));
            return;
        }
        if (entries.length > 0) {
            const loaded = Object.fromEntries((entries as Tool[]).map((tool) => [tool.id, tool]));
            rawToolsById.value = { ...rawToolsById.value, ...loaded };
        }
    }

    function queueMissingTool(toolId: string) {
        if (missingToolRequests.has(toolId) || queuedMissingToolIds.has(toolId)) {
            return;
        }
        if (queuedMissingToolIds.size === 0) {
            queueMicrotask(() => {
                const toolIds = [...queuedMissingToolIds];
                queuedMissingToolIds.clear();
                fetchMissingTools(toolIds);
            });
        }
        queuedMissingToolIds.add(toolId);
    }

    /**
     * Load the curated mapping independently of tool definitions. Cached and in-flight
     * requests are shared; `force` explicitly refreshes an already-loaded catalog.
     */
    async function fetchToolTagsMapping(force = false) {
        if (toolTagsLoaded.value && !force) {
            return;
        }
        if (toolTagsRequest) {
            return toolTagsRequest;
        }
        toolTagsRequest = (async () => {
            try {
                const { data } = await axios.get(`${getAppRoot()}api/tags/tool_tags`);
                toolTagsById.value = (data ?? {}) as Record<string, string[]>;
            } catch (e) {
                rethrowSimple(e);
            } finally {
                toolTagsRequest = null;
            }
        })();
        return toolTagsRequest;
    }

    async function fetchHelpForId(toolId: string) {
        const cached = helpDataCached.value[toolId];
        if (cached && !cached.failed) {
            return;
        }
        const existing = fetchedHelpIds.value.get(toolId);
        if (existing) {
            return existing;
        }
        const promise = (async () => {
            try {
                const toolHelpData: ToolHelpData = {};

                const { data } = (await axios.get(
                    `${getAppRoot()}api/tools/${encodeURIComponent(toolId)}/build`,
                )) as AxiosResponse<ToolHelpResponse>;

                const help = data.help;
                toolHelpData.helpFormat = data.help_format;
                if (help && help !== "\n") {
                    toolHelpData.help = help;
                    toolHelpData.summary = parseHelpForSummary(help);
                } else {
                    toolHelpData.help = ""; // for cases where helpText == '\n'
                }

                helpDataCached.value[toolId] = toolHelpData;
            } catch (error) {
                console.error("Error fetching help:", error);
                // Settle current consumers but allow a later request to retry.
                helpDataCached.value[toolId] = { help: "", failed: true };
                fetchedHelpIds.value.delete(toolId);
            }
        })();
        fetchedHelpIds.value.set(toolId, promise);
        return promise;
    }

    async function initializePanel() {
        try {
            currentPanelView.value = currentPanelView.value || defaultPanelView.value;
            await setPanel(currentPanelView.value);
        } catch {
            await setPanel(defaultPanelView.value);
        }
    }

    function saveAllTools(toolsData: Tool[]) {
        // Merge: the bulk list omits hidden tools that `fetchToolForId` may have cached.
        rawToolsById.value = toolsData.reduce(
            (acc, item) => {
                acc[item.id] = item;
                return acc;
            },
            { ...rawToolsById.value } as Record<string, Tool>,
        );
        allToolsLoaded.value = true;
    }

    function saveToolSections(panelView: string, newPanel: { [id: string]: ToolPanelItem }) {
        toolSections.value[panelView] = newPanel;
    }

    function saveToolForId(toolId: string, toolData: Tool) {
        // Definitions use a shallowRef, so replace the map to notify consumers.
        rawToolsById.value = { ...rawToolsById.value, [toolId]: toolData };
    }

    function saveToolResults(whooshQuery: string, toolsData: Array<string>) {
        toolResults.value[whooshQuery] = toolsData;
    }

    async function setPanel(panelView: string) {
        try {
            if (panelView === MY_PANEL_VIEW_ID) {
                const sectionedPanelView =
                    defaultPanelView.value && defaultPanelView.value !== MY_PANEL_VIEW_ID
                        ? defaultPanelView.value
                        : panels.value[DEFAULT_PANEL_VIEW_ID]
                          ? DEFAULT_PANEL_VIEW_ID
                          : null;
                if (sectionedPanelView) {
                    await fetchToolSections(sectionedPanelView);
                }
            }
            await fetchToolSections(panelView);
            currentPanelView.value = panelView;
        } catch (e) {
            rethrowSimple(e);
        }
    }

    return {
        allToolsLoaded,
        currentPanelView,
        currentToolSections,
        defaultPanelView,
        fetchHelpForId,
        fetchedHelpIds,
        fetchToolSections,
        fetchPanels,
        fetchMissingTools,
        fetchToolForId,
        fetchTools,
        fetchToolTagsMapping,
        getLinkById,
        getTargetById,
        helpDataCached,
        initializePanel,
        isPanelPopulated,
        loading,
        getToolForId,
        getToolIdsByName,
        getToolNameById,
        getToolsById,
        getInteractiveTools,
        panels,
        panelSections,
        saveAllTools,
        saveToolForId,
        saveToolResults,
        searchWorker,
        sectionDatalist,
        setPanel,
        toolTagsLoaded,
        toolTagsById,
        toolTagNames,
        rawToolsById,
        toolsById,
        toolSections,
    };
});
