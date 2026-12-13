from aiogram import Router

from . import add, edit, post


def build_router() -> Router:
    router = Router(name="posts")
    router.include_routers(post.router.build(), add.router.build(), edit.router.build())
    return router
