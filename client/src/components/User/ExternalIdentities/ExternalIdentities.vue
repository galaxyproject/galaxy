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
        <div v-if="loaded">
            <Heading h2 size="md" class="mt-3">{{ localize("Linked logins") }}</Heading>
            <ul v-if="linkedLogins.length" class="external-id-rows list-unstyled">
                <li v-for="login in linkedLogins" :key="login.id" class="external-id-row">
                    <img
                        v-if="login.icon"
                        :src="login.icon"
                        :alt="login.name"
                        height="35"
                        @error="brokenIcons.push(login.provider)" />
                    <b v-else>{{ login.name }}</b>
                    <span class="external-id-email">{{ login.email }}</span>
                    <GButton
                        size="small"
                        outline
                        :aria-label="`${localize('Disconnect')} ${login.name}: ${login.email}`"
                        @click="onDisconnect(login.item)">
                        {{ localize("Disconnect") }}
                    </GButton>
                </li>
            </ul>
            <p v-else v-localize class="text-muted">No logins linked yet.</p>
            <template v-if="linkable.length || cilogonConfigured">
                <Heading h2 size="md" class="mt-4">{{ localize("Link another login") }}</Heading>
                <div class="external-id-buttons">
                    <GButton
                        v-for="provider in linkable"
                        :key="provider.idp"
                        :transparent="!!provider.icon"
                        :outline="!provider.icon"
                        :color="provider.icon ? undefined : 'blue'"
                        :class="{ 'p-0': provider.icon }"
                        :disabled="linking"
                        :aria-label="`${localize('Link')} ${provider.name}`"
                        @click="onLink(provider.idp)">
                        <img
                            v-if="provider.icon"
                            :src="provider.icon"
                            alt=""
                            height="35"
                            @error="brokenIcons.push(provider.idp)" />
                        <template v-else>{{ localize("Link") }} {{ provider.name }}</template>
                    </GButton>
                </div>
                <ExternalLogin v-if="cilogonConfigured" class="mt-3" :exclude-idps="Object.keys(oidcIdps)" />
            </template>
        </div>
    </section>
</template>

<script>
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
import Heading from "@/components/Common/Heading.vue";
import ExternalLogin from "@/components/User/ExternalIdentities/ExternalLogin.vue";

export default {
    components: {
        BreadcrumbHeading,
        ExternalLogin,
        GAlert,
        GButton,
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
            brokenIcons: [],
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
        /** The user's linked logins, each named and pictured as its provider. */
        linkedLogins() {
            return this.items.map((item) => ({
                id: item.id,
                item,
                provider: item.provider,
                email: item.email,
                name: this.providerName(item.provider),
                icon: this.providerIcon(item.provider),
            }));
        },
        /** Providers configured here that the user has not linked yet. */
        linkable() {
            const linked = new Set(this.items.map((item) => item.provider));
            return Object.keys(this.oidcIdps)
                .filter((idp) => !linked.has(idp))
                .map((idp) => ({ idp, name: this.providerName(idp), icon: this.providerIcon(idp) }));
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
        providerIcon(idp) {
            const icon = this.oidcIdps[idp]?.icon;
            return icon && !this.brokenIcons.includes(idp) ? icon : null;
        },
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
@import "@/style/scss/theme/blue.scss";

.external-id-rows {
    max-width: 40rem;
}

.external-id-row {
    display: flex;
    align-items: center;
    gap: 1rem;
    padding: 0.5rem 0;
    border-bottom: 1px solid $border-color;
}

.external-id-email {
    flex-grow: 1;
    min-width: 0;
    overflow-wrap: anywhere;
}

.external-id-buttons {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.75rem;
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
