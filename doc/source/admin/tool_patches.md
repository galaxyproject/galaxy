# Tool Patches

Galaxy can patch installed tools when it loads them. A tool patch is a small declarative edit to a tool's XML for one tool version, such as a changed command line. Galaxy applies it in memory, after macro expansion. The tool's files on disk and its version stay unchanged. Patches come in **collections**, directories of patch files that Galaxy reads at startup.

Tool patching is off until you list a collection. The Galaxy project maintains a public collection at [galaxyproject.github.io/tool-patches](https://galaxyproject.github.io/tool-patches/#/). That site covers what the collection contains, how to install it, and the patch file format. This page covers the Galaxy side: configuring collections, choosing what may apply, and checking what applied.

## Adding a collection

1. Put the collection somewhere every Galaxy process can read, for example by cloning [galaxyproject/tool-patches](https://github.com/galaxyproject/tool-patches) to `/srv/galaxy/tool-patches`.
2. List it in `galaxy.yml`:

   ```yaml
   galaxy:
     tool_patch_paths:
       - /srv/galaxy/tool-patches
   ```

3. Restart every Galaxy process: web, job handlers and Celery workers. Galaxy reads collections once per process, so updating a collection (a `git pull`, say) also takes a restart.

With the cached toolbox (see [Tool Source Storage](tool_source_storage.rst)), running `populate_store.py` after a collection change doesn't replace the restart: the next toolbox reload of a process that has not restarted undoes it. A read-only tool source store is used as published, so its tools keep the patches they were built with whatever `tool_patch_paths` lists.

On startup each process logs one line per collection it loaded:

```
tool patches: loaded collection <name> <version> from /srv/galaxy/tool-patches
```

Galaxy doesn't start when it can't read a listed collection: starting without it would leave every tool it protects unpatched. The error says which collection and why:

```
tool patches: can't read collection /srv/galaxy/tool-patches: <reason>. Fix it or remove it from tool_patch_paths.
```

The usual reasons are a wrong path, missing read permission, or a collection written for a later Galaxy (`unsupported format_version`). For that last one, upgrade Galaxy or go back to an earlier version of the collection.

When Galaxy can't read a single patch file, it logs an error naming the file and still loads the rest of the collection.

### Tools Galaxy refuses to load

Galaxy doesn't load a tool when it can't read the patch file that applies to it and the file may hold a security change. Loading the tool without the patch would leave it usable but unprotected. Users can't run the tool, and other versions of it aren't affected. Each process logs the reason, and admins also see it under *View Error Logs* on the admin page:

```
tool patches: <owner>/<repo>/<tool_id>/<version> is not loaded: Galaxy can't read <patch_file> in <collection> <collection_version>, which may hold a security patch for it. Update the collection, or upgrade Galaxy if the collection is for a later release, then restart Galaxy.
```

With `use_cached_toolbox`, only the process that indexes the tools reports a refused tool, when it indexes them. Processes that find an up-to-date index don't repeat the reason, but the tool isn't loaded in them either.

An earlier error about the same file says what Galaxy couldn't read. To get the tool back, do one of these and restart Galaxy:

- Upgrade Galaxy, if the collection was written for a later release.
- Only restart, if the collection changed while Galaxy was running.
- Update the collection, or report the file to it if the file is broken.
- List your own collection first, with a file for that tool.

A restarted job handler also fails the refused tool's unfinished jobs, including ones that are already running, with "This tool was disabled before the job completed". If your job handlers are separate processes, restart a web process first after updating a collection, and look for this error in its log before you restart the handlers.

A file that says it holds only `compat` or `python2to3` changes doesn't stop the tool by itself: Galaxy loads the tool without them. The exception is a file that keeps a later collection's security patch off the tool. Galaxy then refuses the tool, and the error names both files.

### Several collections

`tool_patch_paths` is ordered. For each tool version, the first listed collection that has a file for that tool supplies its patch, and later collections' patches are ignored for that tool (their [checks](#checks) still run). To override the project's patch for one tool, put your own collection first. Any file for the tool counts, even one that doesn't apply to the installed tool, so such a file keeps a later collection's patch off that tool. If Galaxy can't read the first collection's file, the tool [may not load](#tools-galaxy-refuses-to-load), and Galaxy doesn't use a later collection's file instead. When the first collection's file gives no patch state at all (it is for another changeset, say), Galaxy loads the tool unpatched, logs a warning (`tool patches: ... loads unpatched: ... shadows ...`), and the tool API lists each later collection's file for the tool that loads as `shadowed`. Relative paths resolve against Galaxy's `config_dir`, the directory that holds `galaxy.yml` by default. The entry `builtin` names a collection packaged with Galaxy, which holds no patches in this release.

## Release gating

A compatibility (`compat`) change records the first Galaxy release series that needs it, for the whole file or for one change. On an older Galaxy, Galaxy leaves those changes out, and when it leaves out every compat change in a file, the file's `compat` patch state is `skipped`. A server can therefore list the collection ahead of an upgrade. Other kinds of change in the same file, such as security fixes, aren't tied to a release and apply as usual.

## Choosing which patches apply

Two options limit which patches Galaxy applies. A patch over either limit is not applied, and its patch state becomes `advisory` with a code saying why.

| Option | Default | Effect | Advisory code |
|---|---|---|---|
| `tool_patch_reproducibility` | `ordinary_inputs` | The highest reproducibility impact allowed, from lowest: `identical`, `rejects_inputs`, `unusual_inputs`, `ordinary_inputs`. Each patch file declares its level. | `reproducibility_above_cap` |
| `tool_patch_dependency_changes` | `true` | Whether a patch may change a tool's dependencies (packages or containers). | `dependency_changes_disabled` |

A patch at `identical` leaves job outputs byte-identical, so every setting allows it. A tool's dependencies are the packages and containers it runs with: the `requirement` and `container` elements of its `requirements`. The `resource` and `credentials` elements of `requirements` are not dependencies. A patch changes a tool's dependencies when one of its changes selects, adds or removes a `requirements`, `requirement` or `container` element; a change to a parameter named like one (`container_type`, say) doesn't count. The full descriptions are in [Configuration Options](options.rst).

## Checks

A patch file with security changes can also carry checks: what must be absent from, or present in, the loaded tool once the problem its patch fixes is gone. Unlike patches, checks come from every listed collection with a file for the tool, including shadowed collections and files Galaxy couldn't apply. They run on the tool as Galaxy finally loads it, after patching and macro expansion, whatever fixed it or left it unfixed: that collection's patch, your own collection listed first, an edit of the tool, or an upgrade.

When a collection's check fails, the problem its patch fixes is still present in the loaded tool, and the tool gets the patch state `exposed`, naming that collection, its patch file and the failing checks' reasons. Galaxy still loads the tool and runs its jobs as usual, and each process logs one warning per tool:

```
tool patches: <owner>/<repo>/<tool_id>/<version> is exposed: <collection> <collection_version> <patch_file> fails "<reason>"
```

To clear it, get the fix onto the tool: list that collection before the one that shadows it, or fix your own collection's file for the tool; upgrade the tool to a version with the fix; or fix the tool some other way. A `mismatch` whose checks pass means the tool was fixed some other way. How checks are written is part of the [patch file format](https://galaxyproject.github.io/tool-patches/#/docs/format).

## Checking what applied

The outcome for each patched tool is its **patch state**:

| State | Meaning | What to do |
|---|---|---|
| `applied` | Galaxy applied the patch. | Nothing. |
| `already_applied` | The installed tool already contains the fix (for a removal, see below). | Nothing. |
| `mismatch` | The installed tool's content differs from what the patch was written for, so it loads unpatched. | Update the repository to its latest installable revision at that version. If it persists, report it to the collection. |
| `skipped` | Every compat change in the file is for a later Galaxy release (see [Release gating](#release-gating)). | Nothing. |
| `advisory` | Nothing was applied. Either a policy limit held the patch back, or the collection has an advisory for this tool version instead of a patch. | Follow the advisory's message, which may ask you to raise a limit or upgrade the tool. |
| `exposed` | A collection's check found the problem its patch fixes still present in the loaded tool (see [Checks](#checks)). The tool loads as usual. | Get that collection's fix onto the tool, upgrade the tool, or fix it otherwise. |
| `shadowed` | An earlier collection supplies this tool's patch but its file gave no patch state (it is for another changeset, say), so this later collection's file was not applied (see [Several collections](#several-collections)). | Fix or remove the earlier collection's file, or reorder `tool_patch_paths`. |

A change that removes an element names that element and a selector for it, and the selector must find only the elements to remove. The change reads as already applied only when its selector finds nothing in the installed tool. When the selector finds an element that differs from the one to remove (an edited copy of it, or another element that a broader selector also finds, which would still be there after the removal), the patch is a `mismatch`. A selector that finds nothing reads as already applied, even when it never matched the tool.

Galaxy applies a patch file's changes one kind at a time: `python2to3` first, then `security`, then `compat`. A later kind must leave the earlier kinds' changes as they are, including changes the installed tool already has. When its changes would stop an earlier kind's change from reading as applied (by taking it out, altering it, or adding a second copy of its new text, say), the later kind is a `mismatch` and is left out, and the earlier changes stay. Report such a file to the collection. A later kind may add or remove other elements that an earlier change's selector also matches, as long as that change still reads as applied. A removal reads as applied only while its selector finds nothing, so a later kind that adds an element the selector finds is a `mismatch`.

Galaxy logs each state as the tool loads: `applied` at info level (as a warning while the patch file's advisory is still open), `mismatch` and `advisory` as warnings, and the others at debug level; an `exposed` tool also gets the warning described in [Checks](#checks). The lines start with `tool patches:` and name the tool (by Tool Shed owner, repository, tool id and version), the collection and the patch file:

```
tool patches: <owner>/<repo>/<tool_id>/<version> compat patch applied from galaxyproject/tool-patches:patches/<owner>/<repo>/<tool_id>/<version>.yml
```

Admins also see the states in the tool API. `GET /api/tools/{tool_id}` adds a `patches` list for a patched tool, with one entry per kind of change the patch file makes and one per `exposed` or `shadowed` file, giving `state`, `kind`, the `collection` and patch file `path` the entry comes from, any `advisory`, and any later collections the supplying collection `shadowed`. For a patch file with checks, `checks` is `passed` or `failed` and `failed_checks` lists the failing checks' reasons. Other users never see `patches`.

The patch file named by `path`, inside the collection, says what the patch changes and which jobs it affects.

## Jobs and reproducibility

A patched tool keeps its version, so jobs run before and after a patch show the same tool version. Galaxy does not record on a job whether a patch applied. The job cache treats patched tools like any other tool, and a cached job from before a patch can be reused. Removing a collection from `tool_patch_paths` and restarting returns every tool to its installed content, except tools from a read-only tool source store, which keep the patches they were built with.

## Further reading

- [The tool-patches collection](https://galaxyproject.github.io/tool-patches/#/): what it patches and why, and how to install it.
- [Patch file format](https://galaxyproject.github.io/tool-patches/#/docs/format): how a patch file is laid out, keyed and evaluated into a patch state.
- [Configuration Options](options.rst): `tool_patch_paths`, `tool_patch_reproducibility` and `tool_patch_dependency_changes`.
