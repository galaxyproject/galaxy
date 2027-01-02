<script setup>
import { faChevronLeft, faHistory } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import { useCompactShell } from "@/composables/useCompactShell";
import { useNarrowTouchViewport } from "@/composables/useCompactViewport";
import { usePanels } from "@/composables/usePanels";
import { useChatStore } from "@/stores/chatStore";
import { useUserStore } from "@/stores/userStore";
import { eventBus } from "@/utils/eventBus";
import { localize } from "@/utils/localization";

import CenterFrame from "./CenterFrame.vue";
import ActivityBar from "@/components/ActivityBar/ActivityBar.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GalaxyAI from "@/components/GalaxyAI.vue";
import ChatPanel from "@/components/GalaxyAI/ChatPanel.vue";
import HistoryIndex from "@/components/History/Index.vue";
import FlexPanel from "@/components/Panels/FlexPanel.vue";
import DragAndDropModal from "@/components/Upload/DragAndDropModal.vue";

const chatStore = useChatStore();
const { isRightPanelOpen, isBottomPanelOpen, activeChatId } = storeToRefs(chatStore);
const { historyPanelWidth, chatPanelWidth } = storeToRefs(useUserStore());

const route = useRoute();

watch(
    () => route.path,
    (newPath) => {
        if (newPath.startsWith("/galaxyai")) {
            chatStore.hideChat();
        }
    },
    { immediate: true },
);

/** A list of paths for which `p-3` should not be applied
 *
 * TODO: Maybe we remove this global `p-3` and add it to the individual components that need it instead?
 */
const isNoPaddingPath = computed(() => {
    return (
        route.path.startsWith("/galaxyai") ||
        (route.path.startsWith("/histories/") && route.path.includes("/pages/")) ||
        route.path.startsWith("/pages/editor")
    );
});

/**
 * Every `/galaxyai` route renders one and the same GalaxyAI instance: it rewrites its own route as a
 * conversation is created (`/galaxyai` to `/galaxyai/<id>`) or reset (`/galaxyai/new`) and follows
 * those changes through its `exchangeId` prop, so the live conversation stays in place. The tools
 * list follows its own query, so its search field and open pickers stay in place as the search
 * changes. Invocation query selections keep their live view. All other routes get a fresh
 * component per path and query.
 */
const routerViewKey = computed(() => {
    if (route.path.startsWith("/galaxyai")) {
        return "/galaxyai";
    }
    return route.meta.reuseOnQueryChange ? route.path : route.fullPath;
});

const showCenter = ref(false);
const { showPanels } = usePanels();

const historyPanel = ref(null);

// On a compact viewport the side panels cover the center panel instead of sitting next to it.
const { isCompact, activityStore } = useCompactShell(closeCompactPanels);
const isHistoryPanelShown = computed(() => historyPanel.value?.show ?? false);

function closeDockedChat() {
    if (isRightPanelOpen.value) {
        chatStore.hideChat();
    }
}

function uncoverCenter() {
    if (activityStore.isSideBarOpen) {
        activityStore.closeSideBar();
    }
    onShow(false);
}

function closeCompactPanels(fromPath) {
    onShow(false);
    // Docking the center chat leaves its route to show the docked chat: that one stays.
    if (!fromPath?.startsWith("/galaxyai")) {
        closeDockedChat();
    }
}

function toggleCompactHistory() {
    const open = !isHistoryPanelShown.value;
    if (open) {
        if (activityStore.isSideBarOpen) {
            activityStore.closeSideBar();
        }
        closeDockedChat();
    }
    onShow(open);
}

// Only one panel covers the center panel at a time.
watch(
    () => activityStore.isSideBarOpen,
    (open) => {
        if (open && isCompact.value) {
            onShow(false);
            closeDockedChat();
        }
    },
);
watch(isRightPanelOpen, (open) => {
    if (open && isCompact.value) {
        uncoverCenter();
    }
});

// The chat docked at the bottom is part of the center panel. It stays open under a panel that covers
// it, which keeps what was typed there. Toggling it then uncovers it: closing what nobody sees would
// look like nothing happened.
watch([isBottomPanelOpen, isCompact], ([open, compact], [_wasOpen, wasCompact]) => {
    const covered = activityStore.isSideBarOpen || isHistoryPanelShown.value;
    if (compact && wasCompact && covered) {
        if (!open && chatStore.chatLocation === "bottom") {
            chatStore.showChat();
        }
        uncoverCenter();
    }
});

// An upright tablet has no room for both side panels next to the center panel: the history panel
// starts out closed there, as on a compact viewport. It is as the user left it when the window is
// wide again.
const { isNarrowTouch } = useNarrowTouchViewport();
const historyStartsClosed = computed(() => isCompact.value || isNarrowTouch.value);
const historyShownWhenWide = ref(true);
watch(isHistoryPanelShown, (shown) => {
    if (!historyStartsClosed.value) {
        historyShownWhenWide.value = shown;
    }
});
watch([isCompact, isNarrowTouch], () => {
    onShow(!historyStartsClosed.value && historyShownWhenWide.value);
});

