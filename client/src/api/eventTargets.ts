import { faGithub } from "@fortawesome/free-brands-svg-icons";
import { faGlobe, type IconDefinition } from "font-awesome-6";

import type { components } from "@/api/schema";
import { contains } from "@/utils/filtering";

export type EventTargetTemplateSummary = components["schemas"]["EventTargetTemplateSummary"];
export type EventTargetTemplateSummaries = EventTargetTemplateSummary[];

export type UserEventTargetModel = components["schemas"]["UserEventTargetModel"];
export type EventTargetTypes = UserEventTargetModel["type"];
export type EventTargetTypesDetail = Record<EventTargetTypes, { icon: IconDefinition; message: string }>;

export const templateTypes: EventTargetTypesDetail = {
    http: {
        icon: faGlobe,
        message: "This event target sends an HTTP request to a web address when your workflow finishes.",
    },
    github_dispatch: {
        icon: faGithub,
        message: "This event target sends a dispatch event to a GitHub repository when your workflow finishes.",
    },
};

export const EventTargetsValidFilters = {
    name: {
        placeholder: "name",
        type: String,
        handler: contains("name"),
        menuItem: false,
    },
    type: {
        placeholder: "type",
        type: String,
        handler: contains("type"),
        menuItem: false,
    },
};
