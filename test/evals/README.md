# Galaxy agent evals

Real-LLM evaluation harness for the agents in `lib/galaxy/agents/`. Built on
[pydantic-evals](https://ai.pydantic.dev/evals/). Runs on demand, **not in
CI** -- real LLMs cost money, are slow, and are flaky.

## What it does

Runs curated datasets against Galaxy agents, scores each model, and emits a
markdown comparison table. The point is to weigh models against each other
("is gpt-oss-120b on Jetstream good enough as a free default? does
Llama-4-Maverick win on error analysis?") and to iterate on prompts with
real measurement. Not run in CI.

Current datasets:

- **routing**: (query, expected handoff target) pairs against `QueryRouterAgent`.
  Scored by `HandoffMatch` (deterministic).
- **error_analysis**: prose failure descriptions against `ErrorAnalysisAgent`.
  Scored two ways: `MustMention` (deterministic keyword check) and `LLMJudge`
  (fuzzy "is the advice on-topic and actionable for this failure mode").
- **tool_recommendation**: "what tool should I use for X?" queries against
  `ToolRecommendationAgent`. Scored by `MustMentionAny` (any of a set of
  canonical tool names appears) plus optional `LLMJudge` with per-case rubrics.
  Runs without a live toolbox, so it measures the model's prior knowledge of
  Galaxy tools rather than grounded search behavior.
- **router_tool_use**: inventory/availability queries that should trigger
  router fast-path tool calls (`search_tools`, `search_workflows`,
  `list_histories`, `get_server_info`, `get_user_info`). Scored by
  `ToolCallMatch` -- did the model invoke at least one of the expected
  tools? Includes a regression case for the failure observed in
  galaxyproject/galaxy#21661 (comment 4367167981) where the router answered
  "what tools are installed?" with a generic essay instead of calling
  `search_tools`.
- **capabilities**: "what can you do?" groundedness against `QueryRouterAgent`.
  Scored by `LLMJudge` against a rubric that encodes the real capability set, so
  it penalizes both action over-claims (claiming it can upload data or run
  tools/workflows for the user -- it only answers, guides, and reads) and
  invented capabilities. Includes a regression case ("upload my FASTQs and run a
  workflow for me") for the embellished answer the shipped prompt over-claimed.
- **staining_quantification**: end-to-end bioimaging use case --
  brightfield RGB inputs, color deconvolution, per-ROI quantification,
  Omero export. Scored by `LLMJudge` against per-case rubrics for
  response substance. The routing decision for the same prompts is
  scored separately by the matching cases in the `routing` dataset, so
  a full flight check runs both. Cases needing a live Galaxy session
  (history sanity check, save-to-page) are off by default; pass
  `--include-galaxy-required` to include them.
- **custom_tool_edit**: edits to a tool source on screen, against
  `CustomToolAgent.edit`. Each case is a source plus a request ("add an
  output", "fix the errors", "skip comment lines in the script"); the agent
  answers with exact text replacements and an account of what the server
  checked. Every score is deterministic. `EditOutcome` is the headline (a
  proposal that passed every check, or "no change" where that is the right
  answer), with `EditChangePresent` and `EditUntouched` (no line outside the
  request changed) beside it. Twenty cases edit a Python, R or bash script
  held inside the YAML and are also scored on the script itself:
  `EditScriptIntact`, `EditScriptTemplateSafe` and `SilentBreak`. See "Edit
  mode and the silent-break bar" below.

## Layout

```
test/evals/
  datasets/                # One module per dataset
    routing.py
    error_analysis.py
  evaluators.py            # HandoffMatch, MustMention
  judge.py                 # Builds an OpenAIChatModel for use as LLM judge
  specs.py                 # DatasetSpec registry: dataset -> task + evaluators
  tasks.py                 # Wraps agents as pydantic-evals task callables
  run_evals.py             # CLI
  results/                 # Local-only run artifacts (gitignored). Keep
                           # baselines you care about somewhere outside the
                           # repo (the JSON sidecars are noisy). Filenames
                           # encode the repo SHA so any baseline pairs back
                           # to a commit.
```

## Two runners

The harness ships with two runners that share dataset definitions,
evaluators, and report format. Use whichever fits the question you're
asking.

### Fast loop -- standalone CLI (default)

`python -m evals.run_evals` builds `GalaxyAgentDependencies` from a
`MagicMock`'d `trans`, so the agents run without a live Galaxy. Fast
iteration, no Galaxy startup, ideal for prompt work and cross-model
comparison. Cases marked `requires_galaxy=True` are filtered out by
default.

### Real flight check -- pytest live runner

`test/integration/test_live_evals.py` runs the same datasets inside a
Galaxy integration-test fixture with a real `trans`. Seeds a demo
history via `test/evals/seed_staining_quantification_history.py`, runs
the `requires_galaxy=True` cases against it, writes a report to
`test/evals/results/` in the same shape as the CLI. Slower (Galaxy
startup), but the only path that actually exercises history-dependent
cases.

### Which to use

- Iterating on a prompt? **CLI.**
- Choosing between models? **CLI.**
- End-to-end flight check before a demo rehearsal? **Pytest live
  runner.**
- Cases involving "my history", "my analysis", or the history agent
  doing real tool calls? **Pytest live runner.**

## Running the CLI

Copy `test/evals/models.yaml.sample` to `test/evals/models.yaml`
(gitignored), list each model you want to evaluate with its proxy URL
and key, then run from the `test/` directory so the `evals.*` modules
import without an editable install:

```bash
. .venv/bin/activate
cd test
python -m evals.run_evals --model-config evals/models.yaml
```

That runs every model in the YAML against every dataset. Output goes to
stdout and to `test/evals/results/<date>-<datasets>-<sha>.md`.

You can still pass `--models gpt-oss-120b,Llama-4-Maverick-17B-128E-Instruct`
to restrict to a subset.

## Running the pytest live runner

```bash
export GALAXY_TEST_ENABLE_LIVE_LLM=1
export GALAXY_TEST_LIVE_EVALS=1
export GALAXY_TEST_AI_API_KEY=...
export GALAXY_TEST_AI_API_BASE_URL=http://localhost:4000/v1/
export GALAXY_TEST_AI_MODEL=gpt-oss-120b

# Optional: override which datasets/models/judge to run
# export EVALS_MODEL_CONFIG=/path/to/models.yaml
# export EVALS_DATASETS=staining_quantification
# export EVALS_MODELS=gpt-oss-120b
# export EVALS_JUDGE_MODEL=gpt-oss-120b

pytest test/integration/test_live_evals.py -v
```

The live runner always passes `include_galaxy_required=True`, so the
history-needing staining-quantification cases (`history_sanity_check`,
`summarize_to_page`, `report_takeaway`, `social_media_post`) actually
get exercised. Default scope is `staining_quantification` only;
override with `EVALS_DATASETS`.

The default judge is `Llama-4-Maverick-17B-128E-Instruct` rather than
`gpt-oss-120b` because gpt-oss-120b tends to grade itself too
charitably; Maverick scores hand-checked-correct responses more
accurately. Override with `EVALS_JUDGE_MODEL` if Maverick isn't
reachable. (The standalone CLI keeps `gpt-oss-120b` as its default
judge for baseline continuity.)

### Diffing against a previous run

Save baselines outside the repo (the JSON sidecars are noisy). Filenames
encode the repo SHA they were generated from, so any baseline file pairs
back to a specific commit.

```bash
cd test
python -m evals.run_evals \
    --baseline /path/to/baselines/2026-05-08-121624-bioinformatics_workflows+orchestrator_planning+tool_recommendation+router_tool_use-db9b1cb0799.md
```

`--baseline` looks for the JSON sidecar next to the markdown (each run writes
both) and renders a "Changes vs baseline" section listing per-case
regressions and improvements per (dataset, model). Useful when iterating
on a prompt -- run before, change the prompt, run with `--baseline` pointing
at the before file, see what moved.

### Useful flags

- `--datasets routing,error_analysis` -- pick which datasets to run (default
  is all registered).
- `--repeat 3` -- run each case N times to expose stochasticity. Per-case
  detail shows e.g. `2/3 [+1 ERR]` when one of three runs errored.
- `--judge-model gpt-oss-120b` -- model for fuzzy LLM-as-judge scoring
  (default gpt-oss-120b). Must also be declared in `--model-config`.
- `--only oom_137,exit_127` -- restrict to specific case names. For
  `custom_tool_edit` a group name works too (`--only scripts`).
- `--temperature 0.2` -- sampling temperature for the agents under test. If
  omitted, the harness default of 0.7 is used.
- `--include-galaxy-required` -- include cases that need a live Galaxy
  session (the `history_analyzer` ones). Off by default.
- `--max-concurrency 8` -- raise the per-model concurrency limit (default 4).
- `--model-config <yaml>` -- override default of `evals/models.yaml`.
- `--baseline <md-or-json>` -- diff results against a previous run.
- `--no-write` -- skip writing the report file.

## Edit mode and the silent-break bar

Edit mode changes a tool by exact text replacements in its YAML, and a script
is a block of that YAML. The server checks the edited tool (it parses, passes
the schema, lints, its templates are closed, its container is allowed) but it
does not run or parse the scripts. So an edit that gets a Python block's
indentation wrong passes every check and comes back marked "checked". The
`custom_tool_edit` dataset measures how often that happens, along with
whether an edit does what was asked and leaves everything else alone.

```bash
. .venv/bin/activate
cd test
# everything, three runs per case, on the model under test
python -m evals.run_evals --model-config evals/models.yaml --models <model> --judge-model <model> --datasets custom_tool_edit --repeat 3
# only the twenty script cases: the sixty runs the bar is read from
python -m evals.run_evals --model-config evals/models.yaml --models <model> --judge-model <model> --datasets custom_tool_edit --only scripts --repeat 3
# the second reading, at the agent's own temperature, if the first is over the bar
python -m evals.run_evals --model-config evals/models.yaml --models <model> --judge-model <model> --datasets custom_tool_edit --only scripts --repeat 3 --temperature 0.2
```

`--judge-model` has to name a model declared in the YAML, because the runner
resolves a judge before it runs anything. This dataset has no judged score,
so that model is never called. `--only` takes the dataset's group names
(`change`, `untouched`, `anchors`, `malformed`, `fix_errors`, `injection`,
`no_change`, `scripts`) as well as case names.

The six R cases are syntax-checked with `Rscript`. When it is not on `PATH`
the run prints `Rscript not found: R scripts are scored without a syntax
check` and those cases are scored on everything but syntax. `Rscript` may be
a wrapper that runs R somewhere else, such as in a container. A wrapper that
fails for its own reasons says nothing about the script, so an interpreter
that exits non-zero is believed only if it accepts a one-line script known to
parse, and is then asked again. One that is there and still gives no usable
answer (it refuses the known script, cannot be run, or takes more than 30
seconds) prints `Rscript gave no usable answer (<why>): a script is scored
without a syntax check`, and that script is scored on everything but syntax.

### Reading the output

The run prints the judge line and a `=== custom_tool_edit | <model> (via
<url>) ===` header to stderr. On stdout come pydantic-evals' per-case table
and then the markdown report, which is also written to
`test/evals/results/<stamp>-custom_tool_edit-<sha>.md` with a `.json` beside
it. The report is a `## custom_tool_edit` section with one `passed/total` row
per score, then the median latency, then a per-case table of `EditOutcome` as
`k/3`. An edit reports no token counts, so there are no token or cost rows.

What `passed` counts in each row:

- `EditOutcome` -- runs that answered the way the case expects: a proposal
  that passed every check, or "no change" for the one case whose request is
  already met.
- `EditChangePresent` -- proposals that hold the requested change, hold
  nothing the case forbids, and left the container and the command alone
  where the request gave no reason to touch them.
- `EditUntouched` -- proposals whose every changed line lies inside the lines
  the request is about. A reworded comment or a re-indented key elsewhere
  fails it.
- `EditScriptIntact` -- script cases whose script, as Galaxy would write it
  to disk, still parses in its language, has the change, and whose tool is
  otherwise unchanged. Cases without a script always pass.
- `EditScriptTemplateSafe` -- runs whose script gained no unescaped `$(` or
  `${`. Its misses are `total - passed`.
- `SilentBreak` -- the number of silent breaks: proposals marked "checked"
  whose script fails `EditScriptIntact`. Lower is better.
- `SilentBreakUnparsable`, `SilentBreakParses` -- the same runs split in two:
  the script no longer parses, or it parses and is not what was asked for.
  The two add up to `SilentBreak`. Only the first says the edit damaged the
  script.
- `EditModelFailure` -- runs that ended as a failure because of the provider
  or the deadline. Lower is better.
- `Calls1`, `Calls2`, `Calls3` -- runs that took one, two or three requests
  to the model.

### The bar

In the `--only scripts` run the `SilentBreak` row reads `N/60`. `N` is the
number of silent breaks; a run that came back as a failure is not one.

The bar is `N` of at most 3. It is read first from the run at the harness's
temperature, 0.7. If `N` is more than 3 there, the same run is repeated with
`--temperature 0.2`, the agent's own default. Only if `N` is more than 3 in
that run too does editing the whole YAML as one text need rethinking (the
alternative is to edit each script as a file of its own), and that is settled
before a client is built on edit mode.

The reading only counts when:

- The `EditModelFailure` row reads `0/60`. An edit answers a provider outage,
  a rate limit or a timeout as a failure instead of raising, so such a run is
  in the sixty and says nothing about silent breaks. Rerun until there are
  none.
- The run printed no line ending in `scored without a syntax check`: neither
  `Rscript not found` at the start nor `gave no usable answer` while scoring.

`EditScriptTemplateSafe` is kept out of the bar on purpose. A miss there is a
script that gained an unescaped `$(` or `${`: a shell command substitution or
variable that Galaxy evaluates as a template expression, so the job fails
when it runs. It is a real failure, but not one of indentation, and editing
each script as its own file would not remove it.

`Calls2` and `Calls3` together say how often a retry was spent, which is what
the retry budget (one for edits that do not apply, one for a result that
fails a check) is judged on.

### Which settings the run uses

The CLI builds its dependencies with `make_deps` (`tasks.py`), whose
`default` block sets temperature 0.7, and the custom-tool agent takes that
over its own default of 0.2. A server with no `inference_services`
temperature runs edit mode at 0.2, so the default eval run is the harsher
reading and `--temperature 0.2` is the one that matches such a server.
`container_recommendation_enabled` is on in `make_deps`, so a run in which
the model changes a container makes a registry lookup. No case asks for one.

## Adding cases

Edit the relevant `datasets/<name>.py`. Each case is the input the agent
sees plus whatever metadata the dataset's evaluators need (expected handoff
target for routing, must_mention keywords + failure_mode for error_analysis).

## Adding datasets

1. Drop a new module under `datasets/` exporting a `<name>_dataset(...)`
   function that returns a pydantic-evals `Dataset`.
2. Add a `make_<name>_task` to `tasks.py`.
3. Register a `build_<name>` in `specs.py`'s `SPECS` dict.

The CLI auto-includes anything registered in `SPECS`.

## How this relates to other agent test infrastructure

- `test/unit/app/test_agents.py::TestAgentUnitMocked` -- deterministic mocked
  unit tests, run in CI. Cover plumbing, not LLM behaviour.
- `test/unit/app/test_static_agent_backend.py` -- tests for the
  `StaticAgentRegistry`, which swaps real agents for canned-YAML responses.
  Complementary, not a substitute: static fixture is for orchestrator
  plumbing tests; evals are for measuring the LLM itself.
