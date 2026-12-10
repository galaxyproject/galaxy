from pathlib import Path

from yaml import safe_load

from galaxy.files.templates.examples import get_example
from galaxy.files.templates.manager import raw_config_to_catalog
from galaxy.files.templates.models import (
    DSpaceFileSourceConfiguration,
    FigshareFileSourceConfiguration,
    FileSourceTemplate,
    FileSourceTemplateCatalog,
    FtpFileSourceConfiguration,
    GithubFileSourceConfiguration,
    HALFileSourceConfiguration,
    PosixFileSourceConfiguration,
    S3FSFileSourceConfiguration,
    template_to_configuration,
    WebdavFileSourceConfiguration,
)
from galaxy.util import galaxy_directory
from galaxy.util.config_templates import (
    read_oauth2_info_from_configuration,
    TemplateVariableSelect,
)

# API example server - all data is public and anyone can create keys and buckets
GALAXY_TEST_PLAY_MINIO_KEY = "LEHFJDNqSA4xcJmmezU7"
GALAXY_TEST_PLAY_MINIO_SECRET = "E3ycZrp2nV8WscER8HqgsPPL2aFc2uuTbRchelcX"
GALAXY_TEST_PLAY_MINIO_BUCKET = "gxtest1"

LIBRARY_AWS = """
- id: aws_bucket
  name: Amazon Bucket
  description: An Amazon S3 Bucket
  variables:
    bucket_name:
      type: string
      help: Name of bucket to use when connecting to AWS resources.
  secrets:
    access_key:
      help: AWS access key to use when connecting to AWS resources.
    secret_key:
      help: AWS secret key to use when connecting to AWS resources.
  configuration:
    type: s3fs
    key: '{{ secrets.access_key}}'
    secret: '{{ secrets.secret_key}}'
    bucket: '{{ variables.bucket_name}}'
"""


def test_aws_s3_config():
    template_library = _parse_template_library(LIBRARY_AWS)
    s3_template = _assert_has_one_template(template_library)
    assert s3_template.description == "An Amazon S3 Bucket"
    configuration_obj = template_to_configuration(
        s3_template,
        {"bucket_name": "sec3"},
        {"access_key": "sec1", "secret_key": "sec2"},
        user_details={},
        environment={},
    )

    # expanded configuration should validate with template expansions...
    assert isinstance(configuration_obj, S3FSFileSourceConfiguration)
    configuration = configuration_obj.model_dump()

    assert configuration["type"] == "s3fs"
    assert configuration["key"] == "sec1"
    assert configuration["secret"] == "sec2"
    assert configuration["bucket"] == "sec3"


LIBRARY_HOME_DIRECTORY = """
- id: home_directory
  name: Home Directory
  description: Your Home Directory on this System
  configuration:
    type: posix
    root: "/home/{{ user.username}}/"
"""


def test_a_posix_template():
    template_library = _parse_template_library(LIBRARY_HOME_DIRECTORY)
    posix_template = _assert_has_one_template(template_library)
    assert posix_template.description == "Your Home Directory on this System"
    configuration_obj = template_to_configuration(
        posix_template,
        {},
        {},
        user_details={"username": "foobar"},
        environment={},
    )

    # expanded configuration should validate with template expansions...
    assert isinstance(configuration_obj, PosixFileSourceConfiguration)
    configuration = configuration_obj.model_dump()

    assert configuration["type"] == "posix"
    assert configuration["root"] == "/home/foobar/"


LIBRARY_FTP = """
- id: ftp
  name: Generic FTP Server
  description: Generic FTP configuration with all configuration options exposed.
  configuration:
    type: ftp
    host: "{{ variables.host }}"
    user: "{{ variables.user }}"
    port: "{{ variables.port }}"
    passwd: "{{ secrets.password }}"
    writable: "{{ variables.writable }}"
  variables:
    host:
      type: string
      help: Host of FTP Server to Connect to.
    user:
      type: string
      help: Username to connect with.
    writable:
      type: boolean
      help: Is this an FTP server you have permission to write to?
      default: false
    port:
      type: integer
      help: Port used to connect to the FTP server.
      default: 21
  secrets:
    password:
      help: Password to connect to FTP server with.
"""


def test_ftp():
    template_library = _parse_template_library(LIBRARY_FTP)
    ftp_template = _assert_has_one_template(template_library)
    configuration_obj = template_to_configuration(
        ftp_template,
        {"host": "ftp.galaxyproject.org", "user": "john", "port": 22, "writable": True},
        {"password": "mycoolpassword123"},
        user_details={},
        environment={},
    )

    # expanded configuration should validate with template expansions...
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    configuration = configuration_obj.model_dump()

    assert configuration["type"] == "ftp"
    assert configuration["host"] == "ftp.galaxyproject.org"
    # Not optional but it does specify a default so the configuration object does
    assert configuration["port"] == 22
    assert configuration["passwd"] == "mycoolpassword123"
    assert configuration["user"] == "john"


