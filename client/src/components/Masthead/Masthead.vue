<script setup>
import { faConnectdevelop } from "@fortawesome/free-brands-svg-icons";
import { faQuestion, faSearch, faSignOutAlt, faSpinner, faUser } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BNavbar, BNavbarBrand, BNavbarNav } from "bootstrap-vue";
import { faGear } from "font-awesome-6";
import { storeToRefs } from "pinia";
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import {
    isOnlyOneOIDCProviderConfigured,
    redirectToSingleProvider,
} from "@/components/User/ExternalIdentities/ExternalIDHelper";
import { useConfig } from "@/composables/config";
import { useCommandPalette } from "@/composables/useCommandPalette";
import { useRegistrationTarget } from "@/composables/useRegistrationTarget";
import { useEventStore } from "@/stores/eventStore";
import { useUserStore } from "@/stores/userStore";
import { localize } from "@/utils/localization";
import { userLogout } from "@/utils/logout";
import { withPrefix } from "@/utils/redirect";

import { loadMastheadWebhooks } from "./_webhooks";

import MastheadDropdown from "./MastheadDropdown.vue";
import MastheadItem from "./MastheadItem.vue";
import QuotaMeter from "./QuotaMeter.vue";

const { isAnonymous, currentUser } = storeToRefs(useUserStore());

const router = useRouter();
const { config, isConfigLoaded } = useConfig();

const subdomainSwitcherMenu = computed(() => {
    const currentOrigin = window.location.origin;
    return (config.value.subdomain_switcher ?? [])
        .filter((site) => {
            if (typeof site?.label !== "string" || !site.label.trim()) {
                return false;
            }
            try {
                const { protocol, origin } = new URL(site.url);
                return (protocol === "http:" || protocol === "https:") && origin !== currentOrigin;
            } catch {
                return false;
            }
        })
        .map((site) => ({
            title: site.label,
            href: site.url,
        }));
});

const { openPalette, paletteEnabled } = useCommandPalette();
const eventStore = useEventStore();
const shortcutLabel = computed(() => (eventStore.isMac ? "⌘K" : "Ctrl+K"));
const searchPlaceholder = localize("Search Galaxy");

const { registrationTarget } = useRegistrationTarget();

async function performLogin() {
    const oIDCIdps = isConfigLoaded.value ? config.value.oidc : {};
    if (config.value.disable_local_accounts && isOnlyOneOIDCProviderConfigured(oIDCIdps)) {
        const redirectUri = await redirectToSingleProvider(oIDCIdps);
        window.location = redirectUri;
    } else {
        openUrl("/login/start");
    }
}

function performRegistration() {
    const { external, url } = registrationTarget.value;
    if (external) {
        window.location = url;
    } else {
        openUrl(url);
    }
}

const props = defineProps({
    brand: {
        type: String,
        default: null,
    },
    logoUrl: {
        type: String,
        default: null,
    },
    logoSrc: {
        type: String,
        default: null,
    },
    logoSrcSecondary: {
        type: String,
        default: null,
    },
    windowTab: {
        type: Object,
        default: null,
    },
});

const extensionTabs = ref([]);
const windowToggle = ref(false);

function openUrl(url, target = null) {
    if (!target) {
        router.push(url);
    } else {
        url = withPrefix(url);
        if (target == "_blank") {
            window.open(url);
        } else {
            window.location = url;
        }
    }
}

function extensionTabClick(tab) {
    if (tab.url) {
        openUrl(tab.url, tab.target);
    } else if (typeof tab.onclick === "function") {
        tab.onclick();
    }
}

function onWindowToggle() {
    windowToggle.value = !windowToggle.value;
    props.windowTab.onclick();
}

onMounted(() => {
    loadMastheadWebhooks(extensionTabs.value);
});
</script>

<template>
    <BNavbar id="masthead" type="dark" role="navigation" aria-label="Main" class="justify-content-between">
        <BNavbarNav>
            <BNavbarBrand
                id="analysis"
                v-g-tooltip.hover
                class="ml-2 mr-2 p-0"
                title="Home"
                aria-label="homepage"
                :href="withPrefix(logoUrl)">
                <img alt="logo" :src="withPrefix(logoSrc)" />
                <img v-if="logoSrcSecondary" alt="logo" :src="withPrefix(logoSrcSecondary)" />
            </BNavbarBrand>
            <span v-if="brand" class="navbar-text py-0 px-2">
                {{ brand }}
            </span>
        </BNavbarNav>
        <BNavbarNav v-if="isConfigLoaded" class="mr-1">
            <MastheadItem
                v-if="windowTab"
                :id="windowTab.id"
                class="masthead-wide-only"
                :icon="windowTab.icon"
                :toggle="windowToggle"
                :tooltip="windowTab.tooltip"
                @click="onWindowToggle" />
            <MastheadItem
                v-for="(tab, idx) in extensionTabs"
                v-show="tab.hidden !== true"
                :id="tab.id"
                :key="`extension-tab-${idx}`"
                :title="tab.title"
                :icon="tab.icon"
                :url="tab.url"
                :tooltip="tab.tooltip"
                :target="tab.target"
                @click="extensionTabClick(tab)" />
            <MastheadDropdown
                v-if="subdomainSwitcherMenu.length"
                id="subdomain_switcher"
                :icon="faConnectdevelop"
                tooltip="Switch sites"
                :menu="subdomainSwitcherMenu" />
            <li v-if="paletteEnabled" class="nav-item masthead-search">
                <button
                    class="masthead-search-button"
                    type="button"
                    data-description="masthead search button"
                    :title="`${searchPlaceholder} (${shortcutLabel})`"
                    @click="openPalette()">
                    <FontAwesomeIcon :icon="faSearch" />
                    <span class="search-placeholder">{{ searchPlaceholder }}</span>
                    <kbd>{{ shortcutLabel }}</kbd>
                </button>
            </li>
            <MastheadItem
                id="help"
                :icon="faQuestion"
                url="/about"
                tooltip="Support, Contact, and Community"
                @click="openUrl('/about')" />
            <QuotaMeter />
            <MastheadItem
                v-if="isAnonymous"
                id="user"
                class="loggedout-only"
                data-description="login masthead button"
                title="Login"
                @click="performLogin()" />
            <MastheadItem
                v-if="isAnonymous && registrationTarget"
                id="user-register"
                class="loggedout-only"
                data-description="register masthead button"
                title="Register"
                @click="performRegistration()" />
            <MastheadDropdown
                v-if="currentUser && !isAnonymous && !config.single_user"
                id="user"
                class="loggedin-only"
                :icon="faUser"
                :title="currentUser.username"
                tooltip="User Preferences"
                :menu="[
                    {
                        title: 'Preferences',
                        icon: faGear,
                        handler: () => openUrl('/user'),
                    },
                    {
                        title: 'Sign Out',
                        icon: faSignOutAlt,
                        handler: () => userLogout(),
                    },
                ]" />
            <MastheadDropdown
                v-if="currentUser && !isAnonymous && config.single_user"
                id="user"
                class="loggedin-only"
                :icon="faUser"
                :title="currentUser.username"
                tooltip="User Preferences"
                :menu="[
                    {
                        title: 'Preferences',
                        icon: faGear,
                        handler: () => openUrl('/user'),
                    },
                ]" />
        </BNavbarNav>
        <FontAwesomeIcon v-else :icon="faSpinner" class="fa-spin mr-2 text-light" />
    </BNavbar>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

