import { GalaxyApi } from "@/api";
import type { UserEventTargetModel } from "@/api/eventTargets";

const updateUrl = "/api/event_target_instances/{uuid}";

export async function hide(instance: UserEventTargetModel) {
    const payload = { hidden: true };
    const { data: eventTarget } = await GalaxyApi().PUT(updateUrl, {
        params: {
            path: { uuid: String(instance?.uuid) },
        },
        body: payload,
    });
    return eventTarget;
}
