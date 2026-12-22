<template>
    <section class="external-id">
        <GAlert :show="!!connectExternal" variant="info">
            You are logged in. You can now connect the Galaxy user account with the email <i>{{ userEmail }}</i
            >, to your preferred external provider.
        </GAlert>
        <GAlert :show="!!existingEmail" variant="warning">
            Note: We found a Galaxy account matching the email of this identity, <i>{{ existingEmail }}</i
            >. The active account <i>{{ userEmail }}</i> has been linked to this external identity. If you wish to link
            this identity to a different account, you will need to disconnect it from this account first.
        </GAlert>
        <GAlert dismissible fade variant="warning" :show="errorMessage !== null" @dismissed="errorMessage = null">{{
            errorMessage
        }}</GAlert>
        <BreadcrumbHeading :items="breadcrumbItems" />
        <p>
            <span v-localize>
                Link another login to your Galaxy account, so you can log in with either one and reach the same
                histories, workflows and datasets.
            </span>
            <a v-localize href="https://galaxyproject.org/authnz/use/oidc/">Learn more</a>
        </p>
        <div v-if="loaded" class="external-id-list">
            <GCard
                v-for="provider in providers"
                :id="`external-id-${provider.idp}`"
                :key="provider.idp"
                :title="provider.name"
                :title-badges="provider.badges"
                :primary-actions="provider.actions">
                <template v-slot:title>
                    <Heading h2 bold inline size="sm">{{ provider.name }}</Heading>
                </template>
                <template v-slot:description>
                    <p v-for="item in provider.linked" :key="item.id" class="mb-1">
                        <span v-localize>Linked as</span> <b>{{ item.email }}</b>
                        <GButton
                            size="small"
                            outline
                            class="ml-2"
                            :aria-label="`${localize('Disconnect')} ${provider.name}: ${item.email}`"
                            @click="onDisconnect(item)">
                            {{ localize("Disconnect") }}
                        </GButton>
                    </p>
                    <p v-if="!provider.linked.length" v-localize class="mb-0 text-muted">Not linked</p>
                </template>
            </GCard>
            <ExternalLogin v-if="cilogonConfigured" class="mt-3" :exclude-idps="Object.keys(oidcIdps)" />
        </div>
    </section>
</template>

<script>
import { faLink } from "@fortawesome/free-solid-svg-icons";
import purify from "dompurify";

import { getGalaxyInstance } from "@/app";
import { useConfirmDialog } from "@/composables/confirmDialog";
import { Toast } from "@/composables/toast";
import localize from "@/utils/localization";
import { userLogout } from "@/utils/logout";
import { errorMessageAsString } from "@/utils/simple-error";
import { capitalizeFirstLetter } from "@/utils/strings";

import { getFilteredOIDCIdps, getNeedShowCilogonInstitutionList, submitOIDCLogon } from "./ExternalIDHelper";
import svc from "./service";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import GCard from "@/components/Common/GCard.vue";
import Heading from "@/components/Common/Heading.vue";
import ExternalLogin from "@/components/User/ExternalIdentities/ExternalLogin.vue";

