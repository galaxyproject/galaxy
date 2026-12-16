"""Scripts for drivers of Galaxy functional tests."""

import functools
import http.client
import json
import logging
import os
import random
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from a2wsgi import WSGIMiddleware
from fastapi import FastAPI
from sqlalchemy.engine import make_url
from starlette.routing import Mount

from galaxy.app import UniverseApplication as GalaxyUniverseApplication
from galaxy.config import default_log_config
from galaxy.model import mapping
from galaxy.model.database_utils import (
    create_database,
    database_exists,
)
from galaxy.model.tool_shed_install import mapping as toolshed_mapping
from galaxy.tool_util.unittest_utils import (
    functional_test_tool_directory,
    functional_test_tool_path,
)
from galaxy.tool_util.verify.interactor import (
    GalaxyInteractorApi,
    verify_tool,
)
from galaxy.tool_util.verify.test_data import TestDataResolver
from galaxy.util import (
    asbool,
    download_to_file,
    galaxy_directory,
)
from galaxy.util.properties import running_from_source
from galaxy.webapps.base.api import build_route_name_index
from galaxy.webapps.galaxy.fast_app import (
    _build_merged_openapi,
    add_galaxy_middleware,
    GalaxyCORSMiddleware,
    include_tus,
    initialize_fast_app as init_galaxy_fast_app,
    XFrameOptionsMiddleware,
)
from galaxy.webapps.galaxy.fast_factory import (
    build_galaxy_web_app as build_galaxy_web_app_bundle,
    FastAppFactory,
    GalaxyWebApp,
)
from galaxy_test.base.api_util import (
    get_admin_api_key,
    get_user_api_key,
)
from galaxy_test.base.env import (
    DEFAULT_WEB_HOST,
    target_url_parts,
)
from .test_logging import logging_config_file

DEFAULT_CONFIG_PREFIX = "GALAXY"
GX_IT_PROXY_STARTUP_TIMEOUT = 60
GALAXY_TEST_FILE_DIR = "test-data,https://github.com/galaxyproject/galaxy-test-data.git"
# Shipped with galaxy-tool-util, so these resolve without a checkout. Each conf sets
# tool_path="${tool_conf_dir}", which points at the directory it is loaded from.
FRAMEWORK_TOOLS_DIR = functional_test_tool_directory()
FRAMEWORK_UPLOAD_TOOL_CONF = functional_test_tool_path("upload_tool_conf.xml")
FRAMEWORK_SAMPLE_TOOLS_CONF = functional_test_tool_path("sample_tool_conf.xml")
FRAMEWORK_DATATYPES_CONF = functional_test_tool_path("sample_datatypes_conf.xml")
MIGRATED_TOOL_PANEL_CONFIG = "config/migrated_tools_conf.xml"
INSTALLED_TOOL_PANEL_CONFIGS = [os.environ.get("GALAXY_TEST_SHED_TOOL_CONF", "config/shed_tool_conf.xml")]
DEFAULT_LOCALES = "en"
TOOL_SEARCH_INDEX_TIMEOUT = 300
DEFAULT_TOOL_TEST_WAIT: int = int(os.environ.get("GALAXY_TEST_DEFAULT_WAIT", 60))

log = logging.getLogger("test_driver")


def tool_shed_test_data() -> str:
    return os.path.join(galaxy_directory(), "lib", "tool_shed", "test", "test_data")


def functional_test_webhooks_dir() -> str:
    return os.path.join(galaxy_directory(), "test", "functional", "webhooks")


# Global variable to pass database contexts around - only needed for the numbered
# Tool Shed tests that assert against the database instead of the API.
install_context = None


def setup_tool_shed_tmp_dir():
    tool_shed_test_tmp_dir = os.environ.get("TOOL_SHED_TEST_TMP_DIR", None)
    if tool_shed_test_tmp_dir is None:
        tool_shed_test_tmp_dir = os.path.realpath(tempfile.mkdtemp())
    # Here's the directory where everything happens.  Temporary directories are created within this directory to contain
    # the hgweb.config file, the database, new repositories, etc.  Since the tool shed browses repository contents via HTTP,
    # the full path to the temporary directroy wher eht repositories are located cannot contain invalid url characters.
    os.environ["TOOL_SHED_TEST_TMP_DIR"] = tool_shed_test_tmp_dir
    return tool_shed_test_tmp_dir


def get_galaxy_test_tmp_dir():
    """Create test directory for use by Galaxy server being setup for testing."""
    galaxy_test_tmp_dir = os.environ.get("GALAXY_TEST_TMP_DIR", None)
    if galaxy_test_tmp_dir is None:
        galaxy_test_tmp_dir = tempfile.mkdtemp()
    return galaxy_test_tmp_dir


def build_logger():
    """Build a logger for test driver script."""
    return log


def ensure_test_file_dir_set():
    """Ensure GALAXY_TEST_FILE_DIR setup in environment for test data resolver.

    Return first directory for backward compat.
    """
    galaxy_test_file_dir = os.environ.get("GALAXY_TEST_FILE_DIR", GALAXY_TEST_FILE_DIR)
    os.environ["GALAXY_TEST_FILE_DIR"] = galaxy_test_file_dir
    first_test_file_dir = galaxy_test_file_dir.split(",")[0]
    return first_test_file_dir


