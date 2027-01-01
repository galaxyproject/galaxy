<template>
    <div>
        <GAlert v-if="message" :variant="statusVariant">{{ message }}</GAlert>
        <GAlert v-if="viewOnly" variant="dark">Not implemented</GAlert>
        <GAlert v-else-if="loading" variant="info">Waiting for data</GAlert>
        <div v-else-if="dataManagers && !dataManagers.length">
            <GAlert variant="primary">
                <span class="alert-heading h-sm">None installed</span>
                You do not currently have any Data Managers installed.
            </GAlert>
        </div>
        <div v-else-if="dataManagers && dataTables">
            <BContainer fluid>
                <BRow>
                    <BCol md="6">
                        <BFormGroup description="Search for strings or regular expressions">
                            <BInputGroup>
                                <BFormInput v-model="filter" placeholder="Type to Search" @keyup.esc="filter = ''" />
                                <BInputGroupAppend>
                                    <GButton :disabled="!filter" @click="filter = ''">Clear (esc)</GButton>
                                </BInputGroupAppend>
                            </BInputGroup>
                        </BFormGroup>
                    </BCol>
                </BRow>
            </BContainer>
            <BCardGroup columns>
                <BCard id="data-managers-card" no-body header="Installed Data Managers">
                    <BListGroup flush>
                        <BListGroupItem v-for="(dataManager, index) in dataManagersFiltered" :key="index">
                            <GButtonGroup vertical>
                                <GButton
                                    :id="kebabCase(dataManager['name'])"
                                    :href="dataManager['toolUrl']"
                                    target="_blank"
                                    color="blue">
                                    <div>{{ dataManager["name"] }}</div>
                                    <div v-if="dataManager['description']">
                                        <i>{{ dataManager["description"] }}</i>
                                    </div>
                                </GButton>
                                <GButton
                                    :id="kebabCase(dataManager['name']) + '-jobs'"
                                    :to="{
                                        name: 'DataManagerJobs',
                                        params: { id: encodeURIComponent(dataManager['id']) },
                                    }">
                                    Jobs
                                </GButton>
                            </GButtonGroup>
                        </BListGroupItem>
                    </BListGroup>
                </BCard>
                <BCard no-body header="Tool Data Tables">
                    <BListGroup flush>
                        <BListGroupItem
                            v-for="(dataTable, index) in dataTablesFiltered"
                            :id="kebabCase(dataTable['name']) + '-table'"
                            :key="index"
                            :to="{ name: 'DataManagerTable', params: { name: dataTable['name'] } }"
                            :variant="dataTable['managed'] === true ? 'primary' : 'link'">
                            {{ dataTable["name"] }}
                            <GBadge v-if="dataTable['managed'] === true" pill variant="primary"
                                ><span class="fa fa-exchange"
                            /></GBadge>
                        </BListGroupItem>
                    </BListGroup>
                </BCard>
            </BCardGroup>
        </div>
    </div>
</template>

<script>
import axios from "axios";
import {
    BCard,
    BCardGroup,
    BCol,
    BContainer,
    BFormGroup,
    BFormInput,
    BInputGroup,
    BInputGroupAppend,
    BListGroup,
    BListGroupItem,
    BRow,
} from "bootstrap-vue";
import { debounce } from "lodash";

import { getAppRoot } from "@/onload/loadConfig";
import { alertVariant } from "@/utils/alertVariant";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";

export default {
    components: {
        BCard,
        BCardGroup,
        BCol,
        BContainer,
        BFormGroup,
        BFormInput,
        BInputGroup,
        BInputGroupAppend,
        BListGroup,
        BListGroupItem,
        BRow,
        GAlert,
        GBadge,
        GButton,
        GButtonGroup,
    },
    beforeRouteEnter(to, from, next) {
        console.log("beforeRouteEnter");
        next((vm) => vm.debouncedLoad());
    },
    props: {
        debouncePeriod: { type: Number, required: false, default: 100 },
    },
    data() {
        return {
            dataManagers: [],
            dataTables: [],
            filter: "",
            viewOnly: false,
            message: "",
            status: "",
            loading: false,
        };
    },
    computed: {
        statusVariant() {
            return alertVariant(this.status);
        },
        dataManagersFiltered() {
            return this.dataManagers.filter((d) => d["name"].match(new RegExp(this.filter, "i")));
        },
        dataTablesFiltered() {
            return this.dataTables.filter((d) => d["name"].match(new RegExp(this.filter, "i")));
        },
    },
    created() {
        console.log("created");
        this.debouncedLoad = debounce(this.load, this.debouncePeriod);
        this.debouncedLoad();
    },
    methods: {
        kebabCase(s) {
            return s.toLowerCase().replace(/ /g, "-");
        },
        load() {
            this.loading = true;
            axios
                .get(`${getAppRoot()}data_manager/data_managers_list`)
                .then((response) => {
                    console.log("response", response);
                    this.dataManagers = response.data.dataManagers;
                    this.dataTables = response.data.dataTables;
                    this.viewOnly = response.data.viewOnly;
                    this.message = response.data.message;
                    this.status = response.data.status;
                })
                .catch((error) => {
                    console.error(error);
                })
                .finally(() => {
                    this.loading = false;
                });
        },
    },
};
</script>
