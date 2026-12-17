# Crypt4GH-encrypted datasets

Galaxy can store and compute on datasets encrypted with
[Crypt4GH](https://crypt4gh.readthedocs.io/), the GA4GH file encryption standard
for sensitive genomic data. Encrypted datasets stay encrypted at rest. They are
decrypted on the compute host only for the duration of a job that the dataset's
owner authorized, and the job's outputs are encrypted again for that user before
Galaxy stores them.

The feature is disabled by default. It relies on the external
[crypt4gh-recryptor-service](https://github.com/elixir-europe/crypt4gh-recryptor-service),
which runs in two modes:

- **User service** (`crypt4gh-recryptor-service user`): runs on each user's own
  machine and holds that user's Crypt4GH private key. The user's browser talks
  to it directly. Galaxy never sees the user's private key.
- **Compute service** (`crypt4gh-recryptor-service compute`): one instance per
  Galaxy server, run by the Galaxy administrator. It holds short-lived compute
  keypairs and re-encrypts dataset headers between users, compute keypairs and
  individual jobs. It only ever receives Crypt4GH headers, never file content.

## How it works

1. **Upload.** A user uploads a Crypt4GH file. Galaxy detects the Crypt4GH magic
   bytes and assigns a wrapper datatype named after the inner format, for example
   `fastqsanger.c4gh`, or `c4gh` when the inner format is unknown. Users can change
   it to another wrapper datatype, for example to name the inner format, but not to
   a plain datatype, nor give plain datasets a wrapper datatype, also when
   uploading them. The dataset's
   Crypt4GH header, which only the user's private key can open, is stored in the
   dataset's metadata.
2. **Authorization.** The user clicks the key icon of the expanded dataset in their
   history. The browser sends the dataset header to the user service on the
   user's machine. The user service fetches a compute public key from the compute
   service, re-encrypts the header to it with the user's private key, and returns
   the result. The browser submits it to Galaxy
   (`PUT /api/datasets/{id}/protection`), which stores it as a _grant_ for this
   user and this dataset.
3. **Job dispatch.** When a job reads an encrypted dataset as its inner format,
   Galaxy checks that the job's user holds a grant for it that won't expire
   during the job, and that the job's destination can run the job securely (see
   [Job destinations](#job-destinations)). It then writes a protection plan into
   the job's `configs` directory, with permissions restricted to its owner. Jobs that
   fail these checks are failed with an explanation, and nothing is sent to the
   compute service.
4. **Decryption.** Before the tool runs, a command prepended to the job script
   (`galaxy-protected-stage stage-in`) runs on the compute host, outside any tool
   container. It generates a per-job key in memory, asks the compute service to
   re-encrypt each input header to that key, and decrypts the inputs into
   `<job directory>/_protected/inputs/`, with a `umask` of `077`. Metadata files
   of the inner format, such as BAM indexes, are decrypted with the input when it
   has them (see below), and otherwise created there from the decrypted input. It
   then moves the protection plan, which holds the compute headers, from `configs`,
   which tools read, into `_protected`, where the steps after the tool read it (see
   [Deployment requirements](#deployment-requirements) for the containers). The tool's
   command line points at these plaintext copies. If this step fails, the tool
   does not run and the job fails with "Galaxy failed to prepare this job, so
   the tool was not run".
5. **Tool.** The tool reads the plaintext inputs. In a container, Galaxy mounts
   `<job directory>/_protected/inputs/` read-only for protected jobs. The
   decrypted inputs are removed as soon as the tool exits.
6. **Output encryption.** While collecting outputs, Galaxy's metadata step
   encrypts every output in place to the compute key, asks the compute service to
   re-encrypt its header to the user's key, and gives it the wrapper datatype of
   its format. This covers declared outputs, `from_work_dir` outputs, discovered
   datasets, collection elements and extra files of composite outputs. Metadata
   files of the output's format, such as BAM indexes, are created from the
   plaintext first and encrypted the same way. All files of an output are
   encrypted with the same session key, so they share one header, which the
   compute service re-encrypts once per output. Galaxy then
   checks, on the compute host, that every output starts with a Crypt4GH header,
   and records the result in the job's metadata directory.
7. **Verification.** When the job finishes, Galaxy checks that every output it
   knows about was encrypted. It re-reads each output's header from the object
   store and compares its digest; from cloud object stores it reads only the
   header, from the store rather than Galaxy's cache, which outputs written by
   remote jobs leave out of date. Outputs that can't be verified are
   purged and the job fails. Outputs that pass get grants for the job's user, so
   they can be used by further jobs and workflow steps without authorizing them
   again.
8. **Cleanup.** The `_protected` directory is removed by the job script once
   outputs are collected. Galaxy also removes the whole job directory of every job
   that decrypted data, whatever the destination's `cleanup_job` setting is, which
   covers jobs that were killed or cancelled.

Users can download outputs and decrypt them with their own Crypt4GH private key.

### Authorization is per user

Sharing an encrypted dataset, publishing its history, or copying it into another
user's history, a data library or an exported archive shares its ciphertext, but
never the ability to compute on it. Grants are stored separately from datasets,
are never serialized by the API, and are not copied with datasets. Another user
can only compute on a shared encrypted dataset after authorizing it through their
own user service, which only works if their own private key can open the dataset
(the file was encrypted for several recipients).

Galaxy can't check that a submitted grant actually opens the dataset: that would
require Galaxy to decrypt the header. An invalid grant only causes its submitter's
own jobs to fail.

Data libraries can hold encrypted datasets, and users import them into a history and authorize them from it. A grant covers
every copy of the dataset its user can access, the library dataset included.

## What is and isn't protected

At rest, in Galaxy's object stores, encrypted datasets and the outputs of jobs
using them are always Crypt4GH ciphertext. Plaintext exists only on the compute
host, while a job runs: in `_protected`, and in whatever files the tool writes in
its working directory. Galaxy never holds users' private keys.

The compute host necessarily sees plaintext, and Galaxy's own code running there
decrypts and encrypts the data. The following are **outside** the protection:

- **Tools.** A tool can write the plaintext anywhere it can reach, including the
  network. Only make vetted tools available on destinations running protected
  jobs, and block network egress from jobs. Galaxy only refuses tools it gives
  the user's file sources to, such as the remote export tool.
- **Output names and collection element identifiers.** They are stored in the
  database in clear. Tools set them through `galaxy.json` or the names of the
  files they write, which can come from the data, for example sample names read
  from the input. Consider this when vetting tools. Info and metadata provided by
  tools are ignored for encrypted outputs, like their stdout and stderr.
- **Integrity of the stored files.** Crypt4GH keeps the data confidential, but
  doesn't bind an encrypted file to a dataset. Someone who can write to the object
  store can swap the files of one dataset, or whole files between datasets of the
  same user, without breaking decryption, just as they can alter unencrypted
  datasets. Rely on dataset hashes or the object store for integrity.
- **Administrators of the compute hosts**, and anyone else with access to the job
  directories while jobs run.
- **A shared filesystem.** When the compute hosts share the job directories with
  the Galaxy server, anyone with access to the Galaxy host can read the plaintext
  of running jobs. Such a deployment is a single trust domain.
- **Direct calls to the compute service.** The compute service authenticates the
  callers of its re-encryption routes by a client certificate, not by job or
  user. A process holding that certificate's key and a header encrypted to a
  compute key, on a host allowed to reach these routes, can re-encrypt the header
  to a key of its choice. With the encrypted dataset, that's the plaintext of the
  whole dataset, until the compute keypair expires. Restrict which hosts can reach these
  routes (see [Compute service](#compute-service)), and protect what lets a process
  use them (see [What deployers must protect](#what-deployers-must-protect)).

## What deployers must protect

Once Galaxy hands a protected job to the compute hosts, protecting its files, the
credentials of the job script and the hosts themselves is the responsibility of
whoever runs the compute hosts. Galaxy reduces the exposure, by keeping the
protection plan out of the tool's reach and removing the job directory, but can't
enforce it. On the compute hosts, protect:

- **The protection plans**, with the compute headers of the inputs: in the job
  directory's `configs/` until the inputs are decrypted, then in `_protected/`,
  and in the job script's backup of `configs/`, `_configs/`. The job's report on
  its outputs, `metadata/outputs_populated/protection.json`, holds their compute
  headers. A compute header, with the encrypted dataset and a call to the compute
  service, gives the plaintext of the whole dataset until its compute keypair
  expires, also after the job.
- **The decrypted data**: `_protected/inputs/`, what the tool writes in the job
  directory, and files tools write elsewhere, such as in `$TMPDIR`.
- **The client key for the compute service** (`crypt4gh_recryptor_client_key`).
  Mutual TLS authenticates whoever holds the key, not Galaxy's code: anything that
  can read it can call `/recrypt_header_to_job_key`. Make it readable only by the
  system users running the jobs, never mount it into tool containers, and run
  every job on hosts holding it in a container, not only protected ones. The key
  outlives any job: rotate it, and revoke its certificate when a compute host may
  be compromised.
- **`/recrypt_header_to_job_key`**, which re-encrypts any compute header to a key
  of the caller's choice. Only the compute hosts must reach it, see
  [Compute service](#compute-service). `/recrypt_header_to_user_key` only
  re-encrypts to the key of the user who authorized the dataset.

Removing the job directory is best effort: plans and plaintext a crashed job left
behind are the compute deployer's to protect and remove, see
[Plaintext left behind](#plaintext-left-behind).

### Hardening the compute hosts

The security considerations of the
[Crypt4GH specification](https://samtools.github.io/hts-specs/crypt4gh.pdf) list
precautions for hosts that process decrypted data. For protected jobs:

- **Use dedicated hosts.** Run protected jobs on compute hosts used only for
  them, not shared with interactive users or unrelated services, and keep their
  software up to date.
- **Disable swap, or encrypt it** with a key generated at boot. The decrypted
  data, and the job key and session keys in the memory of the job script, can
  otherwise be written to swap. This also applies to job directories on tmpfs,
  whose pages can be swapped out. Galaxy's code can't lock keys in memory or
  reliably erase them.
- **Restrict debugging interfaces.** A process that can trace the job script or
  the tool reads their keys and plaintext. Tools in containers can't trace
  processes outside them; on the host, restrict `ptrace` to administrators, for
  example with `kernel.yama.ptrace_scope = 2`.
- **Keep decrypted files off persistent disks.** The specification asks for
  intermediate files to be encrypted, but tools read plaintext files: the
  decrypted inputs are written to `_protected/inputs/` and tools write plaintext
  in the job directory. Memory-backed or encrypted scratch storage, see
  [Plaintext left behind](#plaintext-left-behind), keeps them off persistent disks.
- **Block network egress** from jobs, see
  [Deployment requirements](#deployment-requirements).

## Deployment requirements

Protected jobs are only supported, and security issues in them only fixed, on
[Pulsar](#pulsar) destinations running tools in containers (Docker or
Singularity). Other destinations can run protected jobs when they meet the
requirements below, for example for development or evaluation, but aren't
covered by that support.

- **Job isolation.** Jobs must not be able to read each other's job directories,
  including the protection plans and decrypted inputs in them: run jobs as the real
  user, in containers, or on Pulsar. The job files are only readable by their owner,
  which doesn't separate jobs running as the same system user. When the compute
  hosts hold a client key for the compute service, tools must run in containers
  anyway, see [What deployers must protect](#what-deployers-must-protect).
- **No network egress** from jobs, and a vetted set of tools on the destinations
  that run protected jobs. Use [TPV](https://total-perspective-vortex.readthedocs.io/)
  or tool destination rules to route jobs reading encrypted datasets to them.
- **The compute service** must be reachable from the compute hosts, and its
  `/get_compute_key_info` route from the users' machines. See
  [Compute service](#compute-service).
- **Job destinations** need extended metadata and outputs written to the job
  directory. See [Job destinations](#job-destinations).
- **Containers.** Custom `docker_volumes` or `singularity_volumes` must still
  include `$defaults`, which mounts the decrypted inputs of protected jobs. On
  destinations other than Pulsar, `$defaults` also mounts the Galaxy root
  directory, the directories of disk object stores and, unless the destination
  sets `tmp_dir`, the host's `$TMPDIR`: keep `job_working_directory` outside all
  of them (by default it is under the Galaxy root, in `database/jobs_directory`),
  or tools can read the job directories, including the protection plans with their
  compute headers and the files of other jobs.
- **The `crypt4gh` Python package** must be installed wherever jobs run. See
  [Installation](#installation).
- **Hardened compute hosts** are recommended: dedicated hosts, swap disabled or
  encrypted, and decrypted files kept off persistent disks. See
  [Hardening the compute hosts](#hardening-the-compute-hosts).
- **A private object store** for encrypted data is recommended. It is not
  required for confidentiality, but it limits who can read even the ciphertext.

### Pulsar

The supported topology is [Pulsar](https://pulsar.readthedocs.io/), running
tools in containers, without a shared filesystem, so that the Galaxy server
never has access to plaintext. Inputs are staged to the Pulsar host encrypted,
decrypted there, and outputs are encrypted there before they are stored. Pulsar
destinations running protected jobs need, in addition to the requirements below:

- `remote_metadata: true`, so outputs are encrypted on the Pulsar host. With
  `metadata_strategy: extended`, the Pulsar host then writes outputs directly to
  Galaxy's object store, which must be reachable from it.
- No legacy Pulsar runners (`PulsarLegacyJobRunner`) or legacy settings such as
  `rewrite_parameters: false`, `outputs_to_working_directory: true` or the `none`
  file action for outputs.
- No remote tool evaluation (`tool_evaluation_strategy: remote`): on Pulsar the
  tool runs right after being evaluated, its inputs couldn't be decrypted in
  between.
- `crypt4gh` installed on the Pulsar host (see [Installation](#installation)), and
  the compute service reachable from it.

Galaxy always asks Pulsar to remove the remote job directory of protected jobs.
Protected jobs have been tested with Pulsar's embedded and message queue runners;
validate them on your own Pulsar hosts before production use.

When the compute hosts share the job directory with the Galaxy server instead,
keep in mind that such a deployment is a single trust domain.

## Installation

The `crypt4gh` Python package is needed by the job script and the metadata step
on the compute hosts. It is not available for Python 3.15 yet (no wheels, and its
source distribution does not build), so use Python 3.14 or older for Galaxy and
for jobs.

- When jobs run with Galaxy's own virtualenv, `crypt4gh` is installed as a
  conditional dependency once `crypt4gh_enabled` is set (by `run.sh`, or
  `./scripts/common_startup.sh`).
- When compute hosts install the `galaxy-job-execution` package instead, install
  it with the `crypt4gh` extra: `pip install 'galaxy-job-execution[crypt4gh]'`.
- With [containerized metadata](containerized_metadata.md), the metadata image
  must include `crypt4gh`, and must be able to reach the compute service and any
  certificates configured for it.

Install the recryptor service following its
[documentation](https://github.com/elixir-europe/crypt4gh-recryptor-service). Users
install and run it on their own machines in user mode.

## Configuration

### Galaxy

In `galaxy.yml`:

```yaml
galaxy:
  crypt4gh_enabled: true
  # The user service, as reached from the users' browsers. This is the default.
  crypt4gh_user_service_url: https://localhost:61357
```

The [configuration options reference](options.rst) describes each option. How
jobs connect to the compute service is configured per destination, see below.

Users running their user service on another port can set it in their
preferences when the `crypt4gh_recrypt_service` section is enabled in
`user_preferences_extra_conf.yml`:

```yaml
preferences:
  crypt4gh_recrypt_service:
    description: Crypt4GH recryptor service running on your machine
    inputs:
      - name: port
        label: Port number of your local recryptor service
        type: text
        required: False
        value: "61357"
```

### Job destinations

Jobs decrypting datasets only run on destinations that set
`crypt4gh_recryptor_url`, so you choose which destinations may run them. Such
destinations must also use:

- `metadata_strategy: extended`. Output encryption runs in the metadata step,
  which must run on the compute host. `celery_extended`, `directory` and `legacy`
  are refused.
- Tools writing their outputs into the job directory, so they never write
  unencrypted data to the object store: `outputs_to_working_directory: true`, or
  outputs staged to the remote job directory on Pulsar.
- Metadata collected within the job, so outputs are encrypted on the compute
  host before the decrypted data is removed. Destinations with
  `embed_metadata_in_job: false`, and runners that always collect metadata after
  the job (Kubernetes, AWS Batch, GCP Batch, Chronos, GoDocker), can't run them.
- No task splitting.
- Runners that run the whole job script in the tool's container, such as the
  Pulsar Kubernetes, TES and GCP Batch runners, can't run them: the inputs would
  be decrypted inside the tool's container.
- No `live_tool_output_reporting`, which would serve the tool's output, possibly
  decrypted data, to everyone who can see the job while it runs.
- `remote_metadata: true` on Pulsar destinations, and none of the legacy settings
  listed under [Pulsar](#pulsar).

With remote tool evaluation (`tool_evaluation_strategy: remote`), tools are
evaluated on the compute host before their inputs are decrypted, as on the Galaxy
server: the command line Galaxy stores can't contain decrypted data.

How jobs connect to the compute service is set with these destination
parameters:

| Parameter                           | Description                                                                                                                                                                                                             |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `crypt4gh_recryptor_url`            | Required. The compute service, as reached from the destination's compute hosts. All destinations must use the same compute service, possibly through different network paths: grants are bound to its compute keypairs. |
| `crypt4gh_recryptor_ca_cert`        | CA bundle to verify the compute service's certificate, e.g. from a local CA.                                                                                                                                            |
| `crypt4gh_recryptor_client_cert`    | Client certificate, when mutual TLS restricts access to the compute hosts.                                                                                                                                              |
| `crypt4gh_recryptor_client_key`     | Private key of the client certificate.                                                                                                                                                                                  |
| `crypt4gh_recryptor_timeout`        | Timeout of each request, in seconds (default 30). Requests failing with connection or server errors are retried three times.                                                                                            |
| `crypt4gh_recryptor_verbose_errors` | Show the underlying errors in job errors, see [Failures and cleanup](#failures-and-cleanup).                                                                                                                            |

Paths of certificates and keys are read on the compute hosts.

```yaml
execution:
  environments:
    protected:
      runner: slurm
      metadata_strategy: extended
      outputs_to_working_directory: true
      docker_enabled: true
      # The internal listener of the compute service
      crypt4gh_recryptor_url: https://recryptor.internal.example.org:61359
      crypt4gh_recryptor_ca_cert: /etc/galaxy/recryptor-ca.pem
      crypt4gh_recryptor_client_cert: /etc/galaxy/recryptor-client.pem
      crypt4gh_recryptor_client_key: /etc/galaxy/recryptor-client-key.pem
```

How long protected jobs may queue and run is set on the compute service, not in
Galaxy, see [Lifetimes](#lifetimes).

Jobs are refused when the destination doesn't meet these requirements, with a
message asking the user to contact the administrator. Jobs that don't decrypt
anything are not affected.

### Compute service

Use version 0.10.0 or later of the recryptor service, for both the compute
service and the users' services. Its compute mode serves the routes on two HTTPS
listeners, for different callers:

| Route                              | Listener                                                         | Called by                      | Must be reachable from |
| ---------------------------------- | ---------------------------------------------------------------- | ------------------------------ | ---------------------- |
| `POST /get_compute_key_info`       | public (`port`), requires a Keycloak access token                | the user services              | the users' machines    |
| `POST /recrypt_header_to_job_key`  | internal (`pulsar_port`), requires the pinned client certificate | jobs, before the tool          | the compute hosts only |
| `POST /recrypt_header_to_user_key` | internal                                                         | jobs, while collecting outputs | the compute hosts only |

Point `crypt4gh_recryptor_url` of the destinations running protected jobs to the
internal listener, and set `crypt4gh_recryptor_client_cert` and
`crypt4gh_recryptor_client_key` to the client certificate the compute service
pins (`pulsar_client_certificate`) and its private key. Every compute host uses
this key, and it authenticates whoever holds it: protect it as described in
[What deployers must protect](#what-deployers-must-protect), and also restrict
the internal listener to the compute hosts with your firewall. The
[recryptor service's documentation](https://github.com/elixir-europe/crypt4gh-recryptor-service)
describes the Keycloak settings.

Users configure their user service's `compute_host` and `compute_port` to point
to the public listener, and the user service must trust its TLS certificate.
The user service always connects to `https://<compute_host>:<compute_port>`, so
behind a proxy, `compute_port` is the port of the proxy.

The user service is called by the user's browser from the Galaxy web page. It
only accepts requests from the origins in its `allowed_origins` setting, which is
empty by default, so users must add the Galaxy server's origin, for example
`https://galaxy.example.org`. When it starts, it opens a browser for the user to
sign in to Keycloak, and it re-encrypts nothing before they do. Once the sign-in
expires, users restart it to sign in again. The browser must also trust the user
service's certificate, which the service creates with
[mkcert](https://github.com/FiloSottile/mkcert).

## Lifetimes

- The compute service issues compute keypairs valid for `keys.lifetime_secs`
  (7 days by default). It starts no job with a keypair that expires within
  `keys.min_remaining_secs` (1 day by default), and encrypts the outputs of
  started jobs until the keypair expires.
- So `keys.min_remaining_secs` must cover the longest protected job, including
  the time it queues on the cluster. A job still running when its keypair
  expires fails, and its outputs are removed. Galaxy's `walltime` limit doesn't
  help here: only the `local`, `drmaa` and `pbs` runners apply it, Pulsar
  doesn't.
- When users authorize a dataset, Galaxy stores the minimum the compute service
  reported with the grant. Jobs can use the grant until less than that minimum
  is left before the keypair expires. The key icon shows until when, and tools
  requested later are refused. Authorizing the dataset again then gets a new
  keypair: the compute service issues one when less than its minimum is left.
- Outputs of a job are granted with the compute keypair expiring last among the
  job's inputs, and the minimum stored with that input's grant.
- So the steps of a workflow are bound by the grants of its encrypted inputs. The
  workflow run form shows the latest time a step can start with the selected
  encrypted datasets, and warns when one of them isn't authorized. Encrypted
  datasets inside selected collections aren't checked.
- If you increase `keys.min_remaining_secs`, grants stored before keep the
  earlier value. Until users authorize those datasets again, their jobs may be
  refused by the compute service before the tool runs, with a message asking to
  authorize the dataset again.
- User services before 0.10.0 don't report the minimum. Galaxy then stops
  using their grants 1 day plus the `walltime` limit plus 1 hour before they
  expire.

## Supported tools and outputs

Encrypted datasets are decrypted for parameters accepting their inner format,
including parameters accepting any format (`data`), and inside conditionals,
repeats and collections. Parameters explicitly accepting a Crypt4GH format
(`c4gh` or a `.c4gh` wrapper) receive the encrypted file, and so do Galaxy's
internal tools, such as metadata setting and collection operations.

Supported outputs:

| Output                                                            | Protected                                             |
| ----------------------------------------------------------------- | ----------------------------------------------------- |
| declared outputs                                                  | yes                                                   |
| `from_work_dir` outputs, including globs                          | yes                                                   |
| discovered datasets (`discover_datasets` patterns, `galaxy.json`) | yes                                                   |
| collection elements, including discovered ones                    | yes                                                   |
| extra files of composite outputs                                  | yes, each as a Crypt4GH file (see limitations)        |
| outputs written directly to the object store                      | refused: outputs must be written in the job directory |
| unnamed outputs (`__unnamed_outputs` in `galaxy.json`)            | refused                                               |
| linked data (`link_data_only`)                                    | refused                                               |

Limitations:

- Only regular command-line tools can decrypt data. Interactive tools, data
  managers, expression tools and other special tool types are refused, as are
  tools given the user's file sources (`<file_sources>` config files), such as
  the remote export tool. They would write the decrypted data out of Galaxy.
  Inputs of parameters accepting Crypt4GH formats are passed encrypted to any tool.
- The standard output and error of tools decrypting data may contain decrypted
  data, so they are not stored with the job or the outputs, and messages about
  error patterns (`<stdio>` regexes) they matched don't quote them. The job's
  own output, from decrypting the inputs and collecting the outputs, is stored
  without the messages of unexpected errors (see below).
- Outputs of jobs decrypting data aren't validated, for example by the workflow
  action validating outputs: validation reads the decrypted data, and its errors
  may quote it. Their validation state stays unknown.
- Tools see the inner format of decrypted inputs in `$input.ext`,
  `$input.file_ext`, `$input.datatype` and `$input.is_of_type()` (for example
  `fastqsanger` for a `fastqsanger.c4gh` dataset), and the decrypted file name
  carries it too. So do output filters, `change_format` and output labels when
  the job is created. Inputs passed encrypted keep the wrapper datatype.
- Encrypted datasets only have metadata about their encryption, and the metadata
  files of their format, such as BAM indexes (`$input.metadata.bam_index`),
  encrypted. Other metadata derived from their content is never stored: tools
  reading it from their decrypted inputs, such as column counts, get empty values
  and may fail.
- Metadata files are stored encrypted with outputs of protected jobs, with the
  session key of the output: the job's user decrypts them with the output, also
  after authorizing it again (key icon). Other users' jobs, and jobs on datasets
  uploaded encrypted, create them from the decrypted input instead, each time. These jobs can't tell
  which ones the format will get, so tools see a path for every metadata file of
  the format, also for those that don't get created: for a BAM, `bam_csi_index`
  never exists (Galaxy stores CSI indexes as `bam_index` too), and `bam_index`
  doesn't exist when the BAM can't be indexed (e.g. it isn't sorted). Tools
  checking whether such a file is set, to create it themselves otherwise, fail
  instead. Collections list them too (`serialize()`, `all_metadata_files`), so
  tools staging a collection get links to metadata files that don't exist.
- Composite datasets uploaded by users can't be decrypted: the user service only
  authorizes the primary file. Composite outputs of protected jobs are supported:
  their extra files share the header of the primary file, so authorizing the
  output again (key icon) renews them too. Outputs whose primary file copies an
  encrypted input are the exception: their extra files and metadata files can
  only be used until the compute key of the job that wrote them expires, about
  7 days later. Other users, even ones sharing the keypair, can't decrypt the
  extra files of outputs: their jobs are refused.
- The same encrypted dataset can't be passed both decrypted and encrypted to the
  same job.
- Extra files of outputs that copy encrypted inputs of the job can't be
  decrypted in later jobs, those outputs can only be passed encrypted.
- Implicit conversions of encrypted datasets (`bam.c4gh` from `sam.c4gh`) can
  only be decrypted by the user whose job converted them. Users who can't
  decrypt the existing conversion get a new one, which replaces it. Users taking
  turns on the same dataset, such as a library dataset, convert it again each
  time.
- Workflow steps changing the datatype of encrypted outputs set the matching
  encrypted datatype (`tabular` becomes `tabular.c4gh`), like for outputs
  encrypted when the job ran. They don't change unencrypted datasets to
  encrypted datatypes. Outputs of expression tools copying an input get the
  datatype the same way, but a step asking for an encrypted datatype by name
  (`tabular.c4gh`) for such a copy leaves it unchanged: ask for `tabular`.
- With the job cache, jobs decrypting data are only reused from the same user's
  earlier jobs, since outputs are encrypted for the user who ran the job. Reused
  outputs keep the authorization recorded by the original job, so users authorize
  them again once it expires.

## Failures and cleanup

Protected jobs fail closed:

- **Before dispatch:** a missing or expiring grant, or a destination not meeting
  the requirements, fails the job with an explanation. Users are told when they
  submit the job if the dataset is already available.
- **Decryption:** if the compute service can't be reached (after retries), doesn't
  know or no longer accepts the compute key (`404`, `410`), or can't open the
  header (`422`), the partially decrypted inputs are removed, the tool doesn't run,
  and the job fails with "Galaxy failed to prepare this job, so the tool was not
  run". The message tells the user to authorize the dataset again when that would
  help.
- **Output encryption:** if an output can't be encrypted, metadata collection
  fails and the job fails. Outputs Galaxy can't verify as encrypted are purged.
  An invalid expiration date for the compute key, for example one without a
  timezone, also fails the job. So does an output missing on the compute host
  after the job, for example one the tool removed, unless it was purged in Galaxy
  while the job ran.
- **Jobs failed while running** (for example by job limits or the cluster): what
  the tool wrote is never stored. Outputs stay in the history in error state, and
  their data is removed unless Galaxy verifies it is encrypted.
- **Cleanup:** if the decrypted data can't be removed from the compute host, the
  job fails, but its verified encrypted outputs are kept.
- **Resubmission:** the working directory of a resubmitted protected job is
  deleted, not moved to `_cleared_contents` like those of other jobs.

Job errors are shown to users, so they name the setting or error involved but
never include the compute service's address. Unexpected errors only show their type,
since their message may contain decrypted data. Their tracebacks in the job's
stderr, from decrypting the inputs or collecting the outputs, leave out that
message and the errors they were raised from. To see the underlying error while
setting up a destination, for example a TLS problem, set
`crypt4gh_recryptor_verbose_errors: true` on that destination; turn it off again
afterwards, since users of that destination see these details too. Alternatively,
reproduce a job's request from a compute host with the destination's settings.
Any HTTP response, such as `422` for the empty request, means the connection and
certificates work:

```sh
curl --cacert <ca_cert> --cert <client_cert> --key <client_key> \
  -X POST https://<compute service>/recrypt_header_to_job_key -d '{}'
```

Headers, plans, keys and the compute service's requests and responses are never
logged. The `crypt4gh` library's own logging is limited to warnings, since it logs
session keys at debug level.

### Plaintext left behind

Removing the decrypted data is best effort. Nothing runs on a compute host that
crashes, loses power or is cut off from Galaxy while a protected job runs: its
decrypted inputs, its protection plan with the compute headers, and whatever the
tool wrote in the job directory, stay on the host's disk until someone removes
them. Files tools write outside the job directory, such as in `$TMPDIR`, are never
removed by Galaxy. Protecting and removing this residual data is the
responsibility of whoever runs the compute hosts.

Rather than relying on removal alone, make leftover plaintext unreadable or short
lived on the compute hosts:

- Put the job directories on memory-backed storage (tmpfs), so a crash or reboot
  wipes them, with swap disabled or encrypted (see
  [Hardening the compute hosts](#hardening-the-compute-hosts)). Decrypted inputs
  are always written to `_protected` in the job directory.
- Or put them on scratch storage encrypted with a key generated at boot (e.g.
  dm-crypt), so data left after a crash can't be read.
- Set `tmp_dir: true` on destinations running protected jobs, so temporary files
  of tools are created in the job directory and removed with it.
- Periodically remove the job directories of protected jobs that are no longer
  running, or at least their `_protected` and `_configs` directories,
  `configs/protection_plan.json` and `metadata/outputs_populated/protection.json`.

## Telling users

Users need the recryptor service running on their machine in user mode, with
their Crypt4GH key pair, its `compute_host` and `compute_port` pointing to the
public listener of your compute service, and your Galaxy server's origin in its
`allowed_origins`. They sign in to Keycloak when they start it, and restart it to
sign in again when the sign-in expires. Let them know that:

- encrypted uploads are detected automatically;
- the key icon of an encrypted dataset authorizes their own jobs to use it, and
  needs to be clicked again when the authorization expires;
- outputs of their jobs are encrypted for them and can be used in further jobs
  directly;
- sharing an encrypted dataset doesn't let others compute on it, unless it was
  also encrypted for them and they authorize it themselves.