def setup_galaxy_config(
    tmpdir,
    use_test_file_dir=False,
    default_install_db_merged=True,
    default_tool_data_table_config_path=None,
    default_shed_tool_data_table_config=None,
    default_job_config_file=None,
    enable_tool_shed_check=False,
    default_tool_conf=None,
    shed_tool_conf=None,
    datatypes_conf=None,
    update_integrated_tool_panel=False,
    prefer_template_database=False,
    log_format=None,
    conda_auto_init=False,
    conda_auto_install=False,
    use_shared_connection_for_amqp=False,
    allow_tool_conf_override: bool = True,
    allow_path_paste=False,
):
    """Setup environment and build config for test Galaxy instance."""
    # For certain docker operations this needs to be evaluated out - e.g. for cwltool.
    tmpdir = os.path.realpath(tmpdir)
    if not os.path.exists(tmpdir):
        os.makedirs(tmpdir)
    template_cache_path = tempfile.mkdtemp(prefix="compiled_templates_", dir=tmpdir)
    new_file_path = tempfile.mkdtemp(prefix="new_files_path_", dir=tmpdir)
    job_working_directory = tempfile.mkdtemp(prefix="job_working_directory_", dir=tmpdir)

    user_library_import_dir: str | None
    if use_test_file_dir:
        first_test_file_dir = ensure_test_file_dir_set()
        if not os.path.isabs(first_test_file_dir):
            first_test_file_dir = os.path.join(galaxy_directory(), first_test_file_dir)
        library_import_dir = first_test_file_dir
        import_dir = os.path.join(first_test_file_dir, "users")
        if os.path.exists(import_dir):
            user_library_import_dir = import_dir
        else:
            user_library_import_dir = None
    else:
        user_library_import_dir = None
        library_import_dir = None
    job_config_file = os.environ.get("GALAXY_TEST_JOB_CONFIG_FILE", default_job_config_file)
    # Left unset off a checkout so GalaxyAppConfiguration resolves the bundled tools out of
    # galaxy-app; the test webhooks only exist in a checkout.
    tool_path = os.environ.get("GALAXY_TEST_TOOL_PATH")
    if tool_path is None and running_from_source:
        tool_path = "tools"
    webhooks_dir = functional_test_webhooks_dir() if running_from_source else None
    tool_data_table_config_path = _tool_data_table_config_path(default_tool_data_table_config_path)
    default_data_manager_config = None
    for data_manager_config in ["config/data_manager_conf.xml", "data_manager_conf.xml"]:
        if os.path.exists(data_manager_config):
            default_data_manager_config = data_manager_config
    data_manager_config_file = "test/functional/tools/sample_data_manager_conf.xml"
    if default_data_manager_config is not None:
        data_manager_config_file = f"{default_data_manager_config},{data_manager_config_file}"
    master_api_key = get_admin_api_key()
    cleanup_job = (
        "never"
        if ("GALAXY_TEST_NO_CLEANUP" in os.environ or "TOOL_SHED_TEST_NO_CLEANUP" in os.environ)
        else "onsuccess"
    )

    # Data Manager testing temp path
    # For storing Data Manager outputs and .loc files so that real ones don't get clobbered
    galaxy_data_manager_data_path = tempfile.mkdtemp(prefix="data_manager_tool-data", dir=tmpdir)

    if allow_tool_conf_override:
        tool_conf = os.environ.get("GALAXY_TEST_TOOL_CONF", default_tool_conf)
    else:
        tool_conf = default_tool_conf
    conda_auto_install = os.environ.get("GALAXY_TEST_CONDA_AUTO_INSTALL", conda_auto_install)
    conda_auto_init = os.environ.get("GALAXY_TEST_CONDA_AUTO_INIT", conda_auto_init)
    conda_prefix = os.environ.get("GALAXY_TEST_CONDA_PREFIX")
    if tool_conf is None:
        # As a fallback always at least allow upload.
        tool_conf = FRAMEWORK_UPLOAD_TOOL_CONF

    if shed_tool_conf is not None:
        tool_conf = f"{tool_conf},{shed_tool_conf}"

    # Resolve these paths w.r.t. galaxy root; otherwise galaxy's config system will resolve them w.r.t.
    # their parent directories, as per schema.
    data_manager_config_file = _resolve_relative_config_paths(data_manager_config_file)
    tool_config_file = _resolve_relative_config_paths(tool_conf)
    tool_data_table_config_path = _resolve_relative_config_paths(tool_data_table_config_path)
    log_level = os.environ.get("GALAXY_TEST_LOG_LEVEL", "DEBUG").upper()
    logging = default_log_config(log_level)
    config = dict(
        admin_users="test@bx.psu.edu",
        allow_library_path_paste=True,
        allow_path_paste=allow_path_paste,
        allow_local_account_creation=True,
        allow_user_deletion=True,
        api_allow_run_as="test@bx.psu.edu",
        auto_configure_logging=logging_config_file is None,
        chunk_upload_size=1048576,
        conda_prefix=conda_prefix,
        conda_auto_init=conda_auto_init,
        conda_auto_install=conda_auto_install,
        cleanup_job=cleanup_job,
        # Tests that want the curated workflows tab pick a source explicitly; leaving it on
        # iwc by default would let any request to /api/workflows/curated fetch the catalog.
        curated_workflows_source="off",
        retry_metadata_internally=False,
        data_dir=tmpdir,
        data_manager_config_file=data_manager_config_file,
        enable_beta_tool_formats=True,
        # The default job runners have no container engine.
        require_container_for_user_defined_tools=False,
        enable_tool_generated_tours=True,
        expose_dataset_path=True,
        ftp_upload_purge=False,
        galaxy_data_manager_data_path=galaxy_data_manager_data_path,
        id_secret="changethisinproductiontoo",
        job_config_file=job_config_file,
        job_working_directory=job_working_directory,
        library_import_dir=library_import_dir,
        log_destination="stdout",
        new_file_path=new_file_path,
        override_tempdir=False,
        master_api_key=master_api_key,
        running_functional_tests=True,
        template_cache_path=template_cache_path,
        tool_config_file=tool_config_file,
        tool_data_table_config_path=tool_data_table_config_path,
        tool_path=tool_path,
        update_integrated_tool_panel=update_integrated_tool_panel,
        use_tasked_jobs=True,
        use_heartbeat=False,
        user_library_import_dir=user_library_import_dir,
        # Test user defined tools use images from anywhere (busybox, python, ...).
        user_defined_tool_allowed_containers=["*"],
        webhooks_dir=webhooks_dir,
        logging=logging,
        monitor_thread_join_timeout=5,
        object_store_store_by="uuid",
        fetch_url_allowlist=["127.0.0.0/24"],
        job_handler_monitor_sleep=0.2,
        job_runner_monitor_sleep=0.2,
        workflow_monitor_sleep=0.2,
        workflow_completion_monitor_sleep=0.2,
    )
    if default_shed_tool_data_table_config:
        config["shed_tool_data_table_config"] = default_shed_tool_data_table_config
    if not use_shared_connection_for_amqp:
        config["amqp_internal_connection"] = (
            f"sqlalchemy+sqlite:///{os.path.join(tmpdir, 'control.sqlite')}?isolation_level=IMMEDIATE"
        )

    # A default only: a test class that sets metadata_strategy in handle_galaxy_config_kwds keeps its value.
    metadata_strategy = os.environ.get("GALAXY_TEST_METADATA_STRATEGY")
    if metadata_strategy:
        config["metadata_strategy"] = metadata_strategy
    config.update(database_conf(tmpdir, prefer_template_database=prefer_template_database))
    config.update(install_database_conf(tmpdir, default_merged=default_install_db_merged))
    if asbool(os.environ.get("GALAXY_TEST_USE_HIERARCHICAL_OBJECT_STORE")):
        object_store_config = os.path.join(tmpdir, "object_store_conf.yml")
        with open(object_store_config, "w") as f:
            contents = """
type: hierarchical
backends:
   - id: files1
     type: disk
     weight: 1
     files_dir: "${temp_directory}/files1"
     extra_dirs:
     - type: temp
       path: "${temp_directory}/tmp1"
     - type: job_work
       path: "${temp_directory}/job_working_directory1"
   - id: files2
     type: disk
     weight: 1
     files_dir: "${temp_directory}/files2"
     extra_dirs:
     - type: temp
       path: "${temp_directory}/tmp2"
     - type: job_work
       path: "${temp_directory}/job_working_directory2"
"""
            contents_template = string.Template(contents)
            expanded_contents = contents_template.safe_substitute(temp_directory=tmpdir)
            f.write(expanded_contents)
        config["object_store_config_file"] = object_store_config

    if datatypes_conf is not None:
        config["datatypes_config_file"] = datatypes_conf
    if enable_tool_shed_check:
        config["enable_tool_shed_check"] = enable_tool_shed_check
        config["hours_between_check"] = 0.001
    tool_dependency_dir = os.environ.get("GALAXY_TOOL_DEPENDENCY_DIR")
    if tool_dependency_dir:
        config["tool_dependency_dir"] = tool_dependency_dir
    # Used by the shed's tool dependency tests.
    # TODO: read from Galaxy's config API.
    os.environ["GALAXY_TEST_TOOL_DEPENDENCY_DIR"] = tool_dependency_dir or os.path.join(tmpdir, "dependencies")

    # Static agent backend for deterministic AI agent testing
    static_agents_path = os.path.realpath(
        os.path.join(os.path.dirname(__file__), "..", "base", "data", "static_agents.yml")
    )
    if os.path.exists(static_agents_path):
        config["inference_services"] = {"static_responses": static_agents_path}

    return config


