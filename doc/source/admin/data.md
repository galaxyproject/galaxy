# Connecting Users and Data

Galaxy has countless ways for users to connect with things that might be considered their "data" - file sources (aka "remote files"), object stores (aka "storage locations"), data libraries, the upload API, visualizations, display applications, custom tools, etc...

This document is going to discuss two of these (file sources and object stores) that are most important to Galaxy administrators and how to build Galaxy configurations that allow administrators to let users tie into various pieces of infrastructure (local and publicly available).

```{contents} Table of Contents
:depth: 4
```

## Datasets vs Files

File sources in Galaxy are a sprawling concept but essentially they provide users access to simple files (stored hierarchically into folders) that can be navigated and imported into Galaxy. Importing a "file" into Galaxy generally creates a copy of that file into a Galaxy "object store". Once these files are stored in Galaxy,
they become "datasets". A Galaxy dataset is much more than a simple file - Galaxy datasets include various generic metadata a datatype, datatype specific metadata, and ownership and sharing rules managed by Galaxy.

Galaxy object stores (called "storage locations" in the UI) store datasets and global (accessible to all users) object stores are configured with the `galaxy.yml` property `object_store_config_file` (or `object_store_config` for a configuration embedded right in `galaxy.yml`) that defaults to `object_store_conf.xml` or `object_store_conf.yml` if either is present in Galaxy's configuration directory. Galaxy file sources provide users access to raw files and global files sources are configured with the `galaxy.yml` property `file_sources_config_file` (or `file_sources` for embedded configurations) that defaults to `file_sources_conf.yml` if that file is present in Galaxy's configuration directory.

Some of Galaxy's most updated and complete administrator documentation can be found in configuration sample files - this is definitely the case for object stores and file sources. The relevant sample configuration files include [file_sources_conf.yml.sample](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy/config/sample/file_sources_conf.yml.sample) and [object_store_conf.sample.yml](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy/config/sample/object_store_conf.sample.yml).

File sources and object stores configured with the above files essentially are available to all users of your Galaxy instance - hence this document describes them as "global" file sources and object stores. File source configurations do allow some templating that does allow a global file source to be materialized differently for different users. For instance, you as an admin may setup a Dropbox file source and may explicitly add custom user properties that allow that single Dropbox file source to read from a user's preferences. Since there is just one Dropbox service and most people only have a single Dropbox account, this use case can be somewhat adequately addressed by the global file source and the global user preferences file. For a use case like Amazon S3 buckets though for instance, a single bucket file source that is parameterized one way is probably more clearly inadequate. For instance, users would very likely want to attach different buckets for different projects. Additionally, the Galaxy user interface doesn't tie the user preferences to the particular file source and so this method introduces a huge education burden on your Galaxy instance. Finally, the templating available to file sources are not available for object stores - and allowing users to describe how they would like datasets stored and to pay for their own dataset storage are important use cases.

This document is going to describe Galaxy configuration template libraries that allow the
administrator to setup templates for file sources and object stores that your users may instantiate
as they see fit. User's can instantiate multiple instances of any template, the template concept
can apply to both file source and object store plugins, and the user interface is unified from the
template configuration file (you as the admin do not need to explicitly declare user preferences and
your users do not need to navigate seemingly unrelated preferences to get plugins to work).

## Object Store Templates

Galaxy's object store templates are configured as a YAML list of template objects. This list
can be placed `object_store_templates.yml` in Galaxy configuration directory (or any path
pointed to by the configuration option `object_store_templates_config_file` in `galaxy.yml`).
Alternatively, the configuration can be placed directly into `galaxy.yml` using the
`object_store_templates` configuration option.









:::{admonition} Warning

### Using “store_by: uuid”

Galaxy supports storing dataset in object stores using UUID via “store_by: uuid” configuration option. This improves scalability and avoids potential naming conflicts, especially when working with distributed/cloud based network storage.

### When to use:
Using “store_by: uuid” is recommended for:
	- New Galaxy deployments
	- Distributed object storage configurations
	- Cloud-based storage systems (S3 or Azure Blob storage)

### Behaviour:
When “store_by: uuid” is enabled:
	- Newly created datasets are stored using UUID-based paths.
	- Existing datasets remains same and continue to use the previous storage layout.
	- No automatic migration of existing datasets is available
	Thus resulting in a mixed layout of older datasets follow original structure and newer datasets follows UUID-based path.

#### Configuration:

This option can be set in the object store configuration (for example, in `object_store_conf.yml`):

```yaml
store_by: uuid
```

:class: warning









Object store selection within Galaxy is available only when the primary object store is a
distributed object store. All the other object stores provide stronger guarantees about how
datasets are stored. Object Store Templates will not currently work if the primary
object store (usually defined by `object_store_config_file`) is a simple disk object
store, a hierarchal object store, or anything other than a `distributed` object store.