#masthead {
    padding: 0;
    margin-bottom: 0;
    background: var(--masthead-color);
    height: var(--masthead-height);
    &:deep(.navbar-nav) {
        height: var(--masthead-height);
        & > li {
            // This allows the background color to fill the full height of the
            // masthead, while still keeping the contents centered (using flex)
            min-height: 100%;
            display: flex;
            align-items: center;
            background: var(--masthead-link-color);
            &:hover {
                background: var(--masthead-link-hover);
            }
            &.show,
            &.active {
                background: var(--masthead-link-active);
                .nav-link {
                    color: var(--masthead-text-active);
                }
            }
            .nav-link {
                position: relative;
                cursor: pointer;
                text-decoration: none;
                color: var(--masthead-text-color);
                margin-right: 0.25rem;
                margin-left: 0.25rem;
                &:hover {
                    color: var(--masthead-text-hover);
                }
                &.nav-icon {
                    font-size: 1.2em;
                    .nav-note {
                        position: absolute;
                        left: 1.6rem;
                        top: 1.6rem;
                        font-size: 0.6rem;
                        font-weight: bold;
                    }
                }
                &.toggle {
                    color: var(--masthead-text-hover);
                }
            }
        }
    }
    .navbar-brand {
        cursor: pointer;
        line-height: var(--masthead-height);
        img {
            filter: $text-shadow;
            display: inline;
            border: none;
            height: var(--masthead-logo-height);
            padding: inherit;
        }
    }
    .navbar-text {
        filter: $text-shadow;
        font-weight: bold;
        font-family: Verdana, sans-serif;
        font-size: 1rem;
        line-height: var(--masthead-height);
        color: var(--masthead-text-color);
    }

    .masthead-search {
        .masthead-search-button {
            display: flex;
            align-items: center;
            // the minimum touch target, which the icon alone does not reach on a compact viewport
            min-height: 24px;
            gap: var(--spacing-1);
            margin: 0 var(--spacing-1);
            padding: var(--spacing-1) var(--spacing-2);
            background: transparent;
            border: 1px solid rgba(255, 255, 255, 0.3);
            border-radius: var(--spacing-1);
            color: var(--masthead-text-color);
            cursor: pointer;

            .search-placeholder {
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
                max-width: 12rem;
                opacity: 0.85;
            }

            kbd {
                background: rgba(0, 0, 0, 0.25);
                border-radius: 3px;
                padding: 0 var(--spacing-1);
                font-size: var(--font-size-small);
                color: inherit;
            }

            &:hover {
                color: var(--masthead-text-hover);
                border-color: currentColor;
            }

            // the narrower the masthead, the more the button degrades to its icon
            @media (max-width: 60rem) {
                .search-placeholder {
                    display: none;
                }
            }

            @media (max-width: 48rem) {
                kbd {
                    display: none;
                }
            }
        }
    }

    // Phones: drop what needs a wide screen (the window manager) and keep the user menu to its icon,
    // so that the whole masthead stays within reach.
    @include compact-viewport {
        .masthead-wide-only {
            display: none !important;
        }

        &:deep(#user .text-short-component) {
            display: none;
        }

        &:deep(.navbar-nav > li .nav-link) {
            padding-right: 0.25rem;
            padding-left: 0.25rem;
        }

        // However many items a server adds, the user menu has to stay on screen: the logo gives way.
        &:deep(.navbar-nav:first-child) {
            flex: 0 1 auto;
            min-width: 4rem;
            overflow: hidden;
        }

        &:deep(.navbar-nav:last-child) {
            flex: none;
        }

        .navbar-brand {
            display: flex;
            flex: 0 1 auto;
            align-items: center;
            min-width: 0;

            img {
                flex: 0 1 auto;
                min-width: 0;
                object-fit: contain;
                object-position: left center;
            }
        }

        .navbar-text {
            display: none;
        }
    }
}
</style>
