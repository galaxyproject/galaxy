import { watch } from "vue";
import { useRoute } from "vue-router";

import { useHashedUserId } from "@/composables/hashedUserIdFromUserStore";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useActivityStore } from "@/stores/activityStore";

/**
 * Behaviour of a shell with an activity bar on a compact viewport, where a side panel covers the
 * center panel instead of sitting next to it: panels start out closed, and close again when the
 * center panel shows something new. Put the `compact-shell` class on the shell while `isCompact`.
 *
 * @param closePanels closes the panels of the shell other than the activity bar's
 * @param activityBarId the activity bar of the shell
 */
export function useCompactShell(closePanels?: () => void, activityBarId = "default") {
    const { isCompact } = useCompactViewport();
    const activityStore = useActivityStore(activityBarId);
    const route = useRoute();

    function closeOverlayPanels() {
        if (activityStore.isSideBarOpen) {
            activityStore.closeSideBar();
        }
        closePanels?.();
    }

    // The activity store reads the side panel a user left open from local storage once the user
    // is known, so close the panels (again) after that.
    const { hashedUserId } = useHashedUserId();
    watch(
        () => [isCompact.value, hashedUserId.value],
        () => {
            if (isCompact.value) {
                closeOverlayPanels();
            }
        },
        { immediate: true },
    );

    watch(
        () => route.fullPath,
        () => {
            if (isCompact.value) {
                closeOverlayPanels();
            }
        },
    );

    return { isCompact, activityStore, closeOverlayPanels };
}
