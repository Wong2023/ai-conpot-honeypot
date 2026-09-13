#!/usr/bin/env python3
"""Interactive setup wizard for the AI honeypot.

Asks for a cloud provider, model and API key, then writes the .env file that
docker-compose.yml reads. Nothing here is required at runtime: you can also
create .env by hand (OPENAI_API_KEY=..., AI_MODEL=...).
"""

import argparse
import getpass
import os
import sys
import re
from urllib.parse import urlsplit

MODELS = [
    ("gpt-4o-mini", "fast and cheap - recommended default"),
    ("gpt-4.1-nano", "cheapest, slightly less capable"),
    ("gpt-4.1-mini", "smarter, moderate price"),
    ("gpt-4o", "smartest, most expensive"),
]


def ask_secret(prompt):
    # getpass reads from the console (msvcrt on Windows, /dev/tty on Unix),
    # so with piped stdin it would block forever - use plain input then.
    if not sys.stdin.isatty():
        return input(prompt).strip()
    try:
        return getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Setup cancelled.")
    except Exception:
        # getpass needs a real terminal; fall back to visible input
        return input(prompt).strip()


def ask(prompt, default=None):
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Setup cancelled.")
    return answer or default


def verify_key(api_key, model, base_url):
    """Make a minimal request against the selected OpenAI-compatible API."""
    try:
        import httpx
        from openai import OpenAI
    except ImportError:
        print("! Install openai/httpx or explicitly use --no-verify.")
        return False
    try:
        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            http_client=httpx.Client(trust_env=False),
            timeout=20.0,
            max_retries=0,
        )
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=1,
        )
        print("+  Key verified: the API answered and the model is available.")
        return True
    except Exception as e:
        print(
            f"! Key test failed ({type(e).__name__}). Check endpoint and model access."
        )
        return ask("   Continue anyway? [y/N]", "n").lower() == "y"
    finally:
        if "client" in locals():
            client.close()


def validate_settings(api_key, model, base_url):
    for value in (api_key, model):
        if not value or not re.fullmatch(r"[A-Za-z0-9_./:@+-]+", value):
            raise ValueError("Key and model must be safe single-line values.")
    endpoint = urlsplit(base_url)
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
        or not re.fullmatch(r"https://[A-Za-z0-9./:_-]+", base_url)
    ):
        raise ValueError(
            "Use an HTTPS endpoint without credentials or query parameters."
        )


def main():
    parser = argparse.ArgumentParser(description="AI honeypot setup wizard")
    parser.add_argument(
        "--output",
        default=".env",
        help="where to write the configuration (default: .env)",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="do not test the API key against OpenAI",
    )
    args = parser.parse_args()

    print("=" * 60)
    print("  AI HONEYPOT SETUP WIZARD")
    print("  This will create the configuration file for Docker Compose.")
    print("=" * 60)

    if os.path.exists(args.output):
        print(f"\n!  {args.output} already exists.")
        if ask("   Overwrite it? [y/N]", "n").lower() != "y":
            print("Aborted, existing file was kept.")
            sys.exit(0)

    print("\n--- Step 1: AI provider ---")
    print("  1) OpenAI")
    print("  2) Hugging Face Inference API")
    provider_choice = ask("Choose [1-2]", "1")
    while provider_choice not in {"1", "2"}:
        provider_choice = ask("Choose 1 or 2", "1")
    if provider_choice == "2":
        provider = "huggingface"
        base_url = ask(
            "Hugging Face endpoint", "https://api-inference.huggingface.co/v1/"
        )
        print(
            "Using the original integration endpoint. Verify model availability before use."
        )
        model = ask("Hugging Face model or deployed endpoint")
        while not model:
            model = ask("Model name is required")
        key_label = "Hugging Face access token"
    else:
        provider = "openai"
        base_url = "https://api.openai.com/v1"
        print("\n--- OpenAI model ---")
        for i, (name, note) in enumerate(MODELS, start=1):
            print(f"  {i}) {name}  ({note})")
        print("  5) enter a custom model name")
        choice = ask("Choose [1-5]", "1")
        model = (
            MODELS[int(choice) - 1][0]
            if choice in ("1", "2", "3", "4")
            else ask("Model name", "gpt-4o-mini")
        )
        key_label = "OpenAI API key"
    api_key = ""
    while not api_key:
        api_key = ask_secret(f"{key_label}: ")
        if not api_key:
            print("!  Empty key, try again (or press Ctrl+C to abort).")
    try:
        validate_settings(api_key, model, base_url)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    print(f"+ Selected provider: {provider}")
    print(f"+ Selected model: {model}")

    if not args.no_verify:
        print("\nTesting the selected provider (one tiny request)...")
        if not verify_key(api_key, model, base_url):
            print("Aborted, nothing was written.")
            sys.exit(1)

    with open(args.output, "w", encoding="utf-8") as f:
        f.write(f"AI_PROVIDER={provider}\nOPENAI_API_KEY={api_key}\n")
        f.write(f"AI_MODEL={model}\nAI_BASE_URL={base_url}\n")
    print(f"\n+ Configuration written to {args.output}. Keep this file out of Git.")

    print("\n" + "=" * 60)
    print("  DONE. Next steps:")
    print("    docker compose up -d --force-recreate conpot")
    print("    http://localhost:8080     # HMI dashboard")
    print("    python test_modbus.py     # optional Modbus self-test")
    print("    docker compose logs -f    # watch attacker activity + AI")
    print("=" * 60)


if __name__ == "__main__":
    main()
