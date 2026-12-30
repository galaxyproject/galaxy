import type { UploadCollectionConfig } from "@/composables/upload/collectionTypes";
import type {
    LibraryDatasetUploadItem,
    LocalFileUploadItem,
    NewUploadItem,
    PastedContentUploadItem,
    RemoteFileUploadItem,
    UploadState,
    UrlUploadItem,
} from "@/composables/upload/uploadItemTypes";

export function makePastedItem(overrides: Partial<PastedContentUploadItem> = {}): PastedContentUploadItem {
    return {
        uploadMode: "paste-content",
        name: "file.txt",
        content: "hello world",
        size: 11,
        targetHistoryId: "hist_1",
        dbkey: "?",
        extension: "auto",
        spaceToTab: false,
        toPosixLines: false,
        autoDecompress: true,
        deferred: false,
        ...overrides,
    };
}

export function makeUrlItem(overrides: Partial<UrlUploadItem> = {}): UrlUploadItem {
    return {
        uploadMode: "paste-links",
        name: "file.txt",
        url: "http://example.com/file.txt",
        size: 0,
        targetHistoryId: "hist_1",
        dbkey: "?",
        extension: "auto",
        spaceToTab: false,
        toPosixLines: false,
        autoDecompress: true,
        deferred: false,
        ...overrides,
    };
}

export function makeRemoteFilesItem(overrides: Partial<RemoteFileUploadItem> = {}): RemoteFileUploadItem {
    return {
        uploadMode: "remote-files",
        name: "file.txt",
        url: "ftp://server/file.txt",
        size: 0,
        targetHistoryId: "hist_1",
        dbkey: "?",
        extension: "auto",
        spaceToTab: false,
        toPosixLines: false,
        autoDecompress: true,
        deferred: false,
        ...overrides,
    };
}

export function makeLibraryItem(overrides: Partial<LibraryDatasetUploadItem> = {}): LibraryDatasetUploadItem {
    return {
        uploadMode: "data-library",
        name: "library.txt",
        size: 0,
        targetHistoryId: "hist_1",
        dbkey: "?",
        extension: "auto",
        spaceToTab: false,
        toPosixLines: false,
        autoDecompress: false,
        deferred: false,
        libraryId: "lib_1",
        folderId: "folder_1",
        libraryDatasetId: "library_dataset_1",
        url: "/api/libraries/lib_1/datasets/library_dataset_1",
        ...overrides,
    };
}

export function makeLocalFileItem(overrides: Partial<LocalFileUploadItem> = {}): LocalFileUploadItem {
    const file = new File(["content"], "test.txt");
    return {
        uploadMode: "local-file",
        name: "test.txt",
        size: file.size,
        targetHistoryId: "hist_1",
        dbkey: "?",
        extension: "auto",
        spaceToTab: false,
        toPosixLines: false,
        autoDecompress: true,
        deferred: false,
        fileData: file,
        ...overrides,
    };
}

export function makeCollectionConfig(overrides: Partial<UploadCollectionConfig> = {}): UploadCollectionConfig {
    return {
        name: "My Collection",
        type: "list",
        historyId: "hist_1",
        hideSourceItems: false,
        ...overrides,
    };
}

/** Adds the queue tracking state that turns a new upload item into a queued `UploadItem`. */
export function withUploadState<T extends NewUploadItem>(
    item: T,
    overrides: Partial<UploadState> = {},
): T & UploadState {
    return {
        ...item,
        id: "upload-1",
        status: "queued",
        progress: 0,
        createdAt: 0,
        datasetIds: [],
        ...overrides,
    };
}
