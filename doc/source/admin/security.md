# Security considerations

## Protect Galaxy against data loss due to misbehaving tools

Tools have access to the paths of input and output data sets which are stored in
``file_path``. If tools use reference data stored in data tables, they have access also to data in
``tool_data_path`` and ``shed_tool_data_path`` (plus data referred in hand
crafted loc files and refgenie configuration). 

By default the credentials used for running tools are the same as for running
Galaxy. Thus it is possible that a tool modifies data in Galaxy's ``file_path``.
Examples of such potential changes are:

- Creation of additional files, e.g. indices, which is a problem for cleaning up data, because Galaxy does not know about these files.
- Removal of tool input or output files. This will create problems with other tools using these datasets (note that most tool repositories use CI tests to avoid this, but the problem may still occur).

Note that a tool only knows the paths to its inputs and outputs, but if using the default configuration for other paths (e.g. the configuration directory) also these paths can be calculated and accessed.

There are three approaches to protect Galaxy against these risks:

- Configure Galaxy to run jobs in a container and enable ``outputs_to_working_directory``. Then the tool will execute in an environment that allows write access only for the job working dir. All other paths will be accessible read only. 
- Use [Pulsar](https://pulsar.readthedocs.io/) to stage inputs and outputs.
- If containers and Pulsar are not an option, it is possible to use different credentials for running tools. This can be configured using the ``real_system_username`` config variable. Note that you also need to enable ``outputs_to_working_directory`` when enabling ``real_system_username``. Furthermore, check that files in directories like ``file_path`` and ``tool_data_path`` are writable only by the user running Galaxy. 

More information on pulsar configuration can be found in the [job configuration](jobs.md) documentation, and the other two are explained in [using a compute cluster](cluster.md).

## Cross-origin requests (CORS)

A web page on another site can read a response from Galaxy only if Galaxy sends CORS headers with it. Two options control this.

### Routes that any site can call

`anonymous_cors_routes` lists groups of API routes that Galaxy opens to pages on any site. Galaxy never allows credentials on these routes, so a page reads only what a user who is not logged in can read.

| Group | Routes | Used by |
|---|---|---|
| `landings` | `POST /api/workflow_landings`, `/api/tool_landings`, `/api/data_landings`, `/api/file_landings` | Sites that send a user to Galaxy with a workflow, a tool or data. |
| `dataset_bytes` | `GET` and `HEAD` on `/api/datasets/{id}/display` and `/api/datasets/{id}/metadata_file`, and the same routes below `/api/histories/{history_id}/contents/{id}` | Genome browsers on other sites (igv.js, JBrowse) that read a dataset and its index. |

Both groups are on by default. To turn a group off, remove it from the list:

```yaml
galaxy:
    anonymous_cors_routes: landings
```

Remove `dataset_bytes` if users can reach Galaxy only from a private network. If you keep it, a public web page that a user opens inside that network can read each dataset that does not require a login.

### Sites that can call the whole API

`allowed_origin_hostnames` lists the sites that can call every API route. When you set it, Galaxy rejects each CORS preflight request from a site that is not in the list. This includes preflight requests to the routes in `anonymous_cors_routes`. Requests that the browser sends without a preflight still work on those routes.

### nginx

If nginx serves datasets with `X-Accel-Redirect`, it drops the CORS headers that Galaxy sets. Add them back in the `/_x_accel_redirect/` location as shown in [Sending files with nginx](nginx.md).
