from __future__ import annotations

from fastapi import APIRouter

from lovia.web.extensions import Extension, ExtensionContext


def extension(ctx: ExtensionContext) -> Extension:
    router = APIRouter()

    @router.get("/ping")
    async def ping() -> dict[str, str]:
        return {"pong": ctx.data.name}

    return Extension(router=router)