LIBRARY_FTP_NO_PORT = """
- id: ftp_no_port
  name: FTP (no port specified)
  description: Generic FTP configuration with no port specified.
  configuration:
    type: ftp
    host: "{{ variables.host }}"
    user: "{{ variables.user }}"
    passwd: "{{ secrets.password }}"
    writable: "{{ variables.writable }}"
  variables:
    host:
      type: string
      help: Host of FTP Server to Connect to.
    user:
      type: string
      help: Username to connect with.
    writable:
      type: boolean
      help: Is this an FTP server you have permission to write to?
  secrets:
    password:
      help: Password to connect to FTP server with.
"""


def test_ftp_no_port_template():
    template_library = _parse_template_library(LIBRARY_FTP_NO_PORT)
    ftp_template = _assert_has_one_template(template_library)
    configuration_obj = template_to_configuration(
        ftp_template,
        {"host": "ftp.galaxyproject.org", "user": "john", "writable": True},
        {"password": "mycoolpassword123"},
        user_details={},
        environment={},
    )

    # expanded configuration should validate with template expansions...
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    configuration = configuration_obj.model_dump()

    assert configuration["type"] == "ftp"
    assert configuration["host"] == "ftp.galaxyproject.org"
    # Not optional but it does specify a default so the configuration object does
    assert configuration["port"] == 21
    assert configuration["passwd"] == "mycoolpassword123"
    assert configuration["user"] == "john"


LIBRARY_FTP_WITH_DEFAULT_SFTP_PORT = """
- id: ftp
  name: Generic SFTP Server
  description: Generic SFTP configuration with all configuration options exposed.
  configuration:
    type: ftp
    host: "{{ variables.host }}"
    user: "{{ variables.user }}"
    port: "{{ variables.port }}"
    passwd: "{{ secrets.password }}"
    writable: "{{ variables.writable }}"
  variables:
    host:
      type: string
      help: Host of SFTP Server to Connect to.
    user:
      type: string
      help: Username to connect with.
    writable:
      type: boolean
      help: Is this an SFTP server you have permission to write to?
    port:
      type: integer
      help: Port used to connect to the SFTP server.
      optional: true
      default: 22
  secrets:
    password:
      help: Password to connect to SFTP server with.
"""


def test_ftp_default_to_sftp_port():
    template_library = _parse_template_library(LIBRARY_FTP_WITH_DEFAULT_SFTP_PORT)
    ftp_template = _assert_has_one_template(template_library)
    configuration_obj = template_to_configuration(
        ftp_template,
        {"host": "ftp.galaxyproject.org", "user": "john", "writable": True},
        {"password": "mycoolpassword123"},
        user_details={},
        environment={},
    )

    # expanded configuration should validate with template expansions...
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    configuration = configuration_obj.model_dump()

    assert configuration["type"] == "ftp"
    assert configuration["host"] == "ftp.galaxyproject.org"
    # Using the template default for not supplied values
    assert configuration["port"] == 22
    assert configuration["passwd"] == "mycoolpassword123"
    assert configuration["user"] == "john"


def test_s3fs_endpoint_building():
    s3fs_template = _get_example_template("s3fs_by_host_and_port.yml")
    configuration_obj = template_to_configuration(
        s3fs_template,
        {
            "host": "play.min.io",
            "access_key": GALAXY_TEST_PLAY_MINIO_KEY,
            "port": 9000,
            "connection_path": "",
            "secure": True,
            "bucket": GALAXY_TEST_PLAY_MINIO_BUCKET,
        },
        {"secret_key": GALAXY_TEST_PLAY_MINIO_SECRET},
        user_details={},
        environment={},
    )

    # expanded configuration should validate with template expansions...
    assert isinstance(configuration_obj, S3FSFileSourceConfiguration)
    assert configuration_obj.endpoint_url == "https://play.min.io:9000/"
    assert configuration_obj.key == GALAXY_TEST_PLAY_MINIO_KEY
    assert configuration_obj.secret == GALAXY_TEST_PLAY_MINIO_SECRET
    assert configuration_obj.anon is False
    assert configuration_obj.bucket == GALAXY_TEST_PLAY_MINIO_BUCKET


def test_production_aws_public_bucket():
    aws_public_bucket_template = _get_example_template("production_aws_public_bucket.yml")
    configuration_obj = template_to_configuration(
        aws_public_bucket_template,
        {
            "bucket": "encode-public",
        },
        {},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, S3FSFileSourceConfiguration)
    assert configuration_obj.anon is True
    assert configuration_obj.bucket == "encode-public"


