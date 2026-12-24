import { onScopeDispose, watch } from "vue";
import { useRoute } from "vue-router";

import { useCompactViewport } from "@/composables/useCompactViewport";
import { useActivityStore } from "@/stores/activityStore";
import { eventBus } from "@/utils/eventBus";

/**
 * Behaviour of a shell with an activity bar on a compact viewport, where a side panel covers the
 * center panel instead of sitting next to it: panels start out closed, and close again when the
 * center panel shows something new. Put the `compact-shell` class on the shell while `isCompact`.
 *
 * The side panel of the activity bar keeps its compact state out of local storage by itself (see
 * `usePanelState`), so nothing here changes the layout of a wider window.
 *
 * @param closePanels closes the panels of the shell other than the activity bar's; a navigation
 *     passes the path it leaves
 * @param activityBarId the activity bar of the shell
 */
export function useCompactShell(closePanels?: (fromPath?: string) => void, activityBarId = "default") {
    const { isCompact } = useCompactViewport();
    const activityStore = useActivityStore(activityBarId);
    const route = useRoute();

    function closeOverlayPanels(fromPath?: string) {
        if (activityStore.isSideBarOpen) {
            activityStore.closeSideBar();
        }
        closePanels?.(fromPath);
    }

    watch(
        isCompact,
        () => {
            if (isCompact.value) {
                closeOverlayPanels();
            }
        },
        { immediate: true },
    );

    watch(
        () => route.fullPath,
        (_newPath, oldPath) => {
            if (isCompact.value) {
                closeOverlayPanels(oldPath);
            }
        },
    );

    // An activity can open its side panel and push its route in one go. If that is the route
    // already showing, the push is not a reason to close the side panel again.
    let sideBarJustOpened = false;
    watch(
        () => activityStore.toggledSideBar,
        () => {
            if (activityStore.isSideBarOpen) {
                sideBarJustOpened = true;
                Promise.resolve().then(() => (sideBarJustOpened = false));
            }
        },
        { flush: "sync" },
    );

    // Pushing the route that is already showing changes no route, and still asks for the center
    // panel: a history item opened again, for example.
    function onRouterPush() {
        if (!isCompact.value) {
            return;
        }
        if (sideBarJustOpened) {
            closePanels?.(route.fullPath);
        } else {
            closeOverlayPanels(route.fullPath);
        }
    }
    eventBus.on("router-push", onRouterPush);
    onScopeDispose(() => eventBus.off("router-push", onRouterPush));

    return { isCompact, activityStore, closeOverlayPanels };
}
