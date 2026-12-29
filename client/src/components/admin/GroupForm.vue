<script setup lang="ts">
import "vue-multiselect/dist/vue-multiselect.min.css";

import { faSave } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { ref } from "vue";
import Multiselect from "vue-multiselect";
import { useRouter } from "vue-router";

import { GalaxyApi } from "@/api";
import { errorMessageAsString } from "@/utils/simple-error";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import FormInput from "@/components/Form/Elements/FormInput.vue";
import FormCard from "@/components/Form/FormCard.vue";
import FormElementLabel from "@/components/Form/FormElementLabel.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface UserOption {
    id: string;
    email: string;
}

interface RoleOption {
    id: string;
    name: string;
}

const props = defineProps<{
    groupId?: string;
}>();

const isEditMode = !!props.groupId;

const errorMessage = ref("");
const loading = ref(false);
// A form that failed to load must not be saved: it would replace the group's associations with nothing.
const loadFailed = ref(false);
const groupName = ref("");
const savedGroupName = ref("");
const selectedUsers = ref<UserOption[]>([]);
const selectedRoles = ref<RoleOption[]>([]);
const userOptions = ref<UserOption[]>([]);
const roleOptions = ref<RoleOption[]>([]);
const userSearch = ref("");
const roleSearch = ref("");
const autoCreateRole = ref(false);

const router = useRouter();

async function onUserSearch(searchValue: string) {
    userSearch.value = searchValue;
    if (searchValue.length < 3) {
        userOptions.value = [...selectedUsers.value];
        return;
    }
    const { data, error } = await GalaxyApi().GET("/api/users", {
        params: { query: { f_email: searchValue, limit: 50 } },
    });
    if (error) {
        errorMessage.value = errorMessageAsString(error);
        return;
    }
    const selectedIds = new Set(selectedUsers.value.map((u) => u.id));
    const filtered = data.filter((u) => u.email && !selectedIds.has(u.id)).map((u) => ({ id: u.id, email: u.email! }));
    userOptions.value = [...selectedUsers.value, ...filtered];
}

async function onRoleSearch(searchValue: string) {
    roleSearch.value = searchValue;
    if (searchValue.length < 3) {
        roleOptions.value = [...selectedRoles.value];
        return;
    }
    const { data, error } = await GalaxyApi().GET("/api/roles", {
        params: { query: { search: searchValue, limit: 50 } },
    });
    if (error) {
        errorMessage.value = errorMessageAsString(error);
        return;
    }
    const selectedIds = new Set(selectedRoles.value.map((r) => r.id));
    const filtered = data.filter((r) => !selectedIds.has(r.id)).map((r) => ({ id: r.id, name: r.name }));
    roleOptions.value = [...selectedRoles.value, ...filtered];
}

async function loadGroupData() {
    if (!props.groupId) {
        return;
    }
    loading.value = true;
    try {
        const { data: group, error: groupError } = await GalaxyApi().GET("/api/groups/{group_id}", {
            params: { path: { group_id: props.groupId } },
        });
        if (groupError) {
            errorMessage.value = errorMessageAsString(groupError);
            loadFailed.value = true;
            loading.value = false;
            return;
        }
        groupName.value = savedGroupName.value = group.name;

        const { data: users, error: usersError } = await GalaxyApi().GET("/api/groups/{group_id}/users", {
            params: { path: { group_id: props.groupId } },
        });
        if (usersError) {
            errorMessage.value = errorMessageAsString(usersError);
            loadFailed.value = true;
            loading.value = false;
            return;
        }
        selectedUsers.value = users.map((u) => ({
            id: u.id,
            email: u.email,
        }));
        userOptions.value = [...selectedUsers.value];

        const { data: roles, error: rolesError } = await GalaxyApi().GET("/api/groups/{group_id}/roles", {
            params: { path: { group_id: props.groupId } },
        });
        if (rolesError) {
            errorMessage.value = errorMessageAsString(rolesError);
            loadFailed.value = true;
            loading.value = false;
            return;
        }
        selectedRoles.value = roles.map((r) => ({
            id: r.id,
            name: r.name,
        }));
        roleOptions.value = [...selectedRoles.value];
    } catch (e) {
        errorMessage.value = errorMessageAsString(e);
        loadFailed.value = true;
    }
    loading.value = false;
}