def test_production_aws_public_bucket_strips_s3_scheme():
    aws_public_bucket_template = _get_example_template("production_aws_public_bucket.yml")
    configuration_obj = template_to_configuration(
        aws_public_bucket_template,
        {
            "bucket": "s3://1000genomes/",
        },
        {},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, S3FSFileSourceConfiguration)
    assert configuration_obj.bucket == "1000genomes"


def test_production_dspace():
    dspace_template = _get_example_template("production_dspace.yml")
    for token in ("abc", ""):
        configuration_obj = template_to_configuration(
            dspace_template,
            {"api_url": "https://demo.dspace.org/server/api"},
            {"token": token},
            user_details={},
            environment={},
        )
        assert isinstance(configuration_obj, DSpaceFileSourceConfiguration)
        assert configuration_obj.api_url == "https://demo.dspace.org/server/api"
        assert configuration_obj.token == token


def test_production_figshare():
    figshare_template = _get_example_template("production_figshare.yml")
    for api_url, token in (("https://api.figshare.com/v3", "abc"), ("https://api.figshare.com/v2", "")):
        configuration_obj = template_to_configuration(
            figshare_template, {"api_url": api_url}, {"token": token}, user_details={}, environment={}
        )
        assert isinstance(configuration_obj, FigshareFileSourceConfiguration)
        assert configuration_obj.api_url == api_url
        assert configuration_obj.token == token


def test_production_dcache():
    dcache_template = _get_example_template("production_dcache.yml")
    for token in ("abc", ""):
        configuration_obj = template_to_configuration(
            dcache_template,
            {"base_url": "https://hifis-storage-ht.desy.de:2880", "root": "/OpenPortal/public-data"},
            {"token": token},
            user_details={},
            environment={},
        )
        assert isinstance(configuration_obj, WebdavFileSourceConfiguration)
        assert configuration_obj.root == "/OpenPortal/public-data"
        assert configuration_obj.token == token
        assert configuration_obj.login is None


def test_production_coscine_s3():
    coscine_template = _get_example_template("production_coscine_s3.yml")
    configuration_obj = template_to_configuration(
        coscine_template,
        {"bucket": "my-resource", "access_key": "abc"},
        {"secret_key": "s3cr3t"},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, S3FSFileSourceConfiguration)
    assert configuration_obj.endpoint_url == "https://global.datastorage.nrw"
    assert configuration_obj.addressing_style == "virtual"
    assert configuration_obj.bucket == "my-resource"
    assert configuration_obj.key == "abc"
    assert configuration_obj.secret == "s3cr3t"
    assert configuration_obj.writable is False


def test_production_github_oauth():
    github_template = _get_example_template("production_github.yml")
    assert github_template.variables is not None
    owner, repository = github_template.variables[:2]
    assert isinstance(owner, TemplateVariableSelect)
    assert isinstance(repository, TemplateVariableSelect)
    assert owner.options_provider is not None
    assert owner.options_provider.kind == "github_authorized_repository_owners"
    assert repository.options_provider is not None
    assert repository.options_provider.depends_on == ["org"]
    configuration_obj = template_to_configuration(
        github_template,
        {"org": "galaxyproject", "repo": "galaxy"},
        {},
        user_details={},
        environment={"oauth2_client_id": "the-client-id", "oauth2_client_secret": "the-client-secret"},
        implicit={"oauth2_access_token": "gho_token"},
    )
    assert isinstance(configuration_obj, GithubFileSourceConfiguration)
    assert configuration_obj.org == "galaxyproject"
    assert configuration_obj.repo == "galaxy"
    # The injected access token replaces the client credentials in the resolved config.
    assert configuration_obj.oauth2_access_token == "gho_token"
    dumped = configuration_obj.model_dump()
    assert "oauth2_client_id" not in dumped
    assert "oauth2_client_secret" not in dumped
    # Omitted optional branch expands to an empty string, not a template error.
    assert configuration_obj.branch == ""


def test_github_oauth_client_info_readable_before_variables():
    # Reading the oauth2 client fields happens at authorize/status time, before the user
    # provides variables. The github configuration references {{ variables.* }}, so this must
    # not fail even though those variables are not yet available.
    github_template = _get_example_template("production_github.yml")
    client_pair, scope = read_oauth2_info_from_configuration(
        github_template.configuration,
        user_details={},
        environment={"oauth2_client_id": "cid", "oauth2_client_secret": "csecret"},
    )
    assert client_pair.client_id == "cid"
    assert client_pair.client_secret == "csecret"
    assert scope is None


def test_production_github_oauth_with_branch_and_writable():
    github_template = _get_example_template("production_github.yml")
    configuration_obj = template_to_configuration(
        github_template,
        {"org": "me", "repo": "data", "branch": "main", "writable": True},
        {},
        user_details={},
        environment={"oauth2_client_id": "cid", "oauth2_client_secret": "csecret"},
        implicit={"oauth2_access_token": "gho_token"},
    )
    assert isinstance(configuration_obj, GithubFileSourceConfiguration)
    assert configuration_obj.branch == "main"
    assert configuration_obj.writable is True
    assert configuration_obj.oauth2_access_token == "gho_token"