export default {
    components: {
        BreadcrumbHeading,
        ExternalLogin,
        GAlert,
        GButton,
        GCard,
        Heading,
    },
    setup() {
        const { confirm } = useConfirmDialog();
        return {
            confirm,
        };
    },
    data() {
        const galaxy = getGalaxyInstance();
        return {
            items: [],
            showHelp: true,
            loading: false,
            loaded: false,
            doomedItem: null,
            errorMessage: null,
            linking: false,
            oidcConfig: galaxy.config.oidc || {},
            breadcrumbItems: [{ title: "User Preferences", to: "/user" }, { title: "Manage External Identities" }],
            userEmail: galaxy.user.get("email"),
        };
    },
    computed: {
        oidcIdps() {
            return getFilteredOIDCIdps(this.oidcConfig);
        },
        cilogonConfigured() {
            return getNeedShowCilogonInstitutionList(this.oidcConfig);
        },
        /** One entry per login provider: those configured here, then any other the user has linked. */
        providers() {
            const names = [...Object.keys(this.oidcIdps)];
            this.items.forEach((item) => {
                if (!names.includes(item.provider)) {
                    names.push(item.provider);
                }
            });
            return names.map((idp) => {
                const linked = this.items.filter((item) => item.provider === idp);
                const canLink = idp in this.oidcIdps;
                const name = this.providerName(idp);
                const link = {
                    id: `link-${idp}`,
                    label: "Link",
                    title: "Link a login from this provider to your Galaxy account",
                    icon: faLink,
                    disabled: this.linking,
                    handler: () => this.onLink(idp),
                };
                return {
                    idp,
                    name,
                    linked,
                    badges: linked.length
                        ? [{ id: `linked-${idp}`, label: "Linked", title: "Linked", variant: "success" }]
                        : [],
                    actions: canLink && !linked.length ? [link] : [],
                };
            });
        },
        connectExternal() {
            var urlParams = new URLSearchParams(window.location.search);
            return urlParams.has("connect_external") && urlParams.get("connect_external") == "true";
        },
        deleteButtonVariant() {
            return this.showDeleted ? "primary" : "secondary";
        },
        existingEmail() {
            var urlParams = new URLSearchParams(window.location.search);
            return urlParams.get("email_exists");
        },
        hasDoomed: {
            get() {
                return this.doomedItem !== null;
            },
            // This setter is here because vue-bootstrap modal
            // tries to set this property for unfathomable reasons
            set() {},
        },
    },
    watch: {
        showDeleted(deleted) {
            this.loadIdentities({ deleted });
        },
    },
    created() {
        this.loadIdentities();
    },
    mounted() {
        const params = new URLSearchParams(window.location.search);
        const notificationMessage = purify.sanitize(params.get("notification"));
        Toast.success(notificationMessage);
    },
    methods: {
        localize,
        providerName(idp) {
            const config = this.oidcIdps[idp] || {};
            const linked = this.items.find((item) => item.provider === idp);
            return capitalizeFirstLetter(config.label || config.custom_button_text || linked?.provider_label || idp);
        },
        async onLink(idp) {
            this.linking = true;
            try {
                const redirect = new URLSearchParams(window.location.search).get("redirect");
                const redirectUri = await submitOIDCLogon(idp, redirect);
                if (redirectUri) {
                    window.location.href = redirectUri;
                }
            } catch (e) {
                this.errorMessage = errorMessageAsString(e, "Unable to link this login.");
            } finally {
                this.linking = false;
            }
        },
        loadIdentities() {
            this.loading = true;
            svc.getIdentityProviders()
                .then((results) => {
                    this.items = results;
                    this.loaded = true;
                })
                .catch(this.setError("Unable to load connected external identities."))
                .finally(() => (this.loading = false));
        },
        async onDisconnect(doomed) {
            this.doomedItem = doomed;
            if (doomed.id) {
                if (this.items.length > 1) {
                    // User must confirm that they want to disconnect the identity
                    const confirmed = await this.confirm(
                        `Are you sure you want to disconnect the external identity '${doomed.email}'?`,
                        {
                            title: "Disconnect Identity?",
                            okText: "Disconnect",
                            okColor: "red",
                        },
                    );
                    if (confirmed) {
                        this.disconnectID();
                    } else {
                        this.doomedItem = null;
                    }
                } else {
                    // User is notified to reset password to use regular Galaxy login and avoid lockout
                    const confirmed = await this.confirm(
                        "This is your only defined external identity. If you delete this identity, you will be logged out. To log back in you will need to use a password associated with your account, or reconnect to this third party identity. If you don't know your Galaxy user password, you can reset it or contact an administrator for help.",
                        {
                            title: "Deleting last external identity",
                            okText: "Disconnect and Logout",
                            okColor: "red",
                        },
                    );
                    if (confirmed) {
                        this.disconnectAndReset();
                    } else {
                        this.doomedItem = null;
                    }
                    this.setError(
                        "Before disconnecting this identity, you need to set your account password, " +
                            "in order to avoid being locked out of your account.",
                    );
                }
            } else {
                this.setError(
                    "Before disconnecting this identity, you need to set your account password, " +
                        "in order to avoid being locked out of your account.",
                );
            }
        },
        disconnectID() {
            // Called when the modal is closed with an "OK"
            svc.disconnectIdentity(this.doomedItem)
                .then(() => {
                    this.removeItem(this.doomedItem);
                })
                .catch((error) => {
                    if (error.data) {
                        this.setError("Unable to disconnect external identity.");
                    } else {
                        this.removeItem(this.doomedItem);
                    }
                })
                .finally(() => {
                    this.removeItem(this.doomedItem);
                    this.doomedItem = null;
                });
        },
        disconnectAndReset() {
            // Disconnects the user's final ext id and logouts of current session
            this.disconnectID();
            userLogout();
        },
        removeItem(item) {
            this.items = this.items.filter((o) => o != item);
        },
        setError(msg) {
            return (err) => {
                this.errorMessage = msg;
                console.warn(err);
            };
        },
    },
};
</script>

<style lang="scss">
.external-id-list {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
}

// Transitions
.fade-enter-active,
.fade-leave-active {
    transition: opacity 0.5s;
}

.fade-enter-from,
.fade-leave-to {
    opacity: 0;
}
</style>
