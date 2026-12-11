import { http as rawHttp } from "msw";
import { describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type { components } from "@/api/schema";

import { checkToolSource } from "./runTimeModel";

// The converter's output is not what these tests are about.
vi.mock("schema-to-ts", () => ({ schemaToInterface: vi.fn(async () => "interface inputs {}") }));

const { server, http } = useServerMock();

type UserToolCheckResult = components["schemas"]["UserToolCheckResult"];

interface RefusedAnswer {
    status: 403 | 500;
    err_msg: string;
}

function isRefused(answer: object): answer is RefusedAnswer {
    return "status" in answer;
}

function answer(given: object) {
    if (isRefused(given)) {
        return HttpResponse.json({ err_msg: given.err_msg, err_code: given.status }, { status: given.status });
    }
    return HttpResponse.json(given);
}

function mockRoutes({ validate, runtime = {} }: { validate: UserToolCheckResult | RefusedAnswer; runtime?: object }) {
    const validateBodies: unknown[] = [];
    const runtimeBodies: unknown[] = [];
    const validateSignals: AbortSignal[] = [];
    const runtimeSignals: AbortSignal[] = [];
    // Untyped, because the runtime model's answer has no schema to type it with.
    server.use(
        http.untyped.post("/api/unprivileged_tools/validate", async ({ request }) => {
            validateBodies.push(await request.json());
            validateSignals.push(request.signal);
            return answer(validate);
        }),
        http.untyped.post("/api/unprivileged_tools/runtime_model", async ({ request }) => {
            runtimeBodies.push(await request.json());
            runtimeSignals.push(request.signal);
            return answer(runtime);
        }),
    );
    return { validateBodies, runtimeBodies, validateSignals, runtimeSignals };
}

const REST: UserToolCheckResult = { stage: "rest", problems: [], not_run: [] };
const PROBLEM: components["schemas"]["UserToolProblem"] = {
    check: "schema",
    severity: "error",
    message: "Field required",
    path: ["shell_command"],
};
const LINT: components["schemas"]["UserToolProblem"] = { check: "lint", severity: "warning", message: "L: m" };

describe("checkToolSource", () => {
    it("posts the parsed form in the body save sends", async () => {
        const { validateBodies } = mockRoutes({ validate: REST });
        await checkToolSource("class: GalaxyUserTool\nid: tool\n");
        expect(validateBodies).toEqual([
            {
                src: "representation",
                representation: { class: "GalaxyUserTool", id: "tool" },
                active: true,
                hidden: false,
            },
        ]);
    });

    it("sends nothing for text that does not parse", async () => {
        const { validateBodies, runtimeBodies } = mockRoutes({ validate: REST });
        expect(await checkToolSource("inputs: [1\n")).toEqual({ problems: [] });
        expect(validateBodies).toHaveLength(0);
        expect(runtimeBodies).toHaveLength(0);
    });

    it.each(["", "# only a comment\n", "~\n", "just a string\n", "- a\n- b\n"])(
        "sends nothing for a buffer that is not a mapping: %j",
        async (source) => {
            const { validateBodies, runtimeBodies } = mockRoutes({ validate: REST });
            expect(await checkToolSource(source)).toEqual({ problems: [] });
            expect(validateBodies).toHaveLength(0);
            expect(runtimeBodies).toHaveLength(0);
        },
    );

    it("does not ask for the runtime model until the tool passes the schema", async () => {
        const { runtimeBodies } = mockRoutes({
            validate: { stage: "schema", problems: [PROBLEM], not_run: ["lint", "templates", "container_allowlist"] },
        });
        expect(await checkToolSource("class: GalaxyUserTool\n")).toEqual({ problems: [PROBLEM] });
        expect(runtimeBodies).toHaveLength(0);
    });

    it("fetches the runtime model once the schema passes, problems or not", async () => {
        const { runtimeBodies } = mockRoutes({ validate: { ...REST, problems: [LINT] } });
        expect(await checkToolSource("class: GalaxyUserTool\n")).toEqual({
            problems: [LINT],
            schemaInterface: "interface inputs {}",
        });
        expect(runtimeBodies).toHaveLength(1);
    });

    it("reports a refused validate by its err_msg and does not ask for the runtime model", async () => {
        const { runtimeBodies } = mockRoutes({
            validate: { status: 403, err_msg: "User is not allowed to run unprivileged tools" },
        });
        expect(await checkToolSource("class: GalaxyUserTool\n")).toEqual({
            problems: [],
            requestError: "User is not allowed to run unprivileged tools",
        });
        expect(runtimeBodies).toHaveLength(0);
    });

    it("reports a failed runtime model by its err_msg and keeps the problems", async () => {
        mockRoutes({
            validate: { ...REST, problems: [LINT] },
            runtime: { status: 500, err_msg: "runtime model failed" },
        });
        expect(await checkToolSource("class: GalaxyUserTool\n")).toEqual({
            problems: [LINT],
            requestError: "runtime model failed",
        });
    });

    it("treats a request that never got an answer as no server problems", async () => {
        server.use(rawHttp.post("/api/unprivileged_tools/validate", () => HttpResponse.error()));
        expect(await checkToolSource("class: GalaxyUserTool\n")).toEqual({ problems: [] });
    });

    it("keeps the problems when the runtime model request never gets an answer", async () => {
        const { validateBodies } = mockRoutes({ validate: { ...REST, problems: [LINT] } });
        server.use(rawHttp.post("/api/unprivileged_tools/runtime_model", () => HttpResponse.error()));
        expect(await checkToolSource("class: GalaxyUserTool\n")).toEqual({ problems: [LINT] });
        expect(validateBodies).toHaveLength(1);
    });

    it("passes the abort signal to both requests", async () => {
        const { validateSignals, runtimeSignals } = mockRoutes({ validate: REST });
        const controller = new AbortController();
        await checkToolSource("class: GalaxyUserTool\n", controller.signal);
        controller.abort();
        expect(validateSignals[0]!.aborted).toBe(true);
        expect(runtimeSignals[0]!.aborted).toBe(true);
    });
});
