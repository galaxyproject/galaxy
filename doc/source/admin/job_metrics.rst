.. _job_metrics:


Collecting Job Metrics
======================

Galaxy can collect various metrics about jobs that it runs. The metrics that can be collected depend on which plugins
(described in this section) are enabled. Two ``galaxy.yml`` configuration options control the job metrics plugin
configuration:

1. ``job_metrics``: Inline global configuration of job metrics plugins
2. ``job_metrics_config_file``: Path to a standalone metrics configuration file. Prior to Galaxy 23.2, this was the only
   way to configure job metrics plugins. It defaults to ``<config_dir>/job_metrics_conf.xml`` for legacy reasons, but
   using the XML syntax is discouraged, YAML (the syntax is the same as ``job_metrics``) is preferred.

If the ``job_metrics_config_file`` exists, it overrides anything configured in ``job_metrics``.

Default Job Metrics Configuration
---------------------------------

If no configuration is specified, the default is to load only the ``core`` plugin:

.. code-block:: yaml

  - type: core

Available Job Metrics Plugins
-----------------------------

The list of metrics plugins implemented in the code can be found at ``lib/galaxy/job_metrics/instrumenters``. A list of
available plugins and example configurations follows.


core
~~~~

.. code-block:: yaml

    - type: core
      timezone: UTC

The core plugin captures the number of cores allocated to the job (``$GALAXY_SLOTS``), the start and end time of job (in
seconds since epoch) and computes the runtime in seconds.

The optional ``timezone`` option (default: ``null``) controls how times are displayed in the UI. If unset, times are
displayed in server local time. Note that not all values respect daylight savings time; for example, ``US/Eastern``,
``America/New_York``, and ``EST5EDT`` do, whereas ``EST`` does not. Possible values are determined by the server time
zone library and can be listed with the following command:

.. code-block:: shell

    python3 -c 'import zoneinfo; list(map(print, sorted(zoneinfo.available_timezones())))'

The core plugin also records ``resubmission_count``, the number of Galaxy-level job
resubmission events, on every job; the execution attempt number is ``resubmission_count + 1``.
It counts configured ``resubmit`` rules and runner-triggered resubmissions such as Slurm
node-failure recovery, but not scheduler-internal requeues Galaxy never observes -- a
deployment that lets HTCondor requeue on its own will not see those here.

It is recorded on every job but only *displayed* when it is non-zero, since a zero would
otherwise appear on every job's metrics panel. Set ``show_zero_resubmissions`` (default:
``false``) to display it everywhere:

.. code-block:: yaml

    - type: core
      show_zero_resubmissions: true

Display options are read from the default metrics configuration rather than a per-destination
one, because metrics are rendered without reference to the destination the job ran on.

Only jobs that finish after this metric ships record it, so it is absent from the metrics
panel of older jobs rather than shown as zero. The state history it counts is retained
regardless, so the same question can still be asked of those jobs by querying
``job_state_history`` directly.

The core plugin also records ``galaxy_requested_gpus``, the number of GPUs requested for the
job, from ``$GALAXY_REQUESTED_GPUS`` in the job environment. It is a request, not a count of
devices, and may be fractional (``0.25`` for a share of a GPU); ``0`` means no GPUs were
requested. When the variable is unset, or not a non-negative number, nothing is recorded, so the
request is unknown rather than zero. Multiplied by ``runtime_seconds``, it gives GPU-equivalent
time for usage reporting. A recorded zero is not displayed in the job metrics panel.

Total Perspective Vortex releases that support it set the variable from each job's evaluated
``gpus`` value. Without TPV, set it on GPU destinations in the job configuration, or in a dynamic
rule's ``JobDestination``:

.. code-block:: yaml

   execution:
     environments:
       gpu:
         runner: slurm
         env:
           - name: GALAXY_REQUESTED_GPUS
             value: "1"

For jobs run through Pulsar, the variable is recorded once the ``galaxy-job-metrics`` package that
instruments the job script includes it: on the Pulsar server, or in the Pulsar container image for
coexecution runners such as Kubernetes, TES and GCP Batch.

cpuinfo
~~~~~~~

.. code-block:: yaml

    - type: cpuinfo
      verbose: false

The cpuinfo plugin captures the processor count on the system that that job ran on (note that this may differ from the
number of CPUs actually allocated to the job).

The optional ``verbose`` option (default: ``false``) captures details (likely far too much) about each CPU, as found in
``/proc/cpuinfo``.

The cpuinfo plugin works on Linux only.

meminfo
~~~~~~~

.. code-block:: yaml

    - type: meminfo

The meminfo plugin captures the memory information on the system that the job ran on (note that this may differ from the
amount of memory actually allocated to the job).

It has no options.

hostname
~~~~~~~~

.. code-block:: yaml

    - type: hostname

The hostname plugin captures the output of ``hostname`` on the system that the job ran on.

It has no options.

uname
~~~~~

.. code-block:: yaml

    - type: uname

The uname plugin captures the output of ``uname -a`` on the system that the job ran on.

It has no options.

env
~~~

.. code-block:: yaml

    - type: env
      variables:
        - HOSTNAME
        - SLURM_CPUS_ON_NODE
        - SLURM_JOBID

