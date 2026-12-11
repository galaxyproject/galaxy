import type { RequestedTool, ToolInstallationRequestNotificationContent } from "@/api/notifications";

/** The main Tool Shed; repositories hosted there are named without their host. */
const MAIN_TOOL_SHED_HOST = "toolshed.g2.bx.psu.edu";

export interface ToolShedRepository {
    host: string;
    owner: string;
    name: string;
}

/** Splits a tool shed repository id (`<host>/repos/<owner>/<repo>`) into its parts; undefined if it has another form. */
export function parseToolShedId(toolShedId: string | null | undefined): ToolShedRepository | undefined {
    const match = toolShedId?.match(/^(?:https?:\/\/)?([^/]+)\/repos\/([^/]+)\/([^/]+)/);
    if (!match) {
        return undefined;
    }
    const [, host, owner, name] = match;
    return host && owner && name ? { host, owner, name } : undefined;
}

/** Display label for a requested tool: name, else shed repository name, else shed id, else URL, else a placeholder. */
export function toolLabel(tool: RequestedTool | undefined): string {
    return (
        tool?.name ||
        parseToolShedId(tool?.tool_shed_id)?.name ||
        tool?.tool_shed_id ||
        tool?.tool_url ||
        "(unspecified)"
    );
}

/**
 * Short form of a tool's shed repository, `owner/repo`, naming the host only when it is not the
 * main Tool Shed. Falls back to the raw shed id when it cannot be parsed, unless that id already
 * serves as the tool's label.
 */
export function toolRepositoryLabel(tool: RequestedTool): string | undefined {
    if (!tool.tool_shed_id) {
        return undefined;
    }
    const repository = parseToolShedId(tool.tool_shed_id);
    if (!repository) {
        return tool.name ? tool.tool_shed_id : undefined;
    }
    const ownerAndName = `${repository.owner}/${repository.name}`;
    return repository.host === MAIN_TOOL_SHED_HOST ? ownerAndName : `${ownerAndName} (${repository.host})`;
}

/**
 * Short card title saying what was requested, e.g. "Tool request: 9 tools". The card's first line
 * names who asked and for which workflow, with links, so the title does not repeat them and stays
 * short in the narrow notifications panel. `currentUserEmail` lets the requester's own copy read
 * "Your tool request: ...".
 */
export function toolRequestTitle(
    content: ToolInstallationRequestNotificationContent,
    currentUserEmail?: string | null,
): string {
    const ownRequest = Boolean(content.requester_email) && content.requester_email === currentUserEmail;
    const tools = content.tools;
    const what = tools.length === 1 ? toolLabel(tools[0]) : `${tools.length} tools`;
    return `${ownRequest ? "Your tool request" : "Tool request"}: ${what}`;
}
