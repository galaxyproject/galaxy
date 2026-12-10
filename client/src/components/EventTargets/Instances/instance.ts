import { computed, type Ref } from "vue";

import type { EventTargetTemplateSummary, UserEventTargetModel } from "@/api/eventTargets";
import { useEventTargetInstancesStore } from "@/stores/eventTargetInstancesStore";
import { useEventTargetTemplatesStore } from "@/stores/eventTargetTemplatesStore";

export function useInstanceAndTemplate(instanceIdRef: Ref<string>) {
    const eventTargetTemplatesStore = useEventTargetTemplatesStore();
    const eventTargetInstancesStore = useEventTargetInstancesStore();
    eventTargetInstancesStore.fetchInstances();
    eventTargetTemplatesStore.fetchTemplates();

    const instance = computed<UserEventTargetModel | null>(
        () => eventTargetInstancesStore.getInstance(instanceIdRef.value) || null,
    );
    const template = computed<EventTargetTemplateSummary | null>(() =>
        instance.value
            ? eventTargetTemplatesStore.getTemplate(instance.value?.template_id, instance.value?.template_version)
            : null,
    );

    return { instance, template };
}