def _resolve_relative_config_paths(config_option):
    # If option is not None, split into paths, resolve each w.r.t. root, then rebuild as csv string.
    if config_option is not None:
        resolved = []
        for path in config_option.split(","):
            resolved.append(os.path.join(galaxy_directory(), path.strip()))
        return ",".join(resolved)


def _tool_data_table_config_path(default_tool_data_table_config_path=None):
    tool_data_table_config_path = os.environ.get(
        "GALAXY_TEST_TOOL_DATA_TABLE_CONF", default_tool_data_table_config_path
    )
    if tool_data_table_config_path is None:
        # ... otherwise find whatever Galaxy would use as the default and
        # the sample data for functional tests to that.
        default_tool_data_config = "lib/galaxy/config/sample/tool_data_table_conf.xml.sample"
        for tool_data_config in ["config/tool_data_table_conf.xml", "tool_data_table_conf.xml"]:
            if os.path.exists(tool_data_config):
                default_tool_data_config = tool_data_config
        test_tool_data_config = "test/functional/tool-data/sample_tool_data_tables.xml"
        tool_data_table_config_path = f"{default_tool_data_config},{test_tool_data_config}"
    return tool_data_table_config_path


def copy_database_template(source, db_path):
    """Copy a 'clean' sqlite template database.

    From file or URL to specified path for sqlite database.
    """
    db_path_dir = os.path.dirname(db_path)
    if not os.path.exists(db_path_dir):
        os.makedirs(db_path_dir)
    if os.path.exists(source):
        shutil.copy(source, db_path)
        assert os.path.exists(db_path)
    elif source.lower().startswith(("http://", "https://", "ftp://")):
        try:
            download_to_file(source, db_path)
        except Exception as e:
            # We log the exception but don't fail startup, since we can
            # do all migration steps instead of downloading a template.
            log.exception(e)
    else:
        raise Exception(f"Failed to copy database template from source {source}")


def init_database(database_connection):
    # We pass by migrations and instantiate the current table
    create_database(database_connection)
    mapping.init("/tmp", database_connection, create_tables=True, map_install_models=True)
    toolshed_mapping.init(database_connection, create_tables=True)


def database_conf(db_path, prefix="GALAXY", prefer_template_database=False):
    """Find (and populate if needed) Galaxy database connection."""
    database_auto_migrate = False
    check_migrate_databases = True
    dburi_var = f"{prefix}_TEST_DBURI"
    template_name = None
    if dburi_var in os.environ:
        database_connection = os.environ[dburi_var]
        # only template if postgres - not mysql or sqlite
        do_template = prefer_template_database and database_connection.startswith("p")
        if not do_template and (xdist_worker := os.environ.get("PYTEST_XDIST_WORKER")):
            # Every pytest-xdist worker runs its own server, which needs its own database.
            database_connection = _worker_database_connection(database_connection, xdist_worker)
        if do_template:
            database_template_parsed = urlparse(database_connection)
            template_name = database_template_parsed.path[1:]  # drop / from /galaxy
            actual_db = f"gxtest{''.join(random.choice(string.ascii_uppercase) for _ in range(10))}"
            actual_database_parsed = database_template_parsed._replace(path=f"/{actual_db}")
            database_connection = actual_database_parsed.geturl()
            if not database_exists(database_connection):
                init_database(database_connection)
                check_migrate_databases = False
    else:
        default_db_filename = f"{prefix.lower()}.sqlite"
        template_var = f"{prefix}_TEST_DB_TEMPLATE"
        db_path = os.path.join(db_path, default_db_filename)
        if template_var in os.environ:
            # Middle ground between recreating a completely new
            # database and pointing at existing database with
            # GALAXY_TEST_DBURI. The former requires a lot of setup
            # time, the latter results in test failures in certain
            # cases (namely tool shed tests expecting clean database).
            copy_database_template(os.environ[template_var], db_path)
            database_auto_migrate = True
        database_connection = f"sqlite:///{db_path}"
    config = {
        "check_migrate_databases": check_migrate_databases,
        "database_connection": database_connection,
        "database_auto_migrate": database_auto_migrate,
        **database_engine_option_conf(database_connection),
    }
    if template_name:
        config["database_template"] = template_name
    return config


def database_engine_option_conf(database_connection: str) -> dict[str, str]:
    """The ``database_engine_option_*`` settings for a test database at ``database_connection``."""
    if database_connection.startswith("sqlite://"):
        # Test databases are thrown away: commits need not wait for the disk, and pooled
        # connections spare SQLite reading the whole schema for each new connection.
        return {
            "database_engine_option_sqlite_pragmas": "synchronous=OFF",
            "database_engine_option_pool_size": "10",
            "database_engine_option_max_overflow": "-1",
        }
    return {
        "database_engine_option_max_overflow": "20",
        "database_engine_option_pool_size": "10",
    }


def _worker_database_connection(database_connection: str, worker_id: str) -> str:
    url = make_url(database_connection)
    root, ext = os.path.splitext(url.database or "")
    return url.set(database=f"{root}_{worker_id}{ext}").render_as_string(hide_password=False)


