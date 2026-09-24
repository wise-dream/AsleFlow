from aiogram import F, Router
from aiogram.types import Message

from bot.i18n import Translator

from . import basic, menu, posts, socials


async def fallback(message: Message, t: Translator) -> None:
    await message.answer(t("fallback"))


def build_router() -> Router:
    root = Router(name="root")
    # A router's own handlers run before its children's, so the catch-all
    # lives in its own router, included last.
    last = Router(name="fallback")
    last.message.register(fallback, F.text)
    root.include_routers(
        menu.router.build(),
        basic.build_router(),
        socials.build_router(),
        posts.build_router(),
        last,
    )
    return root
