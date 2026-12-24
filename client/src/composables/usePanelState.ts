import { computed, ref, type UnwrapRef, watch, type WritableComputedRef } from "vue";

import { useCompactViewport } from "@/composables/useCompactViewport";
import { useUserLocalStorage } from "@/composables/userLocalStorage";

/**
 * Which panel is open, or whether one is: remembered in the user's local storage, except on a
 * compact viewport. There a panel covers the center panel, so it starts out as `compactValue`
 * (closed), and what opens or closes there is not written down. The layout a user left in a wider
 * window, or has in another window that shares the storage, is the one they find again.
 *
 * @param key local storage key of the remembered state
 * @param initialValue the state before the user changed it
 * @param compactValue the state a compact viewport starts out with
 */
export function usePanelState<T extends string | boolean>(
    key: string,
    initialValue: T,
    compactValue: T,
): WritableComputedRef<UnwrapRef<T>> {
    const { isCompact } = useCompactViewport();
    const remembered = useUserLocalStorage<T>(key, initialValue);
    const onCompact = ref<T>(compactValue);

    // back to the start for the next time the viewport is compact
    watch(isCompact, (compact) => {
        if (!compact) {
            onCompact.value = compactValue as UnwrapRef<T>;
        }
    });

    return computed({
        get: () => (isCompact.value ? onCompact.value : remembered.value),
        set: (value) => {
            if (isCompact.value) {
                onCompact.value = value;
            } else {
                remembered.value = value;
            }
        },
    });
}