Ongoing discussion on this topic can be found at [this Galaxy Discussions post (#18157)](https://github.com/galaxyproject/galaxy/discussions/18157).
:::

A minimal object store template might look something like:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/simple_example.yml
:language: yaml
```

### Object Store Types

#### `disk`

This is the most basic sort of object store template that just makes disk paths available to users
for storing data. Paths can be built up from the user supplied variables, user details, supplied
environment variables, etc.. The simple example just uses a user supplied project name and the
user's username to produce a unique path for each user defined object store.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/simple_example.yml
:language: yaml
```

These sorts of object stores have no quota so be careful.

The syntax for the `configuration` section of `disk` templates looks like this.

![](object_store_disk_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's object store infrastructure looks like this and should match a subset
of what you'd be able to add directly to `object_store_conf.yml` (Galaxy's global object
store configuration).

![](object_store_disk_configuration.png)

#### `boto3`

Object stores of the type `boto3` can be used to access a wide variety of S3
compatible storage services including AWS S3. How you template them can result in widely
different experiences for your users and can result in addressing a wide variety of use cases.

Here is an example that is tailored for a specific storage service (e.g. CloudFlare R2)
and exposes just the pieces of data CloudFlare users would need.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/cloudflare.yml
:language: yaml
```

Templates can be much more generic or much less generic than this.

In one direction, all the bells and whistles could be exposed to your Galaxy users to allow
them to connect to any S3 compatible storage. This requires a lot more sophistication from
your users but also allows them to connect to many more services. This template is available
here:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_generic_s3.yml
:language: yaml
```

On the other hand, you might run a small lab with a dedicate MinIO storage service and just trust
your user's to define individual buckets by name:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/minio_just_buckets.yml
:language: yaml
```

If you want to just target AWS S3 and let your users utilize that as quickly
and easily as possible that templates might look like this:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_aws_s3.yml
:language: yaml
```

The syntax for the `configuration` section of `boto3` templates looks like this.

![](object_store_boto3_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's object store infrastructure looks like this and should match a subset
of what you'd be able to add directly to `object_store_conf.yml` (Galaxy's global object
store configuration).

![](object_store_boto3_configuration.png)

#### `azure_blob`

Here is a "production grade" Azure template that can be essentially used to connect to any
Azure storage container.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_azure_blob.yml
:language: yaml
```

This template might be adapted to hide connection details from say users of a individual lab
and just expose what container they should use. That might look something like:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/azure_just_container.yml
:language: yaml
```

This example is a little contrived though, if a small lab or institution has just a few containers
it would likely be a much easier user experience to just wrap them all in a Galaxy hierarchical
object store, document them there, and make them available to your whole Galaxy instance.

The syntax for the `configuration` section of `azure_blob` templates looks like this.

![](object_store_azure_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's object store infrastructure looks like this and should match a subset
of what you'd be able to add directly to `object_store_conf.yml` (Galaxy's global object
store configuration).

![](object_store_azure_configuration.png)

#### `cloud`

Object stores of the type `cloud` connect to Amazon S3, Azure Blob Storage, Google Cloud
Storage or OpenStack Swift through a single configuration surface - the `provider` option
selects which one. Galaxy reaches the service through
[CloudBridge](http://cloudbridge.cloudve.org/), so one template shape covers all four,
including native Swift access that the S3 compatible object stores cannot offer.

Here is a template for AWS S3 buckets. Pointing it at a different cloud is a matter of
changing `provider` and the matching `auth` fields.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_cloud_aws.yml
:language: yaml
```

Large datasets are transferred as multiple parts in parallel in both directions. The
optional `transfer` section tunes the size at which that kicks in, the size of each part,
and how many parts are transferred at once; prefixing any of those options with `upload_`
or `download_` tunes just one direction.

The providers named by your templates decide which client libraries Galaxy needs, so
Galaxy's dependency installer installs the matching CloudBridge extras for the providers
used by your templates and by `object_store_conf.yml`.

What a template may set is deliberately narrower than what the object store itself accepts
in `object_store_conf.yml`: user defined stores are stored in Galaxy's database and are
expected to keep working indefinitely, so templates cannot hand out short lived credentials
(which would expire and leave the user with a broken store) or point Galaxy at credential
files on the server.

The syntax for the `configuration` section of `cloud` templates looks like this.

![](object_store_cloud_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's object store infrastructure looks like this and should match a subset
of what you'd be able to add directly to `object_store_conf.yml` (Galaxy's global object
store configuration).

![](object_store_cloud_configuration.png)

#### `aws_s3` (Legacy)

Object stores of the type `aws_s3` are be used to treat AWS Simple Storage Service (S3) buckets
as Galaxy object stores. See Amazon documentation for information on [S3](https://aws.amazon.com/s3/)
and [how to create buckets](https://docs.aws.amazon.com/AmazonS3/latest/userguide/create-bucket-overview.html)
and [how to create access keys](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_access-keys.html).

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_aws_s3_legacy.yml
:language: yaml
```

The `aws_s3` object store is older and more well tested than the `boto3` object store, but
the `boto3` object store is built using a newer, more robust, and more feature-rich client
library so it should probably be the object store you use instead of this.

The syntax for the `configuration` section of `aws_s3` templates looks like this.

![](object_store_aws_s3_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's object store infrastructure looks like this and should match a subset
of what you'd be able to add directly to `object_store_conf.yml` (Galaxy's global object
store configuration).

![](object_store_aws_s3_configuration.png)

#### `generic_s3` (Legacy)

Object stores of the type `generic_s3` can be used to access a wide variety of S3
compatible storage services. How you template them can result in widely different
experiences for your users and can result in addressing a wide variety of use cases.

Here is an example that is tailored for a specific storage service (e.g. CloudFlare R2)
and exposes just the pieces of data CloudFlare users would need.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/cloudflare_legacy.yml
:language: yaml
```

Templates can be much more generic or much less generic than this.

In one direction, all the bells and whistles could be exposed to your Galaxy users to allow
them to connect to any S3 compatible storage. This requires a lot more sophistication from
your users but also allows them to connect to many more services. This template is available
here:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_generic_s3_legacy.yml
:language: yaml
```

On the other hand, you might run a small lab with a dedicate MinIO storage service and just trust
your user's to define individual buckets by name:

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/minio_just_buckets_legacy.yml
:language: yaml
```

The syntax for the `configuration` section of `generic_s3` templates looks like this.

![](object_store_generic_s3_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's object store infrastructure looks like this and should match a subset
of what you'd be able to add directly to `object_store_conf.yml` (Galaxy's global object
store configuration).

![](object_store_generic_s3_configuration.png)

### YAML Syntax

![galaxy.objectstore.templates.models](object_store_templates.png)

For information on adding validation constraints to template variables, see the [Template Variable Validators](#template-variable-validators) section.

### Ready To Use Production Object Store Templates

The templates are sufficiently generic that they may make sense for a variety of
Galaxy instances, address a variety of potential use cases, and do not need any
additional tailoring, parameterization, or other customization. These assume your
Galaxy instance has [a Vault configured](special_topics/vault.md)
and you're comfortable with it storing your user's secrets.

#### Allow Users to Define Azure Blob Storage as Object Stores

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_azure_blob.yml
:language: yaml
```

![Screenshot](user_object_store_form_full_azure.png)

#### Allow Users to Define Generic S3 Compatible Storage Services as Object Stores

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_generic_s3.yml
:language: yaml
```

#### Allow Users to Define AWS S3 Buckets as Object Stores

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_aws_s3.yml
:language: yaml
```

![Screenshot](user_object_store_form_full_aws_s3.png)

#### Allow Users to Define Cloud Storage Buckets as Object Stores

This template lets users bring their own AWS S3 bucket through Galaxy's multi-cloud
storage plugin. The same form works for Azure, Google Cloud and OpenStack Swift by
changing the `provider` and `auth` fields.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_cloud_aws.yml
:language: yaml
```

#### Allow Users to Define Google Cloud Provider S3 Interop Storage Buckets as Object Stores

This template includes descriptions of how to generate HMAC keys used by this interoperability
layer provided by Google and lots of links to relevant Google Cloud Storage documentation.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/production_gcp_s3.yml
:language: yaml
```

![Screenshot](user_object_store_form_full_gcp_s3_interop.png)

## File Source Templates

Galaxy's file source templates are configured as a YAML list of template objects. This list
can be placed `file_source_templates.yml` in Galaxy configuration directory (or any path
pointed to by the configuration option `file_source_templates_config_file` in `galaxy.yml`).
Alternatively, the configuration can be placed directly into `galaxy.yml` using the
`file_source_templates` configuration option.

A template can define `form_alerts` to show administrator-authored Markdown alerts while a
user creates an instance. Each alert has a Bootstrap `variant` and optional `condition`; alerts
without a condition are always shown. Template capabilities can expose condition names for
source-specific states, allowing the template to control the message without hard-coding it in
the form component.
### Network Addresses of File Sources

Several file source types talk to a server whose address is part of the configuration, and
a template usually leaves that address to the user as a variable. Galaxy refuses to connect
such a file source to an address on a private network (loopback, link-local and private
ranges), unless the address is listed in the `fetch_url_allowlist` option of `galaxy.yml`.
This is the same list that covers the "Upload from URL" dialog and other server-side URL
fetches.

Every file source created from a template is checked, also when the template fixes the
address instead of leaving it to the user. For the types in the first two rows of the table
below, the check applies to file sources configured by an administrator in
`file_sources_conf.yml` as well. A file source for a server on your internal network
therefore needs the address of that server in `fetch_url_allowlist`, for example
`fetch_url_allowlist: 10.10.10.10,10.0.1.0/24`. An address on the list is open to every
use the option covers, on every port. Without the entry, listing or reading the file source
fails with a message that names `fetch_url_allowlist`, or with "Access to this address is
not permitted by server configuration".

Galaxy resolves the name of the server itself to make this check, also when it sends its
requests through a proxy, so the Galaxy server needs a DNS that knows the name. Give a
server with an IPv6 address by a host name: an address in brackets, as in
`https://[fd00::5]/`, is refused.

| File source type | What is checked |
|------------------|-----------------|
| `inveniordm`, `zenodo`, `dataverse`, `elabftw` | Every request: the configured URL, each redirect, and the address Galaxy connects to. |
| `huggingface` (custom `endpoint`), `rspace`, `onedata`, `basespace` (`basespace_server`), `anvil` (`api_url`, `drs_url`) | The configured address, before each use. These types use a client library that connects on its own; redirects and the hosts the server refers the client to are not checked. |
| Other types with a server address, such as `ftp`, `ssh`, `webdav` and `s3fs` (`endpoint_url`) | File sources created from templates only: the configured address, before each use. The client library connects on its own, as above. File sources in `file_sources_conf.yml` are not checked. |
| `azure` | File sources created from templates only: the account name has to be a storage account name (3 to 24 lowercase letters and digits). |

### File Source Types

#### `posix`

The syntax for the `configuration` section of `posix` templates looks like this.

![](file_source_posix_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_posix_configuration.png)

#### `s3fs`

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_s3fs.yml
:language: yaml
```

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_aws_public_bucket.yml
:language: yaml
```

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_aws_private_bucket.yml
:language: yaml
```

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_coscine_s3.yml
:language: yaml
```

![](file_source_s3fs_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_s3fs_configuration.png)

#### `ftp`

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_ftp.yml
:language: yaml
```

The syntax for the `configuration` section of `ftp` templates looks like this.

![](file_source_ftp_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_ftp_configuration.png)

#### `azure`

The syntax for the `configuration` section of `azure` templates looks like this.

![](file_source_azure_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_azure_configuration.png)

#### `webdav`

The syntax for the `configuration` section of `webdav` templates looks like this.

![](file_source_webdav_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_webdav_configuration.png)

#### `dropbox`

The syntax for the `configuration` section of `dropbox` templates looks like this.

![](file_source_dropbox_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_dropbox_configuration.png)

#### `elabftw`

The syntax for the `configuration` section of `elabftw` templates looks like this.

![](file_source_elabftw_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_elabftw_configuration.png)

#### `inveniordm`

The syntax for the `configuration` section of `inveniordm` templates looks like this.

![](file_source_invenio_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_invenio_configuration.png)

#### `zenodo`

The syntax for the `configuration` section of `zenodo` templates looks like this.

![](file_source_zenodo_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_zenodo_configuration.png)

#### `rspace`

The syntax for the `configuration` section of `rspace` templates looks like this.

![](file_source_rspace_configuration_template.png)

At runtime, after the `configuration` template is expanded, the resulting dictionary
passed to Galaxy's file source plugin infrastructure looks like this and should match a subset
of what you'd be able to add directly to `file_sources_conf.yml` (Galaxy's global file source
configuration).

![](file_source_rspace_configuration.png)

#### `ascp`

The `ascp` file source plugin provides high-speed file downloads using the Aspera FASP protocol.
It requires the `ascp` binary to be installed and accessible on the Galaxy server.

Example configuration for EBI SRA downloads:

```yaml
- type: ascp
  id: ebi_aspera
  label: "EBI Aspera Downloads"
  doc: "High-speed downloads from EBI SRA using Aspera FASP protocol"
  ascp_path: "ascp" # Path to ascp binary
  user: "era-fasp"
  host: "fasp.sra.ebi.ac.uk"
  port: 33001
  rate_limit: "300m" # Transfer rate limit (e.g., "300m" for 300 Mbps)
  disable_encryption: true # Disable encryption for maximum speed
  # Retry and resume configuration (optional)
  max_retries: 3
  retry_base_delay: 2.0
  retry_max_delay: 60.0
  enable_resume: true
  # SSH key content (required) - embed the key directly in the configuration
  ssh_key_content: |
    -----BEGIN RSA PRIVATE KEY-----
    <YOUR ACTUAL SSH PRIVATE KEY CONTENT>
    -----END RSA PRIVATE KEY-----
  # SSH key passphrase. https://embl.service-now.com/kb?id=kb_article_view&sys_kb_id=4cc60cf8c398a610bf313dfc0501314c#mcetoc_1idpn4k0to
  ssh_key_passphrase: sample_passphrase
```

The plugin is **download-only** and supports automatic retry with exponential backoff for transient
network errors and can resume interrupted transfers. Both `ascp://` and `fasp://` URL schemes are supported.

**SSH Key Configuration Note:** The plugin requires SSH key content (not file paths) because Galaxy jobs often
run on clusters that don't mount Galaxy's root or configuration directories. The configuration block is copied
to the job's directory, but referenced key paths wouldn't be accessible.

**Note:** The plugin does not support browsing directories or uploading files (`writable: false`, `browsable: false`).

### YAML Syntax

![galaxy.files.templates.models](file_source_templates.png)

For information on adding validation constraints to template variables, see the [Template Variable Validators](#template-variable-validators) section.

### Ready To Use Production File Source Templates

The templates are sufficiently generic that they may make sense for a variety of
Galaxy instances, address a variety of potential use cases, and do not need any
additional tailoring, parameterization, or other customization. These (mostly) assume
your Galaxy instance has [a Vault configured](special_topics/vault.md)
and you are comfortable with it storing your user's secrets.

#### Allow Users to Define Generic FTP Servers as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_ftp.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_ftp.png)

#### Allow Users to Define Azure Blob Storage as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_azure.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_azure.png)

#### Allow Users to Define Generic S3 Compatible Storage as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_s3fs.yml
:language: yaml
```

#### Allow Users to Define Publicly Accessible AWS S3 Buckets as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_aws_public_bucket.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_aws_public.png)

#### Allow Users to Define Private AWS S3 Buckets as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_aws_private_bucket.yml
:language: yaml
```

#### Allow Users to Define Coscine S3 Resources as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_coscine_s3.yml
:language: yaml
```

#### Allow Users to Define WebDAV Servers as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_webdav.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_webdav.png)

#### Allow Users to Define eLabFTW Instances as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_elabftw.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_elabftw.png)

#### Allow Users to Define InvenioRDM Servers as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_invenio.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_invenio.png)

#### Allow Users to Define Zenodo as File Source

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_zenodo.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_zenodo.png)

#### Allow Users to Define RSpace Instances as File Sources

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_rspace.yml
:language: yaml
```

![Screenshot](user_file_source_form_full_rspace.png)

### Production OAuth 2.0 File Source Templates

Unlike the examples in the previous section. These examples will require a bit of
configuration on the part of the admin. This is to obtain client credentials from the
external service and register an OAuth 2.0 redirection callback with the remote service.

#### Dropbox

Once you have OAuth 2.0 client credentials from Dropbox (called `oauth2_client_id` and
`oauth2_client_secret` here), the following configuration can be used configure your Galaxy
instance to enable Dropbox.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_dropbox.yml
:language: yaml
```

To use this template - you'll need to make your credentials available to Galaxy's
web and job handler processes using the environment variables `GALAXY_DROPBOX_APP_CLIENT_ID`
and `GALAXY_DROPBOX_APP_CLIENT_SECRET`. Your jobs themselves do not require
these secrets to be set and will not be given the secrets.

If you'd like to configure these secrets explicit - you can configure them explicitly
in the configuration. If your configuration file is managed by Ansible, these secrets
could potentially be populated from your Ansible vault.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/dropbox_client_secrets_explicit.yml
:language: yaml
```

To obtain the OAuth 2.0 credentials from Dropbox, you'll need to navigate to your
[Dropbox Apps](https://www.dropbox.com/developers/apps) and create a new app
for your Galaxy instance with the "Create app" button.

![Screenshot of Dropbox](dropbox_create_button.png)

The only option available is "Scoped access" and this works fine for typical
Galaxy use cases. You will however want to click "Full Dropbox" to request
full access to your user's account. You will also need to give your "App" a name
here, this should likely be something related to your Galaxy instances name.

![Screenshot of Dropbox](dropbox_create_app_options_1.png)

After your app is created, you'll be presented with a management screen for it.
The first thing you'll want to do is navigate to the permissions tab and enable
permissions to read and write to files and directories so the file source plugin
works properly:

![Screenshot of Dropbox](dropbox_scopes.png)

Next, navigate back to the "Settings" tab. You'll need to register a callback
for your Galaxy instance (it will need HTTPS enabled). This should be the URL
to your Galaxy instance with `oauth2_callback` appended to it.

![Screenshot of Dropbox](dropbox_callback.png)

Finally you'll be able to find the `oauth2_client_id` and `oauth2_client_secret`
to configured your Galaxy with on this settings page.

![Screenshot of Dropbox](dropbox_client_creds.png)

Until you have 50 users, your App will be considered a "development" application.
The upshot of this is that your user's will get a scary message during authorization
but there seems to be no way around this. 50 users would definitely be considered
a production Galaxy instance but Dropbox operates on a different scale.

For more information on what Dropbox considers a "development" app versus a "production"
app - checkout the [Dropbox documentation](https://www.dropbox.com/developers/reference/developer-guide#production-approval).

#### OneDrive

Once you have OAuth 2.0 client credentials from Microsoft Entra (called `oauth2_client_id`
and `oauth2_client_secret` here), the following configurations can be used to enable
OneDrive for your Galaxy instance.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_onedrive.yml
:language: yaml
```
or

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_onedrive_full.yml
:language: yaml
```

To use one of these templates, make the credentials available to Galaxy's web and job handler
processes using the environment variables `GALAXY_ONEDRIVE_CLIENT_ID` and
`GALAXY_ONEDRIVE_CLIENT_SECRET`. Jobs themselves do not need these values and should
not receive them.
If your Galaxy instance has Vault configured, you can use this Vault-backed variant instead:

```{literalinclude} ../../../lib/galaxy/files/templates/examples/onedrive_client_secrets_in_vault.yml
:language: yaml
```

The current OneDrive implementation supports two drive modes:

- `drive_mode: appfolder`
  This is the default and targets Microsoft Graph `special/approot`. Galaxy can
  browse, download, upload, and create folders inside the application's dedicated
  OneDrive app folder (`Apps/<Application Name>`). This mode should be paired
  with delegated permission `Files.ReadWrite.AppFolder`.
- `drive_mode: full`
  This targets the user's full OneDrive root (`/me/drive/root`) instead of the
  application folder. This mode requires broader delegated Microsoft Graph
  permissions such as `Files.ReadWrite`.

To configure Microsoft Entra app for this file source:

1. Sign in to [Microsoft Azure](https://portal.azure.com/). Go to `Microsoft Entra ID` and open
   `App Registrations`.
2. Select `New registration`.
3. Enter a recognizable application name for Galaxy, for example `Galaxy OneDrive`.
4. Under `Supported account types`, choose the audience that matches your deployment.
   If Galaxy users may connect both organizational Microsoft accounts and personal
   Microsoft accounts, select `Any Entra ID tenant + Personal Microsoft accounts`.
5. Under `Redirect URI`, choose platform type `Web` and enter your Galaxy callback URL:
   `<your galaxy root>/oauth2_callback`.
   For example, if Galaxy is available at `https://usegalaxy.eu`, use
   `https://usegalaxy.eu/oauth2_callback`.
   For local development this is often `http://localhost:8080/oauth2_callback`.
6. Create the registration and open the app's `Overview` page.
   Copy the `Application (client) ID` and expose it to Galaxy as
   `GALAXY_ONEDRIVE_CLIENT_ID`.
7. Open `Certificates & secrets > Client secrets`, create a new client secret,
   and copy the generated secret value immediately.
   Expose that value to Galaxy as `GALAXY_ONEDRIVE_CLIENT_SECRET`.
   Microsoft only shows the full secret value once.
8. Open `API permissions` and add Microsoft Graph delegated permissions.
   For the default app-folder configuration, add `Files.ReadWrite.AppFolder`.
   Also add `offline_access` so Galaxy can obtain refresh tokens for long-lived access.
9. If your deployment uses `drive_mode: full` instead of the default `appfolder`,
   add delegated permission `Files.ReadWrite` instead of `Files.ReadWrite.AppFolder`.
   This must match the scope requested in the Galaxy template.

After this setup, users connect their own OneDrive accounts through Galaxy's OAuth2
flow. The client ID and client secret identify your Galaxy application to Microsoft,
but file access is performed with per-user delegated access and refresh tokens.

To configure full-drive access instead of the default app-folder mode, you need to
change both the Galaxy yml config template and the Microsoft Entra app registration. 
In Galaxy yml config, set `drive_mode: full` and request a broader OAuth scope such as
`oauth2_scope: "offline_access Files.ReadWrite"`. In Microsoft Entra, grant the
matching delegated Microsoft Graph permission (`Files.ReadWrite` instead of
`Files.ReadWrite.AppFolder`). If only the Microsoft permission is widened and
`drive_mode` remains `appfolder`, Galaxy will continue to operate only inside the
application folder.

This implementation currently uses Microsoft Graph's simple upload endpoint and
does not yet implement resumable uploads for very large files, server-side pagination,
or server-side search/sorting.

#### GitHub

Once you have OAuth 2.0 client credentials from GitHub (called `oauth2_client_id`
and `oauth2_client_secret` here), the following configuration can be used to enable
GitHub repositories for your Galaxy instance.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_github.yml
:language: yaml
```

To use this template, make the credentials available to Galaxy's web and job handler
processes using the environment variables `GALAXY_GITHUB_APP_CLIENT_ID` and
`GALAXY_GITHUB_APP_CLIENT_SECRET`. Jobs themselves do not need these values and should
not receive them.

GitHub is a per-repository file source: each instance connects a single repository, and
the user supplies the repository owner, name, and (optionally) branch when creating the
instance. To connect several repositories, a user creates several instances of the template.

To configure a GitHub App for this file source:

1. Sign in to GitHub and open
   [Settings > Developer settings > GitHub Apps](https://github.com/settings/apps),
   then select `New GitHub App` (for an organization, use its developer settings instead).
2. Enter a recognizable application name for Galaxy, for example `Galaxy GitHub`, and a
   homepage URL (your Galaxy instance URL is fine).
3. Under `Callback URL`, enter your Galaxy callback URL: `<your galaxy root>/oauth2_callback`.
   For example, if Galaxy is available at `https://usegalaxy.eu`, use
   `https://usegalaxy.eu/oauth2_callback`.
   This must match exactly the URL Galaxy redirects to, which Galaxy derives from the
   address users browse to. GitHub treats `localhost` and `127.0.0.1` as different hosts,
   so for local development register the exact host you use (often
   `http://localhost:8080/oauth2_callback`). GitHub Apps allow multiple callback URLs, so
   you may add both `localhost` and `127.0.0.1` variants if needed.
4. Enable `Request user authorization (OAuth) during installation`, and under
   `Optional features` (or `Identifying and authorizing users`) enable
   `Expiring user authorization tokens`. This is required: it makes GitHub issue a
   `refresh_token`, which Galaxy stores to mint short-lived access tokens on the user's
   behalf. Without it, GitHub returns a non-expiring token with no refresh token and Galaxy
   cannot complete the flow.
5. Under `Webhook`, uncheck `Active`. Galaxy does not use GitHub webhooks, and GitHub
   otherwise requires a webhook URL to create the app.
6. Under `Permissions > Repository permissions`, set `Contents` to `Read-only` for
   browse and download, or `Read and write` if users should be able to upload files.
7. Create the app. On its settings page copy the `Client ID` and expose it to Galaxy as
   `GALAXY_GITHUB_APP_CLIENT_ID`, then `Generate a new client secret` and expose that value
   as `GALAXY_GITHUB_APP_CLIENT_SECRET` (GitHub shows the secret only once).

After this setup, users connect their own GitHub accounts through Galaxy's OAuth2 flow.
The client ID and client secret identify your Galaxy application to GitHub, but file access
is performed with per-user access and refresh tokens - Galaxy stores only the refresh token
in its Vault and mints short-lived access tokens on use.

## Playing Nicer with Ansible

Many large instances of Galaxy are configured with Ansible and much of the existing administrator
documentation leverages Ansible. The configuration template files using Jinja templating and so
does Ansible by default. This might result in a lack of clarity of when templates (strings
starting with `{{` and ending with `}}`) are being evaluated. Ansible templates are evaluated
at deploy time and the configuration objects describing plugins are evaluated at Galaxy runtime.

The easiest way to fix this is probably to store these templates files in your Ansible as plain files
and not templates. If you'd like to use Ansible templating to build up these files you'll very
likely need to tell either Galaxy or Ansible to use something other than `{{` and `}}` for
templating variables. This can be done by placing a directive at the top of your template that
is consumed by Ansible. For instance, to have `[%` and `%]` used instead of `{{` and `}}`
by Ansible at deploy time, the file could start with:

```
#jinja2:variable_start_string:'[%' , variable_end_string:'%]'
```

In this case, variables wrapped by `[%` and `%]` are expanded by Ansible and use the Ansible
environment and `{{` and `}}` are reserved for Galaxy templating.

Alternatively, Galaxy can be configured to use a custom template on a per-configuration
object basis by setting the `template_start` and/or `template_end` variables.

The following template chunk shows how to override the templating Galaxy does for a
particular object store configuration. Similar templating overrides work for file source
plugin templates.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/templating_override.yml
:language: yaml
```

- https://github.com/ansible/ansible/pull/75306
- https://stackoverflow.com/questions/12083319/add-custom-tokens-in-jinja2-e-g-somevar

## Jinja Template Reference

Galaxy configuration file templating uses [Jinja](https://jinja.palletsprojects.com/en/3.0.x/templates/) to template values and connect inputs, configuration, and the runtime environment
into concrete configuration YAML blocks.

Jinja is fairly straight forward to learn but this document provides tons of examples and
one can probably adapt them to whatever you're interested in building without really needing
to dig deeply into Jinja. However, this section does outline what Galaxy does inject into the
Jinja environment to serve as a reference.

Even the most exotic configurations will likely only scratch the surface of what Jinja
allows and implements. The only relevant Jinja documentation you'll need in these cases
is probably just those documents on [variables](https://jinja.palletsprojects.com/en/3.0.x/templates/#variables), [filters](https://jinja.palletsprojects.com/en/3.0.x/templates/#filters),
and the [list of builtin filters](https://jinja.palletsprojects.com/en/3.0.x/templates/#list-of-builtin-filters).

### `variables`

This is a typed dictionary object is populated with user supplied values defined via the the `variables` section of the configuration template and filled in by the user when they
created a new object store or file source.

For information on adding validation constraints to template variables, see the [Template Variable Validators](#template-variable-validators) section.

### `secrets`

This is a dictionary of strings populated with user supplied secrets defined via the the `secrets` section of the configuration template and filled in by the user when they
created a new object store or file source.

A deep dive into these can be found in the [User Secrets](#user-secrets) section of this document.

### `environment`

This dictionary object is populated with admin-supplied values defined via the the `environment`
section of the configuration template.

A deep dive into these can be found in the [Admin Secrets](#admin-secrets) section of this document.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/admin_secrets_with_defaults.yml
:language: yaml
```

### `user`

This dictionary object exposes information about user configuring and using a target template
configuration. These values are populated from the `galaxy_user` table of the Galaxy database.
The current properties exposed include:

| Key        | Description                                               |
| ---------- | --------------------------------------------------------- |
| `username` | string corresponding the username of the Galaxy user      |
| `email`    | string corresponding the email of the Galaxy user         |
| `id`       | integer primary key of user object in the Galaxy database |

The simple example of project scratch storage used to describe these concepts made
use the Galaxy user's username to generate unique paths.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/simple_example.yml
:language: yaml
```

### `ensure_path_component`

This [Jinja filter](https://jinja.palletsprojects.com/en/3.0.x/templates/#filters)
will fail template evaluation if the value it is applied to is not
a simple directory name. If it contain `..` or `/` or in some other way might
be used to attempt path exploitation of cause odd path-related bugs. This is
useful when producing paths for `disk` object stores or `posix` file sources.

When taking inputs from users, setting the type of `path_component` instead of
`string` allows the client to validate potential issues way before this point,
but many path components might be built from environment variables or usernames
or sources like this that are not explicitly user inputs.

An example of an object store template that uses this is the simple scratch example
that was used to introduce concepts at the start of the object store template
documentation above.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/simple_example.yml
:language: yaml
```

### `asbool`

This [Jinja filter](https://jinja.palletsprojects.com/en/3.0.x/templates/#filters)
will use Galaxy configuration style logic to convert string values into boolean ones.

When taking inputs from users, setting the type of `boolean` is sufficient to ensure
a variable is boolean, but "secrets" and environment variables and many other things
are likely to be of type string but should be used in a template that expects boolean
values.

An example of an object store template that uses this is `secure` environment parameter
on the simple minio example.

```{literalinclude} ../../../lib/galaxy/objectstore/templates/examples/minio_example.yml
:language: yaml
```

## Template Variable Validators

Template variables can include optional validators to enforce constraints on user input. Validators ensure that users provide valid values when configuring file sources or object stores, providing clear error messages when validation fails.

### Required vs optional template variables and secrets

When defining `variables` and `secrets` in file source (and object store) templates, Galaxy follows **explicit rules**:

- Variables and secrets are **required by default**.
- A variable or secret is optional **only if** `optional: true` is explicitly set.
- Defining a `default` value **does not** make a field optional.
- Default values are applied **only** for variables or secrets marked as `optional: true`.
- Validators are evaluated **only when a value is provided**; omitted optional fields are not validated.
- Default values **are validated** when they are applied (i.e. for `optional: true` fields with a default).

This explicit model avoids implicit behavior and makes template intent clear and predictable.

### Validator Types

Galaxy supports three types of validators that can be applied to template variables:

#### `regex` - Pattern Matching

Validates that a value matches (or doesn't match) a regular expression pattern.

**Parameters:**

- `type`: Must be `regex`
- `expression`: The regular expression pattern to match
- `message`: Error message shown when validation fails
- `negate` (optional): If `true`, validation succeeds when the pattern does NOT match (default: `false`)

**Example:**

```yaml
variables:
  bucket:
    label: Bucket Name
    type: string
    validators:
      - type: regex
        expression: '^(?!\s)(?!.*\s$).*$'
        message: "Bucket name cannot have leading or trailing whitespace"
      - type: regex
        expression: "^.*[^/]$"
        message: "Bucket name cannot end with a slash"
```

#### `length` - String Length Constraints

Validates that a string value's length falls within specified bounds.

**Parameters:**

- `type`: Must be `length`
- `min` (optional): Minimum allowed length (inclusive)
- `max` (optional): Maximum allowed length (inclusive)
- `message`: Error message shown when validation fails

**Example:**

```yaml
variables:
  username:
    label: Username
    type: string
    validators:
      - type: length
        min: 3
        max: 20
        message: "Username must be between 3 and 20 characters"
```

#### `in_range` - Numeric Range Constraints

Validates that a numeric value falls within specified bounds.

**Parameters:**

- `type`: Must be `in_range`
- `min` (optional): Minimum allowed value (inclusive)
- `max` (optional): Maximum allowed value (inclusive)
- `message`: Error message shown when validation fails

**Example:**

```yaml
variables:
  port:
    label: Port Number
    type: integer
    validators:
      - type: range
        min: 1
        max: 65535
        message: "Port must be between 1 and 65535"
```

### Multiple Validators

You can apply multiple validators to a single variable. They are evaluated in order, and the first failing validator will stop validation and return its error message.

**Example:**

```yaml
variables:
  project_name:
    label: Project Name
    type: string
    validators:
      - type: length
        min: 3
        max: 50
        message: "Project name must be between 3 and 50 characters"
      - type: regex
        expression: "^[a-zA-Z0-9_-]+$"
        message: "Project name can only contain letters, numbers, hyphens, and underscores"
```

### Validator Behavior

- Validators are **optional** - variables without validators accept any value (subject to type constraints)
- Validators **skip empty values** - if a variable is optional and the user provides no value, validators are not run
- Validators apply to **both frontend and backend** - validation happens in the UI for immediate feedback and on the server for security
- **Clear error messages** help users understand what went wrong and how to fix it

## Connecting Configuration Templates to Secrets

(user-secrets)=

### User Secrets

Most of the examples in this document use secrets of one kind or another. For instance, in the FTP
example - the password field is a secret.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_ftp.yml
:language: yaml
```

Instead of being saved in the database in plain text, Galaxy will use a configured Vault to store
this data. Check out Galaxy admin documentation on [Storing secrets in the vault](special_topics/vault.md) for descriptions of how to configure
a vault. Most interesting user defined file sources and/or object stores will require a Galaxy Vault.

In this FTP example, a new Vault key will be created for each FTP instance the user creates.
The user file source APIs and management user interface will be responsible for orchestration of
storing and updating secrets. The Vault key for this password will be something like:

```
/galaxy/user/<user_id>/file_source_config/<file_source_instance_uuid>/password
```

Here `user_id` is the primary key of the User object in the database and
`file_source_instance_uuid` is the `uuid` value corresponding to the `user_file_source`
table in the database.

User defined object stores are stored in a similar fashion but at:

```
/galaxy/user/<user_id>/object_store_config/<object_store_instance_uuid>/<secret_name>
```

During the creation of an object store or file source, the secrets will be appended to the generated
form as password fields.

![](config-template-secrets-create.png)

After an object store has been created, a user has the option to edit the settings in the UI.
Most of the settings appear in a simple form - but the secrets are managed and updated
individually in the "Secrets" tab.

![](config-template-secrets-edit.png)

(admin-secrets)=

### Admin Secrets

Administrators may define secrets that are available to all users and aren't parameterized
on a per-instance basis. These secrets can be injected into template instances through Vault
keys or through environment variables.

Each template may optionally define an `environment` key where these can be defined. The
following template entry describes a file source that injects the environment variable
`GALAXY_SECRET_HOME_VAR` into the template as `environment.var` and injects the Vault
key `secret_directory_file_source/my_secret` into the template as `environment.var`.
This template uses these variables to construct a root path for a `posix` file source
but the same secrets could just as easily store cloud keys and configure an S3 object store.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/admin_secrets.yml
:language: yaml
```

If you'd like to make the target secrets optional, default values can also be setup.
The following block demonstrates the same configuration but with default values of
`default_var` for the default `var` value and `default_sec` for the default `sec`
value. These will be used in the target Vault keys are absent or the target environment
variable is not defined at runtime.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/admin_secrets_with_defaults.yml
:language: yaml
```

## OAuth 2.0 Enabled Configurations

[OAuth 2.0](https://oauth.net/2/) has become an industry standard for allowing users
of various services (e.g. Dropbox or Google Drive) to authorize other services (e.g. Galaxy)
fine grained access to the services. There is a bit of a dance the services need to do
but the result can be a fairly nice end-user experience. The framework for configuring
user defined data access templates can support OAuth 2.0.

Galaxy keeps track of which plugin `type`s (currently only file source types) require
OAuth2 to work properly and will take care of authorization redirection, saving refresh tokens,
etc.. implicitly. Such `type`s include `dropbox`, `googledrive`, `onedrive`, and `github`.
Here is the production Dropbox template distributed with Galaxy.

```{literalinclude} ../../../lib/galaxy/files/templates/examples/production_dropbox.yml
:language: yaml
```

OAuth2 enabled plugin types include template definitions that include `oauth2_client_id`
and `oauth2_client_secret` in the configuration (as shown in the following specification
and in the above examples).

![](file_source_dropbox_configuration_template.png)

The above example defines these secrets using environment variables but they can stored in
Galaxy's Vault explicitly by the admin or written right to the configuration files as shown
in the next two examples:

```{literalinclude} ../../../lib/galaxy/files/templates/examples/dropbox_client_secrets_in_vault.yml
:language: yaml
```

```{literalinclude} ../../../lib/galaxy/files/templates/examples/dropbox_client_secrets_explicit.yml
:language: yaml
```

Looking at the configuration objects that get generated at runtime
from these templates though - `oauth2_client_id` and `oauth2_client_secret` no longer
appear and instead have been replaced with a `oauth2_access_token` parameter.
Galaxy will take care of stripping out the client (e.g. Galaxy server) information and
replacing it with short-term access tokens generated for the user's resources.

![](file_source_dropbox_configuration.png)

Normally, a UUID is created for each user configured instance object and this is used
to store the template's explicitly listed secrets in Galaxy's Vault. For OAuth 2.0
plugin types - before user's are even prompted for configuration metadata they are redirected
to the remote service and prompted to authorize Galaxy to act on their behalf when using
the remote service. If they authorize this, the remote service will send an [`authorization
code`](https://oauth.net/2/grant-types/authorization-code/) to `https://<galaxy_url>/oauth2_callback` along with state information
to recover which instance is being configured. At this point, Galaxy will fetch a [`refresh token`](https://oauth.net/2/refresh-tokens/) from the remote resource using the
supplied authorization code. The refresh token is stored in the Vault in key associated with
the UUID of the object that will be created when the user finishes the creation process.
Specifically it is stored at

```
/galaxy/user/<user_id>/file_source_config/<file_source_instance_uuid>/_oauth2_refresh_token
```

Here is the prefix at the end of `_` is indicating that Galaxy is managing this instead of
it being listed explicitly in a `secrets` section of the template configuration like the
explicit Vault secrets discussed in this document.

Galaxy knows how to fetch an [`access token`](https://oauth.net/2/access-tokens/) from this
refresh token that is actually used to interact with the remote resource. This is the property
`oauth2_access_token` that is injected into the configuration object shown above and passed
along to the actual object store or file source plugin implementation.