// methods
function hideCenter() {
    showCenter.value = false;
}

function onShow(showPanel) {
    if (historyPanel.value) {
        historyPanel.value.show = showPanel;
    }
}

function onLoad() {
    showCenter.value = true;
}

// life cycle
onMounted(() => {
    // Using a custom event here which, in contrast to watching $route,
    // always fires when a route is pushed instead of validating it first.
    eventBus.on("router-push", hideCenter);
});

onUnmounted(() => {
    eventBus.off("router-push", hideCenter);
});
</script>

<template>
    <div id="columns" class="d-flex" :class="{ 'compact-shell': isCompact }">
        <ActivityBar v-if="showPanels" />
        <div id="center" class="d-flex flex-column w-100" style="min-width: 0">
            <div
                class="center-scroller flex-grow-1 overflow-auto"
                :class="{ 'p-3': !isNoPaddingPath }"
                style="min-height: 0">
                <CenterFrame v-show="showCenter" id="galaxy_main" @load="onLoad" />
                <div v-show="!showCenter" class="h-100">
                    <router-view :key="routerViewKey" class="h-100" />
                </div>
            </div>
            <ChatPanel v-if="isBottomPanelOpen" />
        </div>
        <FlexPanel
            v-if="showPanels"
            ref="historyPanel"
            v-model:reactive-width="historyPanelWidth"
            side="right"
            :initially-shown="!historyStartsClosed">
            <template v-slot:closed-button="{ open }">
                <GButton v-if="!isCompact" class="history-expand-button" size="small" @click="open">
                    <FontAwesomeIcon fixed-width :icon="faChevronLeft" />
                    <transition name="slide">
                        <!-- eslint-disable-next-line vue/require-toggle-inside-transition -- no toggle; slide transition is vestigial and a no-op -->
                        <span>History</span>
                    </transition>
                </GButton>
            </template>
            <HistoryIndex @show="onShow" />
        </FlexPanel>
        <FlexPanel
            v-if="showPanels && isRightPanelOpen"
            v-model:reactive-width="chatPanelWidth"
            panel-id="chat-panel"
            side="right"
            @close="chatStore.hideChat()">
            <GalaxyAI :exchange-id="activeChatId || undefined" docked />
        </FlexPanel>
        <button
            v-if="showPanels && isCompact"
            class="compact-history-toggle"
            :class="{ active: isHistoryPanelShown }"
            type="button"
            data-description="compact history toggle"
            :aria-pressed="isHistoryPanelShown"
            @click="toggleCompactHistory">
            <FontAwesomeIcon fixed-width :icon="faHistory" />
            <span>{{ localize("History") }}</span>
        </button>
        <DragAndDropModal />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.history-expand-button {
    display: flex;
    align-items: center;
    height: 1.6rem;
    margin-top: 0.5rem;
    margin-bottom: 0.5rem;
    position: absolute;
    top: 0;
    right: 0;
    z-index: 100;
    border-top-right-radius: 0;
    border-bottom-right-radius: 0;

    span {
        opacity: 0;
        max-width: 0;
        overflow: hidden;
        transition: all 0.3s ease;
    }

    &:hover span {
        opacity: 1;
        max-width: 100px;
    }
}

// Sticky content is held back by the padding of its scroller; this tells it by how much.
.center-scroller.p-3 {
    --center-scroll-padding: 1rem;
}

// The shell's compact layout is in style/scss/compactShell.scss; this adds the history toggle to it.
#columns.compact-shell {
    // The toggle is the last thing of the activity bar, which leaves it room: at the right end of
    // the bottom bar, or at the bottom of the rail on a short viewport.
    :deep(.activity-bar-container) {
        @include tall-viewport {
            padding-right: var(--compact-activity-width);
        }

        @include short-viewport {
            padding-bottom: var(--compact-activity-bar-height);
        }
    }

    .compact-history-toggle {
        position: absolute;
        bottom: 0;
        z-index: 101;
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 0.25rem;
        width: var(--compact-activity-width);
        height: var(--compact-activity-bar-height);
        padding: 0.625rem 0.125rem 0;
        border: none;
        border-top: $border-default;
        background: $panel-bg-color;

        @include tall-viewport {
            right: 0;
            border-left: $border-default;
        }

        @include short-viewport {
            left: 0;
            border-right: $border-default;
        }
        color: $brand-primary;
        font-size: 1rem;

        span {
            font-size: 0.75rem;
            line-height: 1.15;
        }

        &.active {
            background: $gray-300;
        }

        &:focus-visible {
            outline: 2px solid $brand-primary;
            outline-offset: -2px;
        }
    }
}

// Slide transition for History text
.slide-enter-active,
.slide-leave-active {
    transition: all 0.3s ease;
    overflow: hidden;
}

.slide-enter-from,
.slide-leave-to {
    opacity: 0;
    transform: translateX(10px);
    max-width: 0;
}

.slide-enter-to,
.slide-leave-from {
    opacity: 1;
    transform: translateX(0);
    max-width: 100px;
}
</style>