def install_database_conf(db_path, default_merged=False):
    install_galaxy_database_connection: str | None
    if "GALAXY_TEST_INSTALL_DBURI" in os.environ:
        install_galaxy_database_connection = os.environ["GALAXY_TEST_INSTALL_DBURI"]
    elif asbool(os.environ.get("GALAXY_TEST_INSTALL_DB_MERGED", default_merged)):
        install_galaxy_database_connection = None
    else:
        install_galaxy_db_path = os.path.join(db_path, "install.sqlite")
        install_galaxy_database_connection = f"sqlite:///{install_galaxy_db_path}"
    conf = {}
    if install_galaxy_database_connection is not None:
        conf["install_database_connection"] = install_galaxy_database_connection
    return conf


def database_files_path(test_tmpdir, prefix="GALAXY"):
    """Create a mock database/ directory like in GALAXY_ROOT.

    Use prefix to default this if TOOL_SHED_TEST_DBPATH or
    GALAXY_TEST_DBPATH is set in the environment.
    """
    environ_var = f"{prefix}_TEST_DBPATH"
    if environ_var in os.environ:
        db_path = os.environ[environ_var]
    else:
        tempdir = tempfile.mkdtemp(dir=test_tmpdir)
        db_path = os.path.join(tempdir, "database")
    return db_path


def _get_static_settings():
    """Configuration required for Galaxy static middleware.

    Returns dictionary of the settings necessary for a galaxy App
    to be wrapped in the static middleware.

    This mainly consists of the filesystem locations of url-mapped
    static resources.
    """
    if not running_from_source:
        # build_url_map falls back to the assets in galaxy-web-apps and galaxy-web-client;
        # naming directories here would override them with paths that do not exist.
        return dict(static_enabled=True, static_cache_time=360)

    static_dir = os.path.join(galaxy_directory(), "static")

    # TODO: these should be copied from config/galaxy.ini
    return dict(
        static_enabled=True,
        static_cache_time=360,
        static_dir=static_dir,
        static_images_dir=os.path.join(static_dir, "images", ""),
        static_favicon_dir=os.path.join(static_dir, "favicon.ico"),
        static_scripts_dir=os.path.join(static_dir, "scripts", ""),
        static_style_dir=os.path.join(static_dir, "style"),
        static_robots_txt=os.path.join(static_dir, "robots.txt"),
    )


def get_webapp_global_conf():
    """Get the global_conf dictionary sent to ``app_factory``."""
    # (was originally sent 'dict()') - nothing here for now except static settings
    global_conf = {}
    global_conf.update(_get_static_settings())
    return global_conf


def wait_for_http_server(host, port, prefix=None, sleep_amount=0.1, sleep_tries=150):
    """Wait for an HTTP server to boot up."""
    # Test if the server is up
    prefix = prefix or "/"
    if not prefix.endswith("/"):
        prefix = f"{prefix}/"
    for _ in range(sleep_tries):
        # directly test the app, not the proxy
        if port and isinstance(port, str):
            port = int(port)
        conn = http.client.HTTPConnection(host, port)
        try:
            conn.request("GET", prefix)
            response = conn.getresponse()
            if response.status == 200:
                break
        except OSError as e:
            if e.errno not in [61, 111]:
                raise
        time.sleep(sleep_amount)
    else:
        message = f"Test HTTP server on host {host} and port {port} did not return '200 OK' after {sleep_tries} tries"
        raise Exception(message)


def attempt_port(port: int) -> int | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("", port))
        sock.close()
        return port
    except OSError:
        return None


def attempt_ports(port=None, set_galaxy_web_port=True) -> str:
    if port is not None:
        if not attempt_port(int(port)):
            raise Exception(f"An existing process seems bound to specified test server port [{port}]")
        return port
    else:
        random.seed()
        for _ in range(0, 9):
            port = attempt_port(random.randint(8000, 10000))
            if port:
                port = str(port)
                if set_galaxy_web_port:
                    os.environ["GALAXY_WEB_PORT"] = port
                return port

        raise Exception(f"Unable to open a port between {8000} and {10000} to start Galaxy server")


def reserve_port(host: str, port: str | None = None) -> socket.socket:
    """Bind and listen on the server socket now, and keep it until the server serves on it.

    A port released while the app builds can be taken by another test server, whose
    responses would then satisfy this server's readiness check. Listening makes the
    reservation exclusive: Linux lets several SO_REUSEADDR sockets bind one port while
    none of them listens.
    """
    candidates = [int(port)] if port is not None else [random.randint(8000, 10000) for _ in range(9)]
    for candidate in candidates:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, candidate))
            sock.listen()
        except OSError:
            sock.close()
            continue
        os.environ["GALAXY_WEB_PORT"] = str(candidate)
        return sock
    if port is not None:
        raise Exception(f"An existing process seems bound to specified test server port [{port}]")
    raise Exception(f"Unable to open a port between {8000} and {10000} to start Galaxy server")


def uvicorn_serve(app, sock: socket.socket, host=None):
    """Serve the webapp on the reserved socket.

    Return the port the webapp is running on.
    """
    import asyncio

    from uvicorn.config import Config
    from uvicorn.server import Server

    port = str(sock.getsockname()[1])
    access_log = False if "GALAXY_TEST_DISABLE_ACCESS_LOG" in os.environ else True
    # requests does not retry a POST on a pooled connection that the server just closed, so
    # keep idle connections open across slow test steps.
    config = Config(app, host=host, port=int(port), access_log=access_log, timeout_keep_alive=600)
    server = Server(config=config)

    def run_in_loop(loop):
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(server.serve(sockets=[sock]))
        finally:
            loop.close()
            asyncio.set_event_loop(None)
            log.info("Event loop for uvicorn closed")

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=run_in_loop, args=(loop,))
    t.start()

    return server, port, t


def cleanup_directory(tempdir: str) -> None:
    """Clean up temporary files used by test unless GALAXY_TEST_NO_CLEANUP is set.

    Also respect TOOL_SHED_TEST_NO_CLEANUP for legacy reasons.
    """
    skip_cleanup = "GALAXY_TEST_NO_CLEANUP" in os.environ or "TOOL_SHED_TEST_NO_CLEANUP" in os.environ
    if skip_cleanup:
        log.info(f"GALAXY_TEST_NO_CLEANUP is on. Temporary files in {tempdir}")
        return
    try:
        if os.path.exists(tempdir) and not skip_cleanup:
            shutil.rmtree(tempdir)
    except Exception:
        pass