The env plugin captures environment variables set in the job's executing environment.

By default, it captures **all** environment variables, which is likely excessive but may be useful for debugging. The
optional ``variables`` option can be set to a list of variables to capture (if set). For legacy purposes, this can also
be a comma-separated string of variable names.

cgroup
~~~~~~

.. code-block:: yaml

    - type: cgroup
      verbose: false
      version: 2
      params:
        - cpu.stat
        - memory.peak

The cgroup plugin captures values set by `Linux Control Groups (cgroups)
<https://docs.kernel.org/admin-guide/cgroup-v2.html>`_. This is most useful if your jobs run in unique per-job Cgroups
(as Slurm does `if so configured <https://slurm.schedmd.com/cgroups.html>`_).

Both cgroups version 1 (cgroupsv1) and cgroups version 2 (cgroupsv2) are supported, by default metrics will be collected
for whichever version is mounted on the system where the job ran. The optional ``version`` option (default: ``auto``)
can be used to only generate metrics capture commands in the job script for the specified cgroups version (``1`` or
``2``).

By default, only a small set of cgroup parameters will be recorded, the list of which can be found in
``lib/galaxy/job_metrics/instrumenters/cgroup.py`` in the Galaxy code. The optional ``verbose`` option (default:
``false``) can be set to capture all parameters in the ``cpu``, ``cpuacct``, and ``memory`` controllers (cgroups version
1) or ``cpu`` and ``memory`` controllers (cgroups version 2).

It is also possible to specify exactly which cgroup parameters to capture by setting the optional ``params`` option to a
list of parameter names (files in the controller directory) to capture. For legacy purposes, this can also be a
comma-separated string of cgroup parameter names.

``memory.peak`` (cgroups version 2) counts the page cache charged to the job's cgroup. A job that reads or
writes large files fills its memory limit with cache, so its ``memory.peak`` sits near the limit however little
memory the tool itself needs, and is a poor guide for sizing memory allocations. Setting the optional
``sample_interval`` option to a number of seconds (default: ``0``, disabled) starts a background sampler next to
the tool that reads ``memory.current`` minus the ``active_file`` and ``inactive_file`` entries of ``memory.stat``
every ``sample_interval`` seconds, and records the largest value as ``memory.peak_no_file_cache``. This is the
value Slurm reports as ``MaxRSS`` with ``JobAcctGatherParams=no_file_cache``. Being sampled, it can miss spikes
shorter than the interval; ``10`` is a reasonable value. Sampling is only done for cgroups version 2.

.. code-block:: yaml

    - type: cgroup
      sample_interval: 10

The cgroup plugin works on Linux only.

pulsar
~~~~~~

.. code-block:: yaml

    - type: pulsar

The pulsar plugin reports how long Pulsar spent staging a job's files, how many
files it moved and how many bytes, separately for inputs (staged in before the job runs) and
outputs (staged back out afterwards).

It has no options. The transfer figures require Pulsar 0.15.16 or newer; jobs that did not
run on Pulsar record nothing.

The figures cover the transfers Pulsar itself performs. A destination configured so that
*Galaxy* pushes and pulls the files (the ``transfer`` file action rather than
``remote_transfer``) leaves Pulsar with little to do and will report close to zero.

It also records which Pulsar versions a job involved. These are only shown to admins (or
with ``expose_potentially_sensitive_job_metrics``):

``client_version``
    Galaxy's own Pulsar client library (``pulsar-galaxy-lib``).
``target_version``
    The remote Pulsar version Galaxy made its decisions for when submitting the job.
``target_version_source``
    How Galaxy knew ``target_version``: ``remote`` (the remote Pulsar reported it),
    ``destination`` (the environment's ``remote_pulsar_version``), ``container_image`` (a
    published Pulsar staging image), ``client`` (not known, so the client library's version
    stands in and a current Pulsar is assumed), or ``unreported`` (a Pulsar client library
    too old to say). A destination reporting ``client`` can declare its remote's version
    with ``remote_pulsar_version``, once Galaxy's Pulsar client library supports it - see
    `Pulsar's Galaxy configuration documentation
    <https://pulsar.readthedocs.io/en/latest/galaxy_conf.html>`__.
``server_version``
    The Pulsar version that actually ran the job.
``server_version_source``
    How Galaxy learned ``server_version``: ``status`` (reported when the job finished) or
    ``job_files`` (written by Pulsar into the job's files - the only report from polling
    Kubernetes, TES, and GCP Batch runners, whose staging image needs Pulsar 0.15.16 or
    newer for it). Absent if the job never reported it.

A ``target_version`` that differs from ``server_version`` means Galaxy submitted the job for
a Pulsar other than the one that ran it.

Overriding the Global Job Metrics Configuration
-----------------------------------------------

Individual Galaxy job config environments (destinations) can disable metric collection by setting the ``metrics`` parameter on that environment:


.. code-block:: yaml

   execution:
     environments:
       example:
         metrics:
           - type: core
           - type: cpuinfo
           - type: meminfo

Alternatively, a file can be specified:

.. code-block:: yaml

   execution:
     environments:
       example:
         metrics:
          src: path
          path: /srv/galaxy/config/metrics_override.yml

Additional accepted values for ``src`` include ``default`` and ``disabled``.
