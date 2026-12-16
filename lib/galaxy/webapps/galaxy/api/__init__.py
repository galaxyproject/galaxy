"""
This module *does not* contain API routes. It exclusively contains dependencies to be used in FastAPI routes
"""

import inspect
from collections.abc import (
    AsyncGenerator,
    Callable,
)
from contextlib import aclosing
from enum import StrEnum
from string import Template
from typing import (
    Any,
    cast,
    Literal,
    NamedTuple,
    TypeVar,
)
from urllib.parse import (
    urlencode,
    urljoin,
)

from a2wsgi.wsgi import build_environ
from a2wsgi.wsgi_typing import Environ
from fastapi import (
    APIRouter,
    Form,
    Header,
    Path,
    Query,
    Request,
    Response,
    Security,
)
from fastapi.exceptions import RequestValidationError
from fastapi.params import Depends
from fastapi.routing import APIRoute
from fastapi.security import (
    APIKeyCookie,
    APIKeyHeader,
    APIKeyQuery,
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from fastapi.types import DecoratedCallable
from pydantic import (
    UUID4,
    ValidationError,
)
from pydantic.main import BaseModel
from routes import (
    Mapper,
    request_config,
)
from starlette.datastructures import (
    Headers,
    URL,
)
from starlette.routing import (
    Match,
    NoMatchFound,
)
from starlette.types import Scope

try:
    from starlette_context import context as request_context
except ImportError:
    request_context = None  # type: ignore[assignment]

from galaxy import (
    app as galaxy_app,
    model,
    web,
)
from galaxy.exceptions import (
    AdminRequiredException,
    UserCannotRunAsException,
    UserRequiredException,
)
from galaxy.managers.session import GalaxySessionManager
from galaxy.managers.users import UserManager
from galaxy.model import User
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.structured_app import StructuredApp
from galaxy.tool_util.parameters import (
    HasToolParameters,
    to_json_schema_string,
    ToolState,
)
from galaxy.web.framework.decorators import require_admin_message
from galaxy.webapps.base.api import (
    acquire_request_session_slot,
    long_request_turn,
)
from galaxy.webapps.base.controller import BaseAPIController
from galaxy.webapps.galaxy.api.cbv import cbv
from galaxy.work.context import (
    GalaxyAbstractRequest,
    GalaxyAbstractResponse,
    SessionRequestContext,
)

API_KEY_HEADER_NAME = "x-api-key"

api_key_query = APIKeyQuery(name="key", auto_error=False)
api_key_header = APIKeyHeader(name=API_KEY_HEADER_NAME, auto_error=False)
api_key_cookie = APIKeyCookie(name="galaxysession", auto_error=False)
api_bearer_token = HTTPBearer(auto_error=False)


def get_app() -> StructuredApp:
    return cast(StructuredApp, galaxy_app.app)


async def get_app_with_request_session(request: Request) -> AsyncGenerator[StructuredApp, None]:
    app = get_app()
    request_id = request_context.data["X-Request-ID"]
    # Wait for a session slot before anything can check a connection out, see RequestSessionLimiter.
    slot = await acquire_request_session_slot(app.model.engine, request)
    app.model.set_request_id(request_id)
    app.install_model.set_request_id(request_id)
    try:
        yield app
    finally:
        try:
            app.model.unset_request_id(request_id)
            app.install_model.unset_request_id(request_id)
        finally:
            # Nothing waits on a slot with a timeout, so a slot that is not given back is never recovered.
            if slot is not None:
                slot.release()


DependsOnApp = cast(StructuredApp, Depends(get_app_with_request_session))


async def wait_for_long_request_turn(request: Request) -> AsyncGenerator[None, None]:
    async with long_request_turn(get_app().model.engine, request):
        yield


#: For the ``dependencies`` of a route that holds its session while it waits on something slow,
#: see ``long_request_turn``. Route dependencies run before the ones that take the session slot.
LongRequest = Depends(wait_for_long_request_turn)


T = TypeVar("T")


class GalaxyTypeDepends(Depends):
    """Variant of fastapi Depends that can also work on WSGI Galaxy controllers."""

    def __init__(self, callable, dep_type):
        super().__init__(callable)
        self.galaxy_type_depends = dep_type


def depends(dep_type: type[T], app=get_app_with_request_session) -> T:
    async def _do_resolve(request: Request):
        # An exception thrown in at the yield leaves the loop. aclosing runs the teardown of app()
        # right then, not when the generator is garbage collected.
        async with aclosing(app(request)) as app_generator:
            async for _dep in app_generator:
                yield _dep.resolve(dep_type)

    return cast(T, GalaxyTypeDepends(_do_resolve, dep_type))


def get_session_manager(app: StructuredApp = DependsOnApp) -> GalaxySessionManager:
    # TODO: find out how to adapt dependency for Galaxy/Report/TS
    return GalaxySessionManager(app.model)


def get_session(
    session_manager=cast(GalaxySessionManager, Depends(get_session_manager)),
    security: IdEncodingHelper = depends(IdEncodingHelper),
    galaxysession: str = Security(api_key_cookie),
) -> model.GalaxySession | None:
    if galaxysession:
        session_key = security.decode_guid(galaxysession)
        if session_key:
            return session_manager.get_session_from_session_key(session_key)
        # TODO: What should we do if there is no session? Since this is the API, maybe nothing is the right choice?
    return None


def get_api_user(
    user_manager: UserManager = depends(UserManager),
    key: str = Security(api_key_query),
    x_api_key: str = Security(api_key_header),
    bearer_token: HTTPAuthorizationCredentials = Security(api_bearer_token),
    run_as: DecodedDatabaseIdField | None = Header(
        default=None,
        title="Run as User",
        description=(
            "The user ID that will be used to effectively make this API call. "
            "Only admins and designated users can make API calls on behalf of other users."
        ),
    ),
) -> User | None:
    api_key = key or x_api_key
    access_token = bearer_token.credentials if bearer_token else None
    if not (api_key or access_token):
        # Return before the run_as check: anonymous requests never run as anyone.
        return None
    user = user_manager.by_credentials(api_key, access_token)
    if run_as:
        if user_manager.user_can_do_run_as(user):
            return user_manager.by_id(run_as)
        else:
            raise UserCannotRunAsException
    return user


def get_user(
    galaxy_session=cast(model.GalaxySession | None, Depends(get_session)),
    api_user=cast(User | None, Depends(get_api_user)),
) -> User | None:
    if galaxy_session:
        return galaxy_session.user
    return api_user


def get_required_user(
    galaxy_session=cast(model.GalaxySession | None, Depends(get_session)),
    api_user=cast(User | None, Depends(get_api_user)),
) -> User:
    if galaxy_session and (user := galaxy_session.user):
        return user
    if api_user:
        return api_user
    raise UserRequiredException


class UrlBuilder:
    def __init__(self, request: Request):
        self.request = request

    def __call__(self, name: str, **path_params):
        qualified = path_params.pop("qualified", False)
        # starlette does not support query parameters in url_path_for: https://github.com/encode/starlette/issues/560
        query_params = path_params.pop("query_params", None)
        try:
            if qualified:
                if name == "/":
                    url = str(self.request.base_url)
                else:
                    url = str(self.request.url_for(name, **path_params))
            else:
                url = self._url_path_for(name, **path_params)
            if query_params:
                url = f"{url}?{urlencode(query_params)}"
            return url
        except NoMatchFound:
            # Fallback to legacy WSGI url_for for routes not registered with FastAPI
            if query_params:
                path_params.update(query_params)
            url = web.url_for(name, **path_params)
            if qualified and not url.startswith(("http://", "https://")):
                # routes.url_for has no thread-local request_config in an ASGI
                # request, so qualify the URL using the FastAPI request base_url.
                url = str(self.request.base_url).rstrip("/") + url
            return url

    def _url_path_for(self, name: str, **path_params) -> str:
        """O(1) route lookup using the app's pre-built name index.

        The index is built once at startup in initialize_fast_app and maps
        route names to their route objects, replacing Starlette's O(n)
        linear scan with a direct dict lookup.
        """
        candidates = self.request.app.state.route_name_index.get(name)
        if candidates is not None:
            for route in candidates:
                try:
                    return route.url_path_for(name, **path_params)
                except NoMatchFound:
                    pass
            raise NoMatchFound(name, path_params)
        # Fallback for names not in the index (e.g. Mount sub-routes)
        return self.request.app.url_path_for(name, **path_params)


class GalaxyASGIRequest(GalaxyAbstractRequest):
    """Wrapper around Starlette/FastAPI Request object.

    Implements the GalaxyAbstractRequest interface to provide access to some properties
    of the request commonly used."""

    __request: Request

    def __init__(self, request: Request):
        self.__request = request
        self.__environ: Environ | None = None

    @property
    def base(self) -> str:
        return str(self.__request.base_url)

    @property
    def url_path(self) -> str:
        scope = self.__request.scope
        url = self.base
        if root_path := scope.get("root_path"):
            url = urljoin(url, root_path)
        return url

    @property
    def url(self) -> URL:
        return self.__request.url

    @property
    def host(self) -> str:
        return self.__request.base_url.netloc

    @property
    def environ(self) -> Environ:
        """
        Fallback WSGI environ.

        This is not a full environ, there is no body. This is only meant to make routes.url_for work.
        """
        if self.__environ is None:
            self.__environ = build_environ(self.__request.scope, None)  # type: ignore[arg-type]
        return self.__environ

    @property
    def headers(self):
        return self.__request.headers

    @property
    def remote_host(self) -> str:
        # was available in wsgi and is used create_new_session
        return self.host

    @property
    def remote_addr(self) -> str | None:
        # was available in wsgi and is used create_new_session
        # not sure what to do here...
        return None

    @property
    def is_secure(self) -> bool:
        return self.__request.url.scheme == "https"

    def get_cookie(self, name):
        return self.__request.cookies.get(name)


class GalaxyASGIResponse(GalaxyAbstractResponse):
    """Wrapper around Starlette/FastAPI Response object.

    Implements the GalaxyAbstractResponse interface to provide access to some properties
    of the response object commonly used."""

    def __init__(self, response: Response):
        self.__response = response

    @property
    def headers(self):
        return self.__response.headers

    def set_cookie(
        self,
        key: str,
        value: str = "",
        max_age: int | None = None,
        expires: int | None = None,
        path: str = "/",
        domain: str | None = None,
        secure: bool = False,
        httponly: bool = False,
        samesite: Literal["lax", "strict", "none"] | None = "lax",
    ) -> None:
        """Set a cookie."""
        self.__response.set_cookie(
            key,
            value,
            max_age=max_age,
            expires=expires,
            path=path,
            domain=domain,
            secure=secure,
            httponly=httponly,
            samesite=samesite,
        )


DependsOnUser = cast(User, Depends(get_required_user))


def get_current_history_from_session(galaxy_session: model.GalaxySession | None) -> model.History | None:
    if galaxy_session:
        return galaxy_session.current_history
    return None


def fix_url_for(mapper: Mapper, galaxy_request: GalaxyASGIRequest):
    rc = request_config()
    rc.environ = galaxy_request.environ
    rc.mapper = mapper
    if hasattr(rc, "using_request_local"):
        rc.request_local = lambda: rc
        rc = request_config()


def get_trans(
    request: Request,
    response: Response,
    app: StructuredApp = DependsOnApp,
    user=cast(User | None, Depends(get_user)),
    galaxy_session=cast(model.GalaxySession | None, Depends(get_session)),
) -> SessionRequestContext:
    url_builder = UrlBuilder(request)
    galaxy_request = GalaxyASGIRequest(request)
    galaxy_response = GalaxyASGIResponse(response)
    if mapper := getattr(app, "legacy_mapper", None):
        fix_url_for(mapper, galaxy_request)
    return SessionRequestContext(
        app=app,
        user=user,
        galaxy_session=galaxy_session,
        url_builder=url_builder,
        request=galaxy_request,
        response=galaxy_response,
        history=get_current_history_from_session(galaxy_session),
    )


DependsOnTrans: SessionRequestContext = cast(SessionRequestContext, Depends(get_trans))


def get_admin_user(trans: SessionRequestContext = DependsOnTrans):
    if not trans.user_is_admin:
        raise AdminRequiredException(require_admin_message(trans.app.config, trans.user))
    return trans.user


AdminUserRequired = Depends(get_admin_user)


class BaseGalaxyAPIController(BaseAPIController):
    app: StructuredApp

    def __init__(self, app: StructuredApp):
        super().__init__(app)


class RestVerb(StrEnum):
    get = "GET"
    head = "HEAD"
    post = "POST"
    put = "PUT"
    patch = "PATCH"
    delete = "DELETE"
    options = "OPTIONS"


class FrameworkRouter(APIRouter):
    """A FastAPI Router tailored to Galaxy."""

    admin_user_dependency: Any

    def wrap_with_alias(
        self, verb: RestVerb, *args: Any, alias: str | None = None, **kwd: Any
    ) -> Callable[[DecoratedCallable], DecoratedCallable]:
        """
        Wraps FastAPI methods with additional alias keyword, require_admin and CORS handling.

        @router.get("/api/thing", alias="/api/deprecated_thing") will then create
        routes for /api/thing and /api/deprecated_thing.
        """
        kwd = self._handle_galaxy_kwd(kwd)
        include_in_schema = kwd.pop("include_in_schema", True)

        # True, or an APICorsRoute subclass such as DatasetBytesCorsRoute that the deployment can turn off.
        allow_cors = kwd.pop("allow_cors", False)
        cors_route_class: type[APICorsRoute] = APICorsRoute if allow_cors is True else allow_cors
        if allow_cors:
            assert (
                "route_class_override" not in kwd
            ), "Cannot use allow_cors on route and specify `route_class_override`"
            kwd["route_class_override"] = cors_route_class

        def decorate_route(route, include_in_schema=include_in_schema):
            # Decorator solely exists to allow passing `route_class_override` to add_api_route
            def decorated_route(func):
                self.add_api_route(
                    route,
                    endpoint=func,
                    methods=[verb],
                    include_in_schema=include_in_schema,
                    **kwd,
                )

                if allow_cors:
                    self._add_cors_preflight_route(route, cors_route_class)

                return func

            return decorated_route

        routes = []
        for path in self.construct_aliases(args[0], alias):
            if path != "/" and path.endswith("/"):
                routes.append(decorate_route(path, include_in_schema=False))
            else:
                routes.append(decorate_route(path))

        def dec(f: DecoratedCallable) -> DecoratedCallable:
            for route in routes:
                f = route(f)
            return f

        return dec

    def _add_cors_preflight_route(self, path: str, route_class: type["APICorsRoute"]) -> None:
        # Several verbs on one path may set allow_cors (e.g. GET and HEAD); one OPTIONS route serves them all.
        # It takes none of the verb route's kwargs: a preflight carries no credentials, and its empty body
        # can't be rendered by the verb's response_class (e.g. GalaxyFileResponse).
        full_path = self.prefix + path
        for existing in self.routes:
            if (
                isinstance(existing, APIRoute)
                and existing.path == full_path
                and RestVerb.options in (existing.methods or ())
            ):
                return
        self.add_api_route(
            path,
            endpoint=lambda: None,
            methods=[RestVerb.options],
            include_in_schema=False,
            route_class_override=route_class,
        )

    @staticmethod
    def construct_aliases(path: str, alias: str | None):
        yield path
        if path != "/" and not path.endswith("/"):
            yield f"{path}/"
        if alias:
            yield alias
            if not alias == "/" and not alias.endswith("/"):
                yield f"{alias}/"

    def get(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        """Extend FastAPI.get to accept a require_admin Galaxy flag."""
        return self.wrap_with_alias(RestVerb.get, *args, **kwd)

    def patch(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        """Extend FastAPI.patch to accept a require_admin Galaxy flag."""
        return self.wrap_with_alias(RestVerb.patch, *args, **kwd)

    def put(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        """Extend FastAPI.put to accept a require_admin Galaxy flag."""
        return self.wrap_with_alias(RestVerb.put, *args, **kwd)

    def post(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        """Extend FastAPI.post to accept a require_admin Galaxy flag."""
        return self.wrap_with_alias(RestVerb.post, *args, **kwd)

    def delete(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        """Extend FastAPI.delete to accept a require_admin Galaxy flag."""
        return self.wrap_with_alias(RestVerb.delete, *args, **kwd)

    def options(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        return self.wrap_with_alias(RestVerb.options, *args, **kwd)

    def head(self, *args: Any, **kwd: Any) -> Callable[[DecoratedCallable], DecoratedCallable]:
        return self.wrap_with_alias(RestVerb.head, *args, **kwd)

    def _handle_galaxy_kwd(self, kwd):
        require_admin = kwd.pop("require_admin", False)
        if require_admin:
            if "dependencies" in kwd:
                kwd["dependencies"].append(self.admin_user_dependency)
            else:
                kwd["dependencies"] = [self.admin_user_dependency]

        public = kwd.pop("public", False)
        openapi_extra = kwd.pop("openapi_extra", {})
        if public:
            openapi_extra["security"] = []
        if openapi_extra:
            kwd["openapi_extra"] = openapi_extra

        unstable = kwd.pop("unstable", False)
        if unstable:
            warning = "**Warning**: This API is unstable and may change without notice.\n\n"
            if "description" in kwd:
                kwd["description"] = warning + kwd["description"]
            else:
                kwd["description"] = warning

        return kwd

    @property
    def cbv(self) -> Callable[[type[T]], type[T]]:
        """Short-hand for frequently used Galaxy-pattern of FastAPI class based views.

        Creates a class-based view for for this router, for more information see:
        https://fastapi-utils.davidmontague.xyz/user-guide/class-based-views/
        """
        return cbv(self)


class Router(FrameworkRouter):
    admin_user_dependency = AdminUserRequired
    user_dependency = DependsOnUser


class APICorsRoute(APIRoute):
    """
    Sends CORS headers, allowing any origin but never credentials.

    Also exposes the headers that browser-side readers of byte ranges (igv.js, JBrowse) need.
    """

    # Only CORS safe-listed request headers (https://developer.mozilla.org/en-US/docs/Glossary/CORS-safelisted_request_header)
    allow_headers = "Accept,Accept-Language,Content-Language,Content-Type,Range"
    expose_headers = "Content-Range, Accept-Ranges, Content-Length"

    def cors_enabled(self) -> bool:
        return True

    def get_route_handler(self) -> Callable:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            if not self.cors_enabled():
                return await original_route_handler(request)
            try:
                response: Response = await original_route_handler(request)
            except Exception as exc:
                # Find and use FastAPI's exception handler
                handler = None
                for exc_class, exc_handler in request.app.exception_handlers.items():
                    if isinstance(exc, exc_class):
                        handler = exc_handler
                        break

                if handler is None:
                    raise exc

                # Call the handler - it's already a callable that takes (request, exc)
                response = await handler(request, exc)
            # Credentials are never allowed, so the wildcard is enough and the response is the same for every origin.
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Max-Age"] = "600"
            response.headers["Access-Control-Expose-Headers"] = self.expose_headers
            if request.method == RestVerb.options:
                response.headers["Access-Control-Allow-Headers"] = self.allow_headers
            return response

        return custom_route_handler


class AnonymousCorsRoute(APICorsRoute):
    """Sends CORS headers while its group is listed in the `anonymous_cors_routes` config option."""

    cors_group: str

    def cors_enabled(self) -> bool:
        return self.cors_group in get_app().config.anonymous_cors_route_groups


class LandingCorsRoute(AnonymousCorsRoute):
    cors_group = "landings"


class DatasetBytesCorsRoute(AnonymousCorsRoute):
    cors_group = "dataset_bytes"


class APIContentTypeRoute(APIRoute):
    """
    Determines endpoint to match using content-type.
    """

    match_content_type: str

    def accept_matches(self, scope: Scope) -> tuple[Match, Scope]:
        content_type_header = Headers(scope=scope).get("content-type", None)
        if not content_type_header:
            return Match.PARTIAL, scope
        if self.match_content_type not in content_type_header:
            return Match.NONE, scope
        return Match.FULL, scope

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        accept_match, accept_scope = self.accept_matches(scope)
        if accept_match == Match.NONE:
            return accept_match, accept_scope
        match, child_scope = super().matches(accept_scope)
        return (
            match if match.value < accept_match.value else accept_match,
            child_scope,
        )


def as_form(cls: type[BaseModel]):
    """
    Adds an as_form class method to decorated models. The as_form class method
    can be used with FastAPI endpoints.

    See https://github.com/tiangolo/fastapi/issues/2387#issuecomment-731662551
    """
    new_params = [
        inspect.Parameter(
            field_name,
            inspect.Parameter.POSITIONAL_ONLY,
            default=(Form(field.default) if not field.is_required() else Form(...)),
        )
        for field_name, field in cls.model_fields.items()
    ]

    async def _as_form(**data):
        try:
            return cls(**data)
        except ValidationError as e:
            raise RequestValidationError(e.errors())

    sig = inspect.signature(_as_form)
    sig = sig.replace(parameters=new_params)
    _as_form.__signature__ = sig  # type: ignore[attr-defined]
    cls.as_form = _as_form  # type: ignore[attr-defined]
    return cls


def json_schema_response_for_tool_state_model(
    state_type: type[ToolState], has_parameters: HasToolParameters
) -> Response:
    pydantic_model = state_type.parameter_model_for(has_parameters)
    json_str = to_json_schema_string(pydantic_model)
    return Response(content=json_str, media_type="application/json")


async def try_get_request_body_as_json(request: Request) -> Any | None:
    """Returns the request body as a JSON object if the content type is JSON."""
    if "application/json" in request.headers.get("content-type", ""):
        body = await request.json()
        return body
    return None


search_description_template = Template("""A mix of free text and GitHub-style tags used to filter the index operation.

## Query Structure

GitHub-style filter tags (not be confused with Galaxy tags) are tags of the form
`<tag_name>:<text_no_spaces>` or `<tag_name>:'<text with potential spaces>'`. The tag name
*generally* (but not exclusively) corresponds to the name of an attribute on the model
being indexed (i.e. a column in the database).

If the tag is quoted, the attribute will be filtered exactly. If the tag is unquoted,
generally a partial match will be used to filter the query (i.e. in terms of the implementation
this means the database operation `ILIKE` will typically be used).

Once the tagged filters are extracted from the search query, the remaining text is just
used to search various documented attributes of the object.

## GitHub-style Tags Available

${tags}

## Free Text

Free text search terms will be searched against the following attributes of the
${model_name}s: ${freetext}.

""")


class IndexQueryTag(NamedTuple):
    tag: str
    description: str
    alias: str | None = None
    admin_only: bool = False

    def as_markdown(self):
        desc = self.description
        if alias := self.alias:
            desc += f" (The tag `{alias}` can be used a short hand alias for this tag to filter on this attribute.)"
        if self.admin_only:
            desc += " This tag is only available for requests using admin keys and/or sessions."
        return f"`{self.tag}`\n: {desc}"


def search_query_param(model_name: str, tags: list, free_text_fields: list) -> str | None:
    tags_markdown_str = "\n\n".join([t.as_markdown() for t in tags])
    description = search_description_template.safe_substitute(
        model_name=model_name, tags=tags_markdown_str, freetext=", ".join([f"`{t}`" for t in free_text_fields])
    )
    return Query(
        default=None,
        title="Search query.",
        description=description,
    )


LandingUuidPathParam: UUID4 = Path(
    ...,
    title="Landing UUID",
    description="The UUID used to identify a persisted landing request.",
)
