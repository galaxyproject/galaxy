import axios from "axios";
import { computed, type Ref, ref, watch } from "vue";

import { GalaxyApi, type HDADetailed } from "@/api";
import type { components } from "@/api/schema";
import { useConfig } from "@/composables/config";
import { Toast } from "@/composables/toast";
import { useConfigStore } from "@/stores/configurationStore";
import { useUserStore } from "@/stores/userStore";
import { errorMessageAsString, rethrowSimple } from "@/utils/simple-error";

export type DatasetProtectionStatus = components["schemas"]["DatasetProtectionStatus"];

/** Response of the user-side recryptor service (`POST /recrypt_header`). */
interface RecryptServiceResponse {
    crypt4gh_header: string;
    crypt4gh_compute_keypair_id: string;
    crypt4gh_compute_keypair_expiration_date: string;
    /** How long before its expiration the compute service stops starting jobs with the keypair, from 0.10.0 on. */
    crypt4gh_compute_keypair_min_remaining_secs?: number | null;
}

const RECRYPT_SERVICE_PORT_PREFERENCE = "crypt4gh_recrypt_service|port";

/** Whether a datatype extension is an encrypted one: the generic `c4gh`, or a typed one like `fastqsanger.c4gh`. */
export function isCrypt4ghExtension(extension: string | null | undefined): boolean {
    return extension === "c4gh" || Boolean(extension?.endsWith(".c4gh"));
}

/** The public Crypt4GH header Galaxy stores in the metadata of an encrypted dataset. */
export function getCrypt4ghHeader(dataset: HDADetailed): string | undefined {
    const header = (dataset as Record<string, unknown>)["metadata_crypt4gh_header"];
    return typeof header === "string" ? header : undefined;
}

/**
 * URL of the user-side recryptor service. The port can be overridden in the
 * user's extra preferences when the admin configured that preference.
 */
export function getRecryptServiceUrl(serviceUrl: string, extraPreferences: unknown): string {
    const url = new URL(serviceUrl);
    if (typeof extraPreferences === "string" && extraPreferences) {
        const port = (JSON.parse(extraPreferences) as Record<string, string>)[RECRYPT_SERVICE_PORT_PREFERENCE];
        if (port) {
            url.port = port;
        }
    }
    url.pathname = `${url.pathname.replace(/\/$/, "")}/recrypt_header`;
    return url.toString();
}

/**
 * Re-encrypt a dataset header to the compute keypair with the user-side recryptor service,
 * turning its failures into messages users can act on.
 */
async function recryptHeader(serviceUrl: string, userHeader: string): Promise<RecryptServiceResponse> {
    try {
        const { data } = await axios.post<RecryptServiceResponse>(serviceUrl, { crypt4gh_header: userHeader });
        return data;
    } catch (err) {
        const status = (err as { response?: { status?: number } }).response?.status;
        if (status === undefined) {
            throw new Error(
                `Could not reach the Crypt4GH recryptor service on your machine at ${new URL(serviceUrl).origin}. ` +
                    "Check that it is running and that your browser trusts its certificate.",
                { cause: err },
            );
        }
        if (status === 422) {
            throw new Error(
                "The Crypt4GH recryptor service on your machine could not open this dataset with your key. " +
                    "Either the dataset was not encrypted for you, or the service could not read your private key " +
                    "(check its passphrase configuration).",
                { cause: err },
            );
        }
        throw new Error(
            `The Crypt4GH recryptor service on your machine failed (HTTP ${status}). ` +
                "Check that it can reach the compute recryptor service.",
            { cause: err },
        );
    }
}

async function fetchProtectionStatus(datasetId: string): Promise<DatasetProtectionStatus> {
    const { data, error } = await GalaxyApi().GET("/api/datasets/{dataset_id}/protection", {
        params: { path: { dataset_id: datasetId } },
    });
    if (error) {
        rethrowSimple(error);
    }
    return data;
}

/**
 * Protection status of a dataset for the current user, and the flow to authorize
 * computation on it. The status is only loaded while `enabled` is true.
 *
 * Authorizing sends the dataset's public Crypt4GH header to the recryptor service
 * running on the user's machine, which re-encrypts it to the compute keypair with
 * the user's private key. The result is registered with Galaxy as a grant bound to
 * the current user; it is never stored with the dataset.
 */