def test_production_hal():
    template = _get_example_template("production_hal.yml")
    configuration = template_to_configuration(template, {}, {}, user_details={}, environment={})
    assert isinstance(configuration, HALFileSourceConfiguration)
    assert configuration.api_url == "https://api.hal.science/search/"
    assert configuration.writable is False
    configuration = template_to_configuration(
        template,
        {"api_url": "https://api.hal.science/search/FRANCE-GRILLES/"},
        {},
        user_details={},
        environment={},
    )
    assert isinstance(configuration, HALFileSourceConfiguration)
    assert configuration.api_url == "https://api.hal.science/search/FRANCE-GRILLES/"


def _ftp_production_template_variables(host, root=None, **extra):
    variables = {
        "host": host,
        "user": "anonymous",
        "port": 21,
        "writable": False,
    }
    if root is not None:
        variables["root"] = root
    variables.update(extra)
    return variables


def test_production_ftp_plain_host_no_root_v0():
    template = _get_example_template_by_version("production_ftp.yml", 0)
    configuration_obj = template_to_configuration(
        template,
        _ftp_production_template_variables("ftp.example.org"),
        {"password": ""},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    assert configuration_obj.host == "ftp.example.org"
    assert configuration_obj.root is None


def test_production_ftp_plain_host_no_root_v1():
    template = _get_example_template_by_version("production_ftp.yml", 1)
    configuration_obj = template_to_configuration(
        template,
        _ftp_production_template_variables("ftp.example.org", tls=False),
        {"password": ""},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    assert configuration_obj.host == "ftp.example.org"
    assert configuration_obj.root is None


def test_production_ftp_host_with_path_no_root_v0():
    template = _get_example_template_by_version("production_ftp.yml", 0)
    configuration_obj = template_to_configuration(
        template,
        _ftp_production_template_variables("ftp.example.org/pub/"),
        {"password": ""},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    assert configuration_obj.host == "ftp.example.org"
    assert configuration_obj.root == "/pub/"


def test_production_ftp_host_with_path_no_root_v1():
    template = _get_example_template_by_version("production_ftp.yml", 1)
    configuration_obj = template_to_configuration(
        template,
        _ftp_production_template_variables("ftp.example.org/pub/", tls=False),
        {"password": ""},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    assert configuration_obj.host == "ftp.example.org"
    assert configuration_obj.root == "/pub/"


def test_production_ftp_host_with_path_blank_root():
    template = _get_example_template_by_version("production_ftp.yml", 0)
    configuration_obj = template_to_configuration(
        template,
        _ftp_production_template_variables("ftp.example.org/pub/", root=""),
        {"password": ""},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    assert configuration_obj.host == "ftp.example.org"
    assert configuration_obj.root == "/pub/"


def test_production_ftp_plain_host_blank_root():
    template = _get_example_template_by_version("production_ftp.yml", 0)
    configuration_obj = template_to_configuration(
        template,
        _ftp_production_template_variables("ftp.example.org", root=""),
        {"password": ""},
        user_details={},
        environment={},
    )
    assert isinstance(configuration_obj, FtpFileSourceConfiguration)
    assert configuration_obj.host == "ftp.example.org"
    assert configuration_obj.root is None


def test_examples_parse():
    # Ensure every YAML example in `packages/files/src/galaxy/files/templates/examples/` parses without error
    examples_dir = (
        Path(galaxy_directory()) / "packages" / "files" / "src" / "galaxy" / "files" / "templates" / "examples"
    )
    for example_file in examples_dir.glob("*.yml"):
        _assert_example_parses(example_file.name)


def _assert_example_parses(filename: str):
    # just parsing it does the validation - using the assert function name for clarify
    # though.
    _get_example_library(filename)


def _get_example_template(filename: str) -> FileSourceTemplate:
    return _assert_has_one_template(_get_example_library(filename))


def _get_example_template_by_version(filename: str, version: int) -> FileSourceTemplate:
    catalog = _get_example_library(filename)
    for template in catalog.root:
        if template.version == version:
            return template
    raise AssertionError(f"No template with version {version} in {filename}")


def _get_example_library(filename: str) -> FileSourceTemplateCatalog:
    as_str = get_example(filename)
    return _parse_template_library(as_str)


def _assert_has_one_template(catalog: FileSourceTemplateCatalog) -> FileSourceTemplate:
    assert len(catalog.root) == 1
    template = catalog.root[0]
    return template


def _parse_template_library(contents: str) -> FileSourceTemplateCatalog:
    raw_contents = safe_load(contents)
    return raw_config_to_catalog(raw_contents)
