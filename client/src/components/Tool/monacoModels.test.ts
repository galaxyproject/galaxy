import type { MonacoEditor, Uri } from "monaco-types";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ownedModels, whenModelCreated } from "./monacoModels";

interface FakeUri {
    toString(): string;
}

interface FakeModel {
    uri: FakeUri;
    getValue(): string;
    getLanguageId(): string;
    dispose: ReturnType<typeof vi.fn>;
    isDisposed(): boolean;
}

type CreateListener = (model: FakeModel) => void;

function fakeMonaco() {
    const models = new Map<string, FakeModel>();
    const listeners = new Set<CreateListener>();
    return {
        editor: {
            getModel(uri: FakeUri): FakeModel | null {
                return models.get(uri.toString()) ?? null;
            },
            createModel(value: string, language: string, uri: FakeUri): FakeModel {
                const model: FakeModel = {
                    uri,
                    getValue: () => value,
                    getLanguageId: () => language,
                    dispose: vi.fn(),
                    isDisposed: () => false,
                };
                models.set(uri.toString(), model);
                [...listeners].forEach((listener) => listener(model));
                return model;
            },
            onDidCreateModel(listener: CreateListener) {
                listeners.add(listener);
                return { dispose: () => listeners.delete(listener) };
            },
        },
    };
}

function uri(path: string) {
    return { toString: () => `file:///${path}` } as Uri;
}

describe("monacoModels", () => {
    let monaco: Pick<MonacoEditor, "editor">;

    beforeEach(() => {
        monaco = fakeMonaco() as unknown as Pick<MonacoEditor, "editor">;
    });

    describe("ownedModels", () => {
        it("returns a model that already exists and leaves it alone on dispose", () => {
            const foreign = monaco.editor.createModel("theirs", "yaml-with-js", uri("other.yml"));
            const models = ownedModels(monaco);
            expect(models.getOrCreate(uri("other.yml"), "typescript")).toBe(foreign);
            const mine = models.getOrCreate(uri("embedded-model.js"), "typescript", "x");
            models.dispose();
            expect(mine.dispose).toHaveBeenCalledTimes(1);
            expect(foreign.dispose).not.toHaveBeenCalled();
        });

        it("creates each model once", () => {
            const models = ownedModels(monaco);
            const first = models.getOrCreate(uri("runtime-defs.ts"), "typescript");
            expect(models.getOrCreate(uri("runtime-defs.ts"), "typescript")).toBe(first);
        });

        it("creates a model with the value and language it was given, and empty by default", () => {
            const models = ownedModels(monaco);
            const fragment = models.getOrCreate(uri("temp-fragment-0"), "typescript", "inputs.x");
            expect(fragment.getValue()).toBe("inputs.x");
            expect(fragment.getLanguageId()).toBe("typescript");
            expect(models.getOrCreate(uri("runtime-defs.ts"), "typescript").getValue()).toBe("");
        });

        it("does not dispose a model that is already disposed", () => {
            const models = ownedModels(monaco);
            const mine = models.getOrCreate(uri("temp-fragment-0"), "typescript");
            mine.isDisposed = () => true;
            models.dispose();
            expect(mine.dispose).not.toHaveBeenCalled();
        });
    });

    describe("whenModelCreated", () => {
        it("attaches at once when the model exists", () => {
            const tool = monaco.editor.createModel("", "yaml-with-js", uri("tool.yml"));
            const attach = vi.fn(() => ({ dispose: vi.fn() }));
            whenModelCreated(monaco, uri("tool.yml"), attach);
            expect(attach).toHaveBeenCalledExactlyOnceWith(tool);
        });

        it("attaches when the model is created later, and only for its own URI", () => {
            const attach = vi.fn(() => ({ dispose: vi.fn() }));
            whenModelCreated(monaco, uri("tool.yml"), attach);
            monaco.editor.createModel("", "yaml-with-js", uri("diff-original.yml"));
            expect(attach).not.toHaveBeenCalled();
            const tool = monaco.editor.createModel("", "yaml-with-js", uri("tool.yml"));
            expect(attach).toHaveBeenCalledExactlyOnceWith(tool);
        });

        it("attaches once, even if a model is created at its URI again", () => {
            const attach = vi.fn(() => ({ dispose: vi.fn() }));
            whenModelCreated(monaco, uri("tool.yml"), attach);
            const tool = monaco.editor.createModel("", "yaml-with-js", uri("tool.yml"));
            monaco.editor.createModel("", "yaml-with-js", uri("tool.yml"));
            expect(attach).toHaveBeenCalledExactlyOnceWith(tool);
        });

        it("detaches a model it attached when it was created later", () => {
            const detach = vi.fn();
            const waiting = whenModelCreated(monaco, uri("tool.yml"), () => ({ dispose: detach }));
            monaco.editor.createModel("", "yaml-with-js", uri("tool.yml"));
            expect(detach).not.toHaveBeenCalled();
            waiting.dispose();
            expect(detach).toHaveBeenCalledTimes(1);
        });

        it("detaches and stops listening on dispose", () => {
            const detach = vi.fn();
            const attach = vi.fn(() => ({ dispose: detach }));
            const tool = monaco.editor.createModel("", "yaml-with-js", uri("tool.yml"));
            whenModelCreated(monaco, uri("tool.yml"), attach).dispose();
            expect(detach).toHaveBeenCalledTimes(1);
            const waiting = whenModelCreated(monaco, uri("later.yml"), attach);
            waiting.dispose();
            monaco.editor.createModel("", "yaml-with-js", uri("later.yml"));
            expect(attach).toHaveBeenCalledExactlyOnceWith(tool);
        });
    });
});