export function useDatasetProtection(datasetId: Ref<string>, enabled: Ref<boolean>) {
    const status = ref<DatasetProtectionStatus | null>(null);
    const authorizing = ref(false);

    async function loadStatus() {
        if (!enabled.value) {
            status.value = null;
            return;
        }
        try {
            status.value = await fetchProtectionStatus(datasetId.value);
        } catch (err) {
            status.value = null;
            Toast.error(errorMessageAsString(err, "Failed to load the dataset protection status."));
        }
    }

    async function authorize(userHeader: string | undefined) {
        if (authorizing.value) {
            return;
        }
        if (!userHeader) {
            Toast.error("Dataset does not have a stored Crypt4GH header.", "Authorization failed");
            return;
        }
        authorizing.value = true;
        try {
            const configStore = useConfigStore();
            const userStore = useUserStore();
            const configuredServiceUrl = configStore.config?.crypt4gh_user_service_url;
            if (!configuredServiceUrl) {
                throw new Error("No Crypt4GH recryptor service is configured.");
            }
            const serviceUrl = getRecryptServiceUrl(
                configuredServiceUrl,
                userStore.currentPreferences?.extra_user_preferences,
            );
            const recrypted = await recryptHeader(serviceUrl, userHeader);
            const { data, error } = await GalaxyApi().PUT("/api/datasets/{dataset_id}/protection", {
                params: { path: { dataset_id: datasetId.value } },
                body: {
                    scheme: "crypt4gh",
                    crypt4gh_compute_header: recrypted.crypt4gh_header,
                    crypt4gh_compute_keypair_id: recrypted.crypt4gh_compute_keypair_id,
                    crypt4gh_compute_keypair_expiration_date: recrypted.crypt4gh_compute_keypair_expiration_date,
                    crypt4gh_compute_keypair_min_remaining_secs:
                        recrypted.crypt4gh_compute_keypair_min_remaining_secs ?? null,
                },
            });
            if (error) {
                rethrowSimple(error);
            }
            status.value = data;
            Toast.success("This dataset can now be used in your jobs.");
        } catch (err) {
            Toast.error(errorMessageAsString(err, "Crypt4GH authorization failed."), "Authorization failed");
        } finally {
            authorizing.value = false;
        }
    }

    watch([datasetId, enabled], loadStatus, { immediate: true });

    return { status, authorizing, authorize };
}

/** Ids of the datasets selected in the values of a workflow run form, without collections. */
export function selectedDatasetIds(formValues: Record<string, unknown>): string[] {
    const ids = new Set<string>();
    for (const value of Object.values(formValues)) {
        const selected = (value as { values?: unknown } | null)?.values;
        if (Array.isArray(selected)) {
            for (const entry of selected as { id?: string; src?: string }[]) {
                if (entry?.src === "hda" && entry.id) {
                    ids.add(entry.id);
                }
            }
        }
    }
    return [...ids];
}

/**
 * What the current user should know about the encrypted datasets selected in a workflow run form:
 * how many of them are not authorized for jobs, and the latest time a step can start with them.
 * Later steps protect their outputs like their inputs, so this time holds for the whole workflow.
 */
export function useProtectedInputsDeadline(formValues: Ref<Record<string, unknown>>) {
    const { config } = useConfig();
    const statuses = ref<Record<string, DatasetProtectionStatus | null>>({});

    const datasetIds = computed(() => (config.value?.crypt4gh_enabled ? selectedDatasetIds(formValues.value) : []));
    const protectedStatuses = computed(() =>
        datasetIds.value
            .map((id) => statuses.value[id])
            .filter((status): status is DatasetProtectionStatus => Boolean(status?.protected)),
    );
    const notAuthorizedCount = computed(() => protectedStatuses.value.filter((status) => !status.ready).length);
    const startBefore = computed(() => {
        const times = protectedStatuses.value
            .filter((status) => status.ready && status.expires_at)
            .map((status) => new Date(`${status.expires_at}Z`).getTime());
        return times.length ? new Date(Math.min(...times)) : null;
    });

    async function loadStatus(datasetId: string) {
        statuses.value[datasetId] = null;
        try {
            statuses.value[datasetId] = await fetchProtectionStatus(datasetId);
        } catch {
            // Only a hint: the jobs report an unusable input themselves.
        }
    }

    watch(
        datasetIds,
        (ids) => {
            ids.filter((id) => !(id in statuses.value)).forEach(loadStatus);
        },
        { immediate: true },
    );

    return { notAuthorizedCount, startBefore };
}
