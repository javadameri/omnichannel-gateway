"""One-off helper, NOT part of the service image. Logs in to Eitaa once and prints a session string
for the gateway:  eitaa1:<...>

  python tools/make_eitaa_session.py        (needs fnceitaa installed: requirements-eitaa.txt, Python >= 3.10)

It runs the library's own OTP login (phone, code, optional two-step password typed in the terminal) but with an
IN-MEMORY session store, so nothing is written to disk and no OS keychain is needed.
The printed string gives FULL control of the account: treat it like a password.
Each login registers a new device on the account. Use a TEST account first: fnceitaa is unofficial and
identifies itself with Eitaa's web-app credentials, so the account may be restricted.
Not Verified: written from the library source (commit fe5555b), never run against real Eitaa.
"""
import sys

if sys.version_info < (3, 10):
    sys.exit("Python 3.10+ is required (this is {}.{}). Use Docker: see docs/LIVE-TEST-EITAA.md".format(*sys.version_info[:2]))

import asyncio
import dataclasses
import getpass
import os

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))   # run from anywhere
from gateway.adapters.eitaa import MemorySessionStore, session_to_string  # noqa: E402


async def main() -> int:
    from fnceitaa import AccountClient
    from fnceitaa.errors import PasswordRequiredError

    saved = {}
    client = AccountClient(str(MemorySessionStore.path), auto_login=False)
    client._store = MemorySessionStore(None, on_change=lambda s: saved.__setitem__("session", s))
    try:
        await client.connect()                    # nothing to load: only marks the client ready
        phone = input("Phone number (09... or +country code): ").strip()
        challenge = await client.request_code(phone)         # ONE live OTP request, never retried
        print("Code response: %s (length %s, timeout %s)" % (challenge.delivery, challenge.length, challenge.timeout),
              file=sys.stderr)
        code = getpass.getpass("Login code (hidden): ")
        try:
            await client.sign_in(code)
        except PasswordRequiredError:
            await client.sign_in_password(getpass.getpass("Two-step password (hidden): "))
    except Exception as exc:  # noqa: BLE001
        print("Login failed: %s %s" % (type(exc).__name__, getattr(exc, "rpc_type", "")), file=sys.stderr)
        return 1
    finally:
        await client.disconnect()
    session = saved.get("session")
    if session is None:
        print("Login finished but no session was saved.", file=sys.stderr)
        return 1
    print("logged in as user id %s" % session.user_id, file=sys.stderr)
    print("--- session string below: keep it secret ---", file=sys.stderr)
    print(session_to_string(dataclasses.asdict(session)))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
