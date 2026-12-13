from aiogram import Router

from . import about, help, settings, start


def build_router() -> Router:
    router = Router(name="basic")
    router.include_routers(
        start.router.build(), help.router.build(), settings.router.build(), about.router.build()
    )
    return router
