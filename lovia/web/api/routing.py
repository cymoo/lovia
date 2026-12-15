"""The auth guard runs before the body is read: the API's route class, and a
check in front of routes that class can't reach."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

try:
    from fastapi import Depends, FastAPI, Request, Response, routing
    from fastapi.routing import APIRoute
    from starlette.middleware import Middleware
    from starlette.types import ASGIApp, Message, Receive, Scope, Send
except ImportError as exc:  # pragma: no cover - depends on optional env
    from .._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

# From FastAPI 0.137 an included route is no longer copied with the include's
# dependencies: FastAPI asks the original route for its handler while this
# (private) variable holds the route as included. Absent before 0.137.
_included = getattr(routing, "_effective_route_context_var", None)


class GuardedRoute(APIRoute):
    """A route whose ``dependencies=`` pass before its body is read.

    FastAPI reads and parses a declared body first, so a request the guard
    refuses would be buffered in full. Here a body-less route runs the
    dependencies, and its endpoint answers with the route's own handler; the
    route itself stays declared whole, for the OpenAPI schema. Every API
    router takes this as its ``route_class``.
    """

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        self._declared = endpoint, kwargs
        super().__init__(path, endpoint, **kwargs)  # calls get_route_handler

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        included = _included.get() if _included is not None else None
        route = (
            included
            if included is not None and included.original_route is self
            else self
        )
        if route.body_field is None or not route.dependencies:
            return super().get_route_handler()
        path = route.path
        endpoint, kwargs = self._declared
        if route is not self:  # what the including app resolved, not declared
            kwargs = {
                **kwargs,
                "response_class": route.response_class,
                "strict_content_type": route.strict_content_type,
            }
        unguarded = APIRoute(
            path,
            endpoint,
            **{
                **kwargs,
                "dependencies": None,
                "dependency_overrides_provider": route.dependency_overrides_provider,
            },
        )
        answer = unguarded.get_route_handler()

        async def guarded(request: Request, response: Response) -> Response:
            answered = await answer(request)
            # What a dependency set (a cookie, a status): FastAPI adds it to an
            # endpoint's value, never to a Response it returns.
            answered.headers.raw.extend(response.headers.raw)
            if response.status_code:
                answered.status_code = response.status_code
            return answered

        return APIRoute(
            path,
            guarded,
            dependencies=route.dependencies,
            dependency_overrides_provider=route.dependency_overrides_provider,
            response_model=None,
        ).get_route_handler()


_ADMITTED = "lovia.admitted"
_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"]


def guard_first(
    app: FastAPI, guard: Callable[..., Any], covers: Callable[[str], bool]
) -> None:
    """Answer an HTTP request ``guard`` refuses before any route reads its body.

    For routes of someone else's router, where neither ``GuardedRoute`` nor
    an include's ``dependencies=`` runs ahead of the body. A request whose
    path (under any ``root_path``) ``covers`` goes through ``guard`` alone
    first: a refusal is answered as ``app`` answers errors; an admitted one
    passes on unchanged, with any body the guard read. This only answers
    sooner: the routes keep their own ``dependencies=[Depends(guard)]``.
    Call it before ``app`` starts.
    """
    check = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    # The same dicts, not copies: what is added to the app later counts too.
    check.exception_handlers = app.exception_handlers
    check.dependency_overrides = app.dependency_overrides

    @check.api_route("/{path:path}", methods=_METHODS, dependencies=[Depends(guard)])
    async def admitted(request: Request) -> None:
        request.scope[_ADMITTED] = True

    # Innermost, below CORS and the deployer's own middleware, as routes are.
    app.user_middleware.append(Middleware(_GuardFirst, check=check, covers=covers))


class _GuardFirst:
    def __init__(
        self, app: ASGIApp, *, check: ASGIApp, covers: Callable[[str], bool]
    ) -> None:
        self.app, self.check, self.covers = app, check, covers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.covers(_route_path(scope)):
            await self.app(scope, receive, send)
            return
        read: list[Message] = []

        async def recorded() -> Message:
            read.append(await receive())
            return read[-1]

        checked = dict(scope)  # what the check's routing adds stays there

        async def refusal(message: Message) -> None:
            if _ADMITTED not in checked:
                await send(message)

        await self.check(checked, recorded, refusal)
        if _ADMITTED not in checked:
            return

        async def replayed() -> Message:
            return read.pop(0) if read else await receive()

        await self.app(scope, replayed, send)


def _route_path(scope: Scope) -> str:
    # As Starlette routes: a path may or may not carry the root_path.
    path: str = scope["path"]
    root: str = scope.get("root_path", "").rstrip("/")
    if root and (path == root or path.startswith(root + "/")):
        return path[len(root) :]
    return path