async function onSubmit() {
    const userIds = selectedUsers.value.map((u) => u.id);
    const roleIds = selectedRoles.value.map((r) => r.id);

    if (!groupName.value) {
        errorMessage.value = "Please enter a group name.";
        return;
    }
    if (isEditMode) {
        const { error } = await GalaxyApi().PUT("/api/groups/{group_id}", {
            params: { path: { group_id: props.groupId! } },
            body: {
                name: groupName.value,
                user_ids: userIds,
                role_ids: roleIds,
            },
        });
        if (error) {
            errorMessage.value = errorMessageAsString(error);
            return;
        }
    } else {
        const { error } = await GalaxyApi().POST("/api/groups", {
            body: {
                name: groupName.value,
                user_ids: userIds,
                role_ids: roleIds,
                auto_create_role: autoCreateRole.value,
            },
        });
        if (error) {
            errorMessage.value = errorMessageAsString(error);
            return;
        }
    }
    router.push("/admin/groups");
}

loadGroupData();
</script>

<template>
    <div>
        <LoadingSpan v-if="loading" />
        <div v-else>
            <GAlert v-if="errorMessage" variant="danger" show>{{ errorMessage }}</GAlert>
            <template v-if="!loadFailed">
                <FormCard :title="isEditMode ? `Group '${savedGroupName}'` : 'Create a new Group'" icon="fa-users">
                    <template v-slot:body>
                        <FormElementLabel
                            title="Name"
                            label-for="admin-group-name-input"
                            :required="true"
                            :condition="!!groupName">
                            <FormInput id="admin-group-name-input" v-model="groupName" />
                        </FormElementLabel>

                        <FormElementLabel title="Users" label-for="admin-group-users-select">
                            <Multiselect
                                id="admin-group-users-select"
                                v-model="selectedUsers"
                                :options="userOptions"
                                :clear-on-select="true"
                                :multiple="true"
                                :internal-search="false"
                                :max-height="300"
                                label="email"
                                track-by="id"
                                placeholder="Search users by email..."
                                @search-change="onUserSearch">
                                <template v-slot:noResult>
                                    <div v-if="userSearch.length < 3">Enter at least 3 characters to search</div>
                                    <div v-else>No users found</div>
                                </template>
                                <template v-slot:noOptions>
                                    <div>Enter at least 3 characters to search</div>
                                </template>
                            </Multiselect>
                        </FormElementLabel>

                        <FormElementLabel title="Roles" label-for="admin-group-roles-select">
                            <Multiselect
                                id="admin-group-roles-select"
                                v-model="selectedRoles"
                                :options="roleOptions"
                                :clear-on-select="true"
                                :multiple="true"
                                :internal-search="false"
                                :max-height="300"
                                label="name"
                                track-by="id"
                                placeholder="Search roles by name..."
                                @search-change="onRoleSearch">
                                <template v-slot:noResult>
                                    <div v-if="roleSearch.length < 3">Enter at least 3 characters to search</div>
                                    <div v-else>No roles found</div>
                                </template>
                                <template v-slot:noOptions>
                                    <div>Enter at least 3 characters to search</div>
                                </template>
                            </Multiselect>
                        </FormElementLabel>

                        <FormElementLabel v-if="!isEditMode" title="Auto-create role">
                            <GCheckbox v-model="autoCreateRole">
                                Create a new role with the same name as this group
                            </GCheckbox>
                        </FormElementLabel>
                    </template>
                </FormCard>
                <GButton id="admin-group-submit" class="my-2" color="blue" @click="onSubmit">
                    <FontAwesomeIcon :icon="faSave" class="mr-1" />
                    <span v-localize>{{ isEditMode ? "Save" : "Create" }}</span>
                </GButton>
            </template>
        </div>
    </div>
</template>
