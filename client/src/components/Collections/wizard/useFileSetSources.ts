import { type Ref, ref } from "vue";

import { getRemoteEntriesAt } from "@/components/Upload/utils";

import type { ListUriResponse, RemoteDirectory, RemoteFile } from "./types";

export function useFileSetSources(isBusy: Ref<boolean>) {
    const pasteData = ref<string[][]>([] as string[][]);
    const pasteText = ref<string>("");
    const tabularDatasetContents = ref<string[][]>([] as string[][]);
    const uris = ref<RemoteFile[]>([]);

    async function setRemoteFilesFolder(uri: string) {
        isBusy.value = true;
        const rawFiles = await getRemoteEntriesAt(uri);
        if (rawFiles) {
            const files: RemoteFile[] = (rawFiles as ListUriResponse).filter(
                (file: RemoteFile | RemoteDirectory) => file["class"] == "File",
            ) as RemoteFile[];
            uris.value = files;
        }
        isBusy.value = false;
    }

    async function onFtp() {
        setRemoteFilesFolder("gxftp://");
    }

    function setDatasetContents(contents: string[][]) {
        tabularDatasetContents.value = contents;
    }

    function setPasteTable(newValue: string[][], text: string) {
        pasteData.value = newValue;
        pasteText.value = text;
    }

    return {
        pasteData,
        pasteText,
        tabularDatasetContents,
        uris,
        setRemoteFilesFolder,
        onFtp,
        setDatasetContents,
        setPasteTable,
    };
}