def build_galaxy_web_app(simple_kwargs, init_fast_app: FastAppFactory = init_galaxy_fast_app) -> GalaxyWebApp:
    """Build Galaxy's application objects for an embedded test server."""
    log.info("Galaxy database connection: %s", simple_kwargs["database_connection"])
    global_conf = get_webapp_global_conf()
    global_conf["__file__"] = "lib/galaxy/config/sample/galaxy.yml.sample"
    web_app = build_galaxy_web_app_bundle(
        simple_kwargs,
        global_conf=global_conf,
        register_shutdown_at_exit=False,
        init_fast_app=init_fast_app,
    )
    app = web_app.galaxy_app
    log.info("Embedded Galaxy application started")

    global install_context
    install_context = app.install_model.context

    # The config watcher indexes the toolbox out of band via the
    # ``rebuild_toolbox_search_index`` control task; wait for it so tests never
    # search a missing or half-built index.
    if not app.toolbox_search.wait_until_current(app.toolbox, timeout=TOOL_SEARCH_INDEX_TIMEOUT):
        raise RuntimeError(f"Tool search index was not built within {TOOL_SEARCH_INDEX_TIMEOUT} seconds")

    return web_app


def build_galaxy_app(simple_kwargs):
    """Compatibility wrapper returning only the Galaxy application object."""
    return build_galaxy_web_app(simple_kwargs).galaxy_app


def explicitly_configured_host_and_port(prefix, config_object):
    host_env_key = f"{prefix}_TEST_HOST"
    port_env_key = f"{prefix}_TEST_PORT"
    port_random_env_key = f"{prefix}_TEST_PORT_RANDOM"
    default_web_host = getattr(config_object, "default_web_host", DEFAULT_WEB_HOST)
    host = os.environ.get(host_env_key, default_web_host)

    if os.environ.get(port_random_env_key, None) is not None:
        # Ignore the port environment variable, it wasn't explictly configured.
        port = None
    else:
        port = os.environ.get(port_env_key, None)

    # If an explicit port wasn't assigned for this test or test case, set this
    # environment variable so we know it is random. We can then randomly re-assign
    # for new tests.
    if port is None:
        os.environ["GALAXY_TEST_PORT_RANDOM"] = "1"
    else:
        os.environ["GALAXY_WEB_PORT"] = port

    return host, port


def set_and_wait_for_http_target(prefix, host, port, url_prefix, sleep_amount=0.1, sleep_tries=150):
    host_env_key = f"{prefix}_TEST_HOST"
    port_env_key = f"{prefix}_TEST_PORT"
    os.environ[host_env_key] = host
    os.environ[port_env_key] = port
    wait_for_http_server(host, port, url_prefix, sleep_amount=sleep_amount, sleep_tries=sleep_tries)


class ServerWrapper:
    def __init__(self, name, host, port, prefix=""):
        self.name = name
        self.host = host
        self.port = port
        self.prefix = prefix

    def get_logs(self) -> str | None:
        # Subclasses can implement a way to return relevant logs
        pass

    @property
    def app(self):
        raise NotImplementedError("Test can be run against target - requires a Galaxy app object.")

    def stop(self) -> None:
        raise NotImplementedError()


class EmbeddedServerWrapper(ServerWrapper):
    def __init__(self, app, server, name, host, port, prefix="", thread=None):
        super().__init__(name, host, port, prefix)
        self._app = app
        self._server = server
        self._thread = thread

    @property
    def app(self):
        return self._app

    def stop(self):
        log.info(f"{threading.active_count()} threads were active before stopping embedded server")

        if self._server is not None and hasattr(self._server, "server_close"):
            log.info(f"Shutting down embedded {self.name} Paste server")
            self._server.server_close()
            log.info(f"Embedded web server {self.name} stopped")

        if self._server is not None and hasattr(self._server, "shutdown"):
            log.info(f"Shutting down embedded {self.name} uvicorn server")
            self._server.should_exit = True
            log.info(f"Embedded web server {self.name} stopped")

        if self._thread is not None:
            log.info("Stopping embedded server thread")
            self._thread.join()
            log.info("Embedded server thread stopped")

        if self._app is not None:
            log.info(f"Stopping application {self.name}")
            self._app.shutdown()
            log.info(f"Application {self.name} stopped.")

        thread_count = threading.active_count()
        log.info(f"{thread_count} active after stopping embedded server")


class GravityServerWrapper(ServerWrapper):
    def __init__(self, name, host, port, state_dir, galaxyctl, gxit_port=None):
        super().__init__(name, host, port)
        self.url_prefix = os.environ.get("GALAXY_CONFIG_GALAXY_URL_PREFIX", "/")
        self.state_dir = Path(state_dir)
        self.galaxyctl = galaxyctl
        self.gxit_port = gxit_port

    def wait_for_server(self):
        try:
            set_and_wait_for_http_target(
                "GALAXY",
                self.host,
                self.port,
                url_prefix=self.url_prefix,
                sleep_amount=0.4,
            )
        except Exception:
            log.error("Gravity logs:\n%s", self.get_logs())
        if self.gxit_port:
            self._wait_for_gx_it_proxy()

    def _wait_for_gx_it_proxy(self):
        deadline = time.monotonic() + GX_IT_PROXY_STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("localhost", self.gxit_port), timeout=1):
                    return
            except OSError:
                time.sleep(0.5)
        message = self._gx_it_proxy_startup_failure()
        try:
            self.stop()
        except subprocess.CalledProcessError as e:
            message = f"{message}{os.linesep}Stopping gravity failed as well: {e}"
        raise Exception(message)

    def _gx_it_proxy_startup_failure(self) -> str:
        gxit_log_path = self.state_dir / "log" / "gx-it-proxy.log"
        gxit_logs = gxit_log_path.read_text() if gxit_log_path.exists() else f"{gxit_log_path} was not created"
        status = self.galaxyctl("status", check=False)
        return (
            f"gx-it-proxy did not accept connections on localhost:{self.gxit_port} within "
            f"{GX_IT_PROXY_STARTUP_TIMEOUT} seconds. The proxy is started with npx, which downloads "
            "@galaxyproject/gx-it-proxy from the npm registry when it is not cached, so a log that ends "
            "at the 'Executing:' line means npx was still fetching or installing the package; a stopped "
            f"process with an error in the log means the proxy crashed.{os.linesep}"
            f"galaxyctl status:{os.linesep}{status}{os.linesep}"
            f"gx-it-proxy log:{os.linesep}{gxit_logs}"
        )

    def get_logs(self):
        gunicorn_logs = (self.state_dir / "log" / "gunicorn.log").read_text()
        gxit_logs = (self.state_dir / "log" / "gx-it-proxy.log").read_text()
        celery_logs = (self.state_dir / "log" / "celery.log").read_text()
        return f"Gunicorn logs:{os.linesep}{gunicorn_logs}{os.linesep}gx-it-proxy logs:{os.linesep}{gxit_logs}celery logs:{os.linesep}{celery_logs}"

    def stop(self):
        self.galaxyctl("shutdown")


