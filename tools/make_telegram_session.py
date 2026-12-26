"""Create a Telegram StringSession. NOT part of the service or the Docker image.

    pip install telethon
    python tools/make_telegram_session.py

It asks for api_id/api_hash (https://my.telegram.org), then your phone, the login code and, if set,
your two-step password. The printed string gives FULL control of that Telegram account: treat it like
a password, store it in your own system (never in a repository), and never run two processes with the
same session at once (Telegram revokes it: AUTH_KEY_DUPLICATED).

Status: written from Telethon's documented API; not run (no Telethon in the authoring environment).
"""
import sys

if sys.version_info < (3, 9):
    sys.exit("Python 3.9+ is required (this is {}.{}). Use Docker: see docs/LIVE-TEST-TELEGRAM.md".format(*sys.version_info[:2]))

import asyncio
import getpass
import os

from telethon import TelegramClient
from telethon.sessions import StringSession

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))   # run from anywhere
from gateway.adapters.telegram import parse_proxy  # noqa: E402


async def main() -> None:
    api_id = int(input("api_id: ").strip())
    api_hash = getpass.getpass("api_hash: ").strip()
    proxy = parse_proxy(os.environ.get("GATEWAY_TELEGRAM_PROXY"))   # optional, e.g. socks5://host:1080
    async with TelegramClient(StringSession(), api_id, api_hash, proxy=proxy) as client:   # prompts for phone/code/password
        me = await client.get_me()
        print(f"\nLogged in as id={me.id}. SESSION STRING (secret):\n{client.session.save()}")


if __name__ == "__main__":
    asyncio.run(main())
