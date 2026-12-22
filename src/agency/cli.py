"""Command-line entry points for the backend."""

import argparse

import uvicorn

from agency.config import ConfigurationError, load_settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="agency")
    parser.add_argument("command", choices=("serve", "check-config"))
    parser.add_argument("--host", help="Override the configured bind address for this run")
    parser.add_argument("--ssl-certfile", help="Optional TLS certificate for secure mobile microphone access")
    parser.add_argument("--ssl-keyfile", help="Optional TLS private key matching --ssl-certfile")
    args = parser.parse_args()
    if bool(args.ssl_certfile) != bool(args.ssl_keyfile):
        parser.error("--ssl-certfile and --ssl-keyfile must be provided together")
    try:
        settings = load_settings(require_api_key=False)
    except ConfigurationError as exc:
        parser.error(str(exc))

    if args.command == "check-config":
        print("Model configuration is valid. API key was not required or read.")
        return
    if not settings.openrouter_api_key:
        print("OPENROUTER_API_KEY is not set; the office will start in degraded mode.")
    uvicorn.run(
        "agency.api:app", host=args.host or settings.api_host, port=settings.api_port,
        ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile,
    )


if __name__ == "__main__":
    main()