def launch_gravity(port, gxit_port=None, galaxy_config=None):
    galaxy_config = galaxy_config or {}
    if not gxit_port:
        gxit_port = attempt_ports(set_galaxy_web_port=False)
    if "interactivetools_proxy_host" not in galaxy_config:
        galaxy_config["interactivetools_proxy_host"] = f"localhost:{gxit_port}"
    # Can't use in-memory celery broker, just fall back to sqlalchemy
    celery_conf = galaxy_config.get("celery_conf", {})
    celery_conf.update({"broker_url": None})
    galaxy_config["celery_conf"] = celery_conf
    state_dir = tempfile.mkdtemp(suffix="state")
    config = {
        "gravity": {
            "log_dir": os.path.join(state_dir, "log"),
            "gunicorn": {"bind": f"localhost:{port}", "preload": "false"},
            "gx_it_proxy": {
                "enable": galaxy_config.get("interactivetools_enable", False),
                "port": gxit_port,
                "verbose": True,
                "sessions": galaxy_config.get("interactivetools_map"),
            },
        },
        "galaxy": galaxy_config,
    }
    with tempfile.NamedTemporaryFile("w", dir=state_dir, delete=False, suffix=".galaxy.yml") as config_fh:
        json.dump(config, config_fh)
    with tempfile.NamedTemporaryFile(delete=True) as socket:
        supervisord_socket = socket.name
    gravity_env = os.environ.copy()
    gravity_env["SUPERVISORD_SOCKET"] = supervisord_socket

    def galaxyctl(*args: str, check: bool = True) -> str:
        return subprocess.run(
            ["galaxyctl", "--config-file", config_fh.name, *args],
            env=gravity_env,
            check=check,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout

    galaxyctl("update")
    galaxyctl("start")
    return state_dir, galaxyctl, gxit_port if config["gravity"]["gx_it_proxy"]["enable"] else None


@functools.lru_cache(maxsize=1)
def _test_fast_app_slot() -> dict:
    """Per-process holder for the reusable FastAPI app used by tests.

    Keyed on nothing — ``lru_cache(maxsize=1)`` guarantees a single dict
    per process. The dict holds at most one ``"app"`` entry, the
    already-built FastAPI instance we can rebind for the next embedded
    launch (see ``caching_fast_app_factory`` below).
    """
    return {}


def _find_root_wsgi_mount(app: FastAPI) -> Mount | None:
    """Locate the ``Mount("/", wsgi_handler)`` that ``initialize_fast_app``
    installs as the final route on the FastAPI app.
    """
    for route in app.routes:
        if isinstance(route, Mount) and route.path == "":
            # Starlette normalises Mount("/", app=...) to path="".
            return route
    return None


_TUS_PREFIXES = (
    "/api/upload/resumable_upload",
    "/api/job_files/resumable_upload",
)


def _rebind_tus_routes(app: FastAPI, gx_app, original_lifespan_context) -> None:
    """Replace TUS routes so they point at the current launch's upload store.

    ``create_tus_router`` bakes ``files_dir`` / ``max_size`` into the route
    handlers at build time, so the cached app's TUS routes would otherwise
    keep writing to the first launch's ``tus_upload_store`` — a temp
    directory that's removed when that test class tears down.

    Restores ``router.lifespan_context`` to the snapshot taken at first build
    before re-calling ``include_tus``; FastAPI's ``include_router`` wraps
    ``lifespan_context`` on every call, so without this the chain would grow
    by two layers per launch and blow Python's recursion limit after a few
    hundred test classes.
    """
    root_mount = _find_root_wsgi_mount(app)
    tus_routes = [r for r in app.router.routes if _is_tus_route(r)]
    for r in tus_routes:
        app.router.routes.remove(r)
    if root_mount is not None:
        app.router.routes.remove(root_mount)
    app.router.lifespan_context = original_lifespan_context
    include_tus(app, gx_app)
    if root_mount is not None:
        app.router.routes.append(root_mount)


def _is_tus_route(route) -> bool:
    """Recognize the routes ``include_tus`` contributed, however FastAPI stored them.

    An included router may appear as one ``_IncludedRouter`` entry carrying no ``path``
    of its own, in which case its prefix identifies it.
    """
    prefix = getattr(route, "path", None) or getattr(getattr(route, "original_router", None), "prefix", None)
    return bool(prefix and prefix.startswith(_TUS_PREFIXES))


def _rebind_galaxy_middleware(app: FastAPI, gx_app) -> None:
    """Re-run ``add_galaxy_middleware`` against the current gx_app.

    CORS / X-Frame-Options middleware capture ``gx_app.config`` at the
    moment they're added to ``app.user_middleware``; without this the
    cached app would keep enforcing the first test's
    ``allowed_origin_hostnames`` / ``x_frame_options`` for every
    subsequent test.
    """
    app.user_middleware = [
        mw for mw in app.user_middleware if mw.cls not in (GalaxyCORSMiddleware, XFrameOptionsMiddleware)
    ]
    # Reset the middleware stack BEFORE re-adding middleware: Starlette's
    # ``add_middleware`` guards against mutations after the stack has been
    # built (first request), so we have to clear it first. The stack will
    # be rebuilt lazily from ``user_middleware`` on the next request.
    app.middleware_stack = None
    add_galaxy_middleware(app, gx_app)


def _rebind_fast_app_for_launch(app: FastAPI, gx_wsgi_webapp, gx_app, original_lifespan_context) -> None:
    """Re-bind the per-launch pieces of a cached FastAPI app.

    Galaxy routes resolve the current ``gx_app`` via the module global
    ``galaxy.app.app`` (set by ``buildapp.app_pair`` on every launch), so
    most of the app's routes are app-agnostic and can be shared across
    repeated embedded-server launches within one Python process (i.e.
    pytest). The pieces that must be refreshed:

    - the WSGI middleware wrapping this launch's paste webapp and its
      executor shutdown on ``gx_app.haltables``;
    - the TUS routes, which bake this launch's ``tus_upload_store``
      directory into their route handlers;
    - Galaxy-specific middleware (CORS, X-Frame-Options), which capture
      this launch's ``gx_app.config`` at add time;
    - the ``GalaxyFileResponse`` sendfile-mode class attributes (which
      ``add_galaxy_middleware`` wrote from the first build's ``gx_app``);
    - the route-name index, since TUS routes were just replaced;
    - the merged OpenAPI schema, rebuilt lazily against the current
      ``gx_app`` if ``/openapi.json`` is requested (integration tests
      don't hit it, so eagerly rebuilding it per rebind would just add
      several seconds of pure schema work per test class).
    """
    root_mount = _find_root_wsgi_mount(app)
    if root_mount is None:
        raise RuntimeError("Cached FastAPI app is missing its root WSGI mount; cannot re-bind.")
    new_wsgi_handler = WSGIMiddleware(gx_wsgi_webapp)
    gx_app.haltables.append(("WSGI Middleware threadpool", new_wsgi_handler.executor.shutdown))
    root_mount.app = new_wsgi_handler  # type: ignore[assignment]
    _rebind_tus_routes(app, gx_app, original_lifespan_context)
    _rebind_galaxy_middleware(app, gx_app)
    app.state.route_name_index = build_route_name_index(app)
    app.openapi_schema = None

    def _lazy_openapi() -> dict:
        if app.openapi_schema is None:
            app.openapi_schema = _build_merged_openapi(app, gx_app)
        return app.openapi_schema

    app.openapi = _lazy_openapi  # type: ignore[method-assign]


def caching_fast_app_factory(gx_wsgi_webapp, gx_app):
    """Drop-in replacement for ``init_galaxy_fast_app`` that reuses the
    FastAPI app across repeated embedded-server launches in the same
    Python process.

    Single injection point: ``GalaxyTestDriver`` passes this callable to
    ``build_galaxy_web_app`` as its ``init_fast_app``. Other callers keep
    using the default uncached ``init_galaxy_fast_app``.

    Builds a fresh app for shapes ``_rebind_fast_app_for_launch`` cannot produce:
    a non-default ``galaxy_url_prefix`` or MCP (parent wrapper / lifespan-bound
    app), and ``use_access_logging_middleware`` (middleware chosen at build time).
    """

    config = gx_app.config
    topology_differs = (
        config.galaxy_url_prefix != "/" or config.enable_mcp_server or config.use_access_logging_middleware
    )
    if topology_differs:
        return init_galaxy_fast_app(gx_wsgi_webapp, gx_app)
    slot = _test_fast_app_slot()
    existing = slot.get("app")
    if existing is None:
        log.debug("Creating cached FastAPI app")
        app = init_galaxy_fast_app(gx_wsgi_webapp, gx_app)
        slot["app"] = app
        slot["lifespan_context"] = app.router.lifespan_context
        return app
    _rebind_fast_app_for_launch(existing, gx_wsgi_webapp, gx_app, slot["lifespan_context"])
    return existing


@dataclass(frozen=True)
class WebAppBundle:
    """The application objects ``launch_server`` needs to serve an embedded server."""

    app: Any
    asgi_app: FastAPI

    @classmethod
    def from_galaxy_web_app(cls, web_app: GalaxyWebApp) -> "WebAppBundle":
        return cls(app=web_app.galaxy_app, asgi_app=web_app.asgi_app)


def launch_server(
    webapp_bundle_factory: Callable[[], WebAppBundle],
    prefix=DEFAULT_CONFIG_PREFIX,
    galaxy_config=None,
    config_object=None,
):
    name = prefix.lower()
    host, port = explicitly_configured_host_and_port(prefix, config_object)
    enable_realtime_mapping = getattr(config_object, "enable_realtime_mapping", False)
    use_gravity = enable_realtime_mapping or os.environ.get("GALAXY_TEST_GRAVITY")
    sock = None
    if use_gravity:
        # Gravity binds the port in its own processes.
        port = attempt_ports(port)
    else:
        sock = reserve_port(host, port)
        port = str(sock.getsockname()[1])

    if enable_realtime_mapping:
        interactive_tool_defaults = {
            "interactivetools_map": tempfile.NamedTemporaryFile(
                delete=False, suffix="interactivetools_map.sqlite"
            ).name,
            "interactivetools_enable": True,
            "interactivetools_upstream_proxy": False,
            "galaxy_infrastructure_url": f"http://localhost:{port}",
        }
        interactive_tool_defaults.update(galaxy_config or {})
        galaxy_config = interactive_tool_defaults

    if use_gravity:
        galaxy_config["root"] = galaxy_directory()
        state_dir, galaxyctl, gxit_port = launch_gravity(port=port, galaxy_config=galaxy_config)
        gravity_wrapper = GravityServerWrapper(name, host, port, state_dir, galaxyctl, gxit_port=gxit_port)
        gravity_wrapper.wait_for_server()
        return gravity_wrapper

    assert sock is not None
    try:
        web_app = webapp_bundle_factory()
    except BaseException:
        sock.close()
        raise
    app = web_app.app
    url_prefix = getattr(app.config, f"{name}_url_prefix", "/")

    server, port, thread = uvicorn_serve(web_app.asgi_app, sock, host=host)
    set_and_wait_for_http_target(prefix, host, port, url_prefix=url_prefix)
    log.debug(f"Embedded uvicorn web server for {name} started at {host}:{port}{url_prefix}")
    return EmbeddedServerWrapper(app, server, name, host, port, thread=thread, prefix=url_prefix)


class TestDriver:
    """Responsible for the life-cycle of a Galaxy-style functional test.

    Sets up servers, configures tests, and tears things
    down. This is somewhat like a Python TestCase - but different
    because it is meant to provide a main() endpoint.
    """

    __test__ = False  # Prevent pytest from discovering this class (issue #12071)

    def __init__(self):
        """Setup tracked resources."""
        self.server_wrappers: list[ServerWrapper] = []
        self.temp_directories: list[str] = []

    def setup(self) -> None:
        """Called before tests are built."""

    def tear_down(self) -> None:
        """Cleanup resources tracked by this object."""
        self.stop_servers()
        for temp_directory in self.temp_directories:
            cleanup_directory(temp_directory)

    def stop_servers(self) -> None:
        for server_wrapper in self.server_wrappers:
            server_wrapper.stop()
        for th in threading.enumerate():
            log.debug(f"After stopping all servers thread {th} is alive.")
        if (active_count := threading.active_count()) > 100:
            # For an unknown reason running iRODS tests results in application threads not shutting down immediately,
            # but if we've accumulated over 100 active threads something else is wrong that needs to be fixed.
            raise Exception(
                f"{active_count} active threads after stopping embedded server. Have all threads been shut down?"
            )
        self.server_wrappers = []

    def mkdtemp(self) -> str:
        """Return a temp directory that is properly cleaned up or not based on the config."""
        temp_directory = tempfile.mkdtemp()
        self.temp_directories.append(temp_directory)
        return temp_directory


class GalaxyTestDriver(TestDriver):
    """Instantial a Galaxy-style TestDriver for testing Galaxy."""

    testing_shed_tools = False

    def _configure(self, config_object=None) -> None:
        """Setup various variables used to launch a Galaxy server."""
        config_object = self._ensure_config_object(config_object)
        self.external_galaxy = os.environ.get("GALAXY_TEST_EXTERNAL", None)
        if not self.external_galaxy:
            os.environ["GALAXY_TEST_STRICT_CHECKS"] = "1"

        # Allow controlling the log format
        self.log_format = os.environ.get("GALAXY_TEST_LOG_FORMAT")

        self.galaxy_test_tmp_dir = get_galaxy_test_tmp_dir()
        self.temp_directories.append(self.galaxy_test_tmp_dir)

        self.testing_shed_tools = getattr(config_object, "testing_shed_tools", False)

        default_tool_conf: str | None
        datatypes_conf_override: str | None
        framework_tools_and_types = getattr(config_object, "framework_tool_and_types", False)
        if framework_tools_and_types:
            default_tool_conf = FRAMEWORK_SAMPLE_TOOLS_CONF
            datatypes_conf_override = FRAMEWORK_DATATYPES_CONF
        else:
            default_tool_conf = getattr(config_object, "default_tool_conf", None)
            datatypes_conf_override = getattr(config_object, "datatypes_conf_override", None)
        allow_tool_conf_override = getattr(config_object, "allow_tool_conf_override", True)
        self.allow_tool_conf_override = allow_tool_conf_override
        self.default_tool_conf = default_tool_conf
        self.datatypes_conf_override = datatypes_conf_override
        self.maxseconds = getattr(config_object, "maxseconds", DEFAULT_TOOL_TEST_WAIT)

    def setup(self, config_object=None):
        """Setup a Galaxy server for functional test (if needed).

        Configuration options can be specified as attributes on the supplied
        ```config_object``` (defaults to self).
        """
        self._saved_galaxy_config = None
        self._configure(config_object)
        self._register_and_run_servers(config_object)

    def get_logs(self) -> str | None:
        if not self.server_wrappers:
            return None
        server_wrapper = self.server_wrappers[0]
        return server_wrapper.get_logs()

    def restart(self, config_object=None, handle_config=None) -> None:
        self.stop_servers()
        self._register_and_run_servers(config_object, handle_config=handle_config)

    def _register_and_run_servers(self, config_object=None, handle_config=None) -> None:
        config_object = self._ensure_config_object(config_object)
        self.app: GalaxyUniverseApplication | None = None

        if self.external_galaxy is None:
            if self._saved_galaxy_config is not None:
                galaxy_config = self._saved_galaxy_config
            else:
                tempdir = tempfile.mkdtemp(dir=self.galaxy_test_tmp_dir)
                # Configure the database path.
                galaxy_db_path = database_files_path(tempdir)
                # Allow config object to specify a config dict or a method to produce
                # one - other just read the properties above and use the default
                # implementation from this file.
                galaxy_config = getattr(config_object, "galaxy_config", None)
                if callable(galaxy_config):
                    galaxy_config = galaxy_config()
                if galaxy_config is None:
                    galaxy_config = setup_galaxy_config(
                        galaxy_db_path,
                        use_test_file_dir=not self.testing_shed_tools,
                        default_install_db_merged=True,
                        default_tool_conf=self.default_tool_conf,
                        datatypes_conf=self.datatypes_conf_override,
                        prefer_template_database=getattr(config_object, "prefer_template_database", False),
                        log_format=self.log_format,
                        conda_auto_init=getattr(config_object, "conda_auto_init", False),
                        conda_auto_install=getattr(config_object, "conda_auto_install", False),
                        use_shared_connection_for_amqp=getattr(config_object, "use_shared_connection_for_amqp", False),
                        allow_tool_conf_override=self.allow_tool_conf_override,
                        allow_path_paste=getattr(config_object, "allow_path_paste", False),
                    )

                    isolate_galaxy_config = getattr(config_object, "isolate_galaxy_config", False)
                    if isolate_galaxy_config:
                        galaxy_config["config_dir"] = tempdir

                    self._saved_galaxy_config = galaxy_config

            if galaxy_config is not None:
                handle_galaxy_config_kwds = handle_config or getattr(config_object, "handle_galaxy_config_kwds", None)
                if handle_galaxy_config_kwds is not None:
                    handle_galaxy_config_kwds(galaxy_config)

            init_fast_app = caching_fast_app_factory
            custom_init_fast_app = getattr(config_object, "init_fast_app", None)
            if custom_init_fast_app is not None:
                init_fast_app = custom_init_fast_app
            server_wrapper = launch_server(
                lambda: WebAppBundle.from_galaxy_web_app(
                    self.build_galaxy_web_app(galaxy_config, init_fast_app=init_fast_app)
                ),
                galaxy_config=galaxy_config,
                config_object=config_object,
            )
            self.server_wrappers.append(server_wrapper)
        else:
            log.info(f"Functional tests will be run against test external Galaxy server {self.external_galaxy}")
            # Ensure test file directory setup even though galaxy config isn't built.
            ensure_test_file_dir_set()

    def build_galaxy_web_app(self, galaxy_config, init_fast_app: FastAppFactory = init_galaxy_fast_app) -> GalaxyWebApp:
        web_app = build_galaxy_web_app(galaxy_config, init_fast_app=init_fast_app)
        self.app = web_app.galaxy_app
        return web_app

    def build_galaxy_app(self, galaxy_config):
        self.app = build_galaxy_app(galaxy_config)
        return self.app

    def _ensure_config_object(self, config_object):
        if config_object is None:
            config_object = self
        return config_object

    def run_tool_test(
        self, tool_id: str, index: int = 0, resource_parameters: dict[str, Any] | None = None, **kwd
    ) -> None:
        if resource_parameters is None:
            resource_parameters = {}
        _, _, url = target_url_parts()
        galaxy_interactor_kwds = {
            "galaxy_url": url,
            "master_api_key": get_admin_api_key(),
            "api_key": get_user_api_key(),
            "keep_outputs_dir": None,
        }
        galaxy_interactor = GalaxyInteractorApi(**galaxy_interactor_kwds)
        # Cut down default timeout to 60 seconds within tests run via
        # GalaxyTestDriver. Does not affect tests run via galaxy-tool-util,
        # which use a much longer timeout.
        maxseconds = kwd.pop("maxseconds", self.maxseconds)
        verify_tool(
            tool_id=tool_id,
            test_index=index,
            galaxy_interactor=galaxy_interactor,
            resource_parameters=resource_parameters,
            test_data_resolver=TestDataResolver(),
            maxseconds=maxseconds,
            **kwd,
        )


def drive_test(test_driver_class):
    """Instantiate driver class, run, and exit appropriately."""
    test_driver = test_driver_class()
    sys.exit(test_driver.run())


__all__ = (
    "copy_database_template",
    "build_logger",
    "drive_test",
    "FRAMEWORK_UPLOAD_TOOL_CONF",
    "FRAMEWORK_SAMPLE_TOOLS_CONF",
    "FRAMEWORK_DATATYPES_CONF",
    "database_conf",
    "get_webapp_global_conf",
    "setup_galaxy_config",
    "TestDriver",
    "wait_for_http_server",
)
