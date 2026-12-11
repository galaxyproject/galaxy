import type { editor, IDisposable, MonacoEditor, Uri } from "monaco-types";

export interface OwnedModels {
    /** The model at `uri`, created (and from then on owned) only if none exists. */
    getOrCreate(uri: Uri, language: string, value?: string): editor.ITextModel;
    /** Disposes the models this instance created and nothing else. */
    dispose(): void;
}

export function ownedModels(monaco: Pick<MonacoEditor, "editor">): OwnedModels {
    const owned = new Map<string, editor.ITextModel>();

    function getOrCreate(uri: Uri, language: string, value = "") {
        const existing = monaco.editor.getModel(uri);
        if (existing) {
            return existing;
        }
        const model = monaco.editor.createModel(value, language, uri);
        owned.set(uri.toString(), model);
        return model;
    }

    function dispose() {
        owned.forEach((model) => {
            if (!model.isDisposed()) {
                model.dispose();
            }
        });
        owned.clear();
    }

    return { getOrCreate, dispose };
}

/** Calls `attach` with the model at `uri`: now if it exists, otherwise once, when it is created. */
export function whenModelCreated(
    monaco: Pick<MonacoEditor, "editor">,
    uri: Uri,
    attach: (model: editor.ITextModel) => IDisposable,
): IDisposable {
    const wanted = uri.toString();
    let attached: IDisposable | undefined;
    let listener: IDisposable | undefined;

    const existing = monaco.editor.getModel(uri);
    if (existing) {
        attached = attach(existing);
    } else {
        listener = monaco.editor.onDidCreateModel((model) => {
            if (model.uri.toString() === wanted) {
                listener?.dispose();
                listener = undefined;
                attached = attach(model);
            }
        });
    }

    function dispose() {
        listener?.dispose();
        listener = undefined;
        attached?.dispose();
        attached = undefined;
    }

    return { dispose };
}
