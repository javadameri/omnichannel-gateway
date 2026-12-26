import sys

from .security import generate_api_key


def main(argv: list[str]) -> int:
    if argv[:1] == ["gen-key"]:
        import secrets
        print(f"GATEWAY_API_KEYS={generate_api_key()}")
        print(f"GATEWAY_WEBHOOK_SECRET={secrets.token_urlsafe(32)}")
        return 0
    print("usage: python -m gateway.cli gen-key", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
