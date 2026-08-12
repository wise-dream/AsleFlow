from aiogram import Router

from . import add, edit, social


def build_router() -> Router:
    router = Router(name="socials")
    router.include_routers(social.router.build(), add.router.build(), edit.router.build())
    return router
