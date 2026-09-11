#!/usr/bin/env python3
"""Interactive setup wizard for the AI honeypot.

Asks for an OpenAI API key and a model, then writes the .env file that
docker-compose.yml reads. Nothing here is required at runtime: you can also
create .env by hand (OPENAI_API_KEY=..., AI_MODEL=...).
"""

import argparse
import getpass
import os
import sys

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
        return ""
    except Exception:
        # getpass needs a real terminal; fall back to visible input
        return input(prompt).strip()


def ask(prompt, default=None):
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        return default
    return answer or default


def verify_key(api_key, model):
    """Make a minimal API call to check both the key and model access."""
    try:
        import httpx
        from openai import OpenAI
    except ImportError:
        print("!  openai/httpx not installed here - skipping the key test.")
        print("   (They are only required inside Docker, this is fine.)")
        return True
    try:
        client = OpenAI(base_url="https://api-inference.huggingface.co/v1/", api_key=api_key, http_client=httpx.Client(trust_env=False),#changed for hugging face
                        timeout=20.0)
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=1,
        )
        print("+  Key verified: the API answered and the model is available.")
        return True
    except Exception as e:
        print(f"!  Key test failed: {e}")
        return ask("   Continue anyway? [y/N]", "n").lower() == "y"


def main():
    parser = argparse.ArgumentParser(description="AI honeypot setup wizard")
    parser.add_argument("--output", default=".env",
                        help="where to write the configuration (default: .env)")
    parser.add_argument("--no-verify", action="store_true",
                        help="do not test the API key against OpenAI")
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

    print("\n--- Step 1 of 2: OpenAI API key ---")
    print("Get one at https://platform.openai.com/api-keys")
    print("(input is hidden; paste with Ctrl+V / right-click)")
    api_key = ""
    while not api_key:
        api_key = ask_secret("Paste your API key and press Enter: ")
        if not api_key:
            print("!  Empty key, try again (or press Ctrl+C to abort).")
    #if not api_key.startswith("sk-"):
     #   print("!  Warning: OpenAI keys usually start with 'sk-'.")
      #  if ask("   Use it anyway? [y/N]", "n").lower() != "y":
       #     print("Aborted.")
       #     sys.exit(1)
       #changed for hugging face

    print("\n--- Step 2 of 2: AI model ---")
    for i, (name, note) in enumerate(MODELS, start=1):
        print(f"  {i}) {name}  ({note})")
    print("  5) enter a custom model name")
    choice = ask("Choose [1-5]", "1")
    if choice in ("1", "2", "3", "4"):
        model = MODELS[int(choice) - 1][0]
    else:
        model = ask("Model name", "gpt-4o-mini")
    print(f"+  Selected model: {model}")

    if not args.no_verify:
        print("\nTesting the key against OpenAI (one tiny request)...")
        if not verify_key(api_key, model):
            print("Aborted, nothing was written.")
            sys.exit(1)

    with open(args.output, "w") as f:
        f.write(f"OPENAI_API_KEY={api_key}\n")
        f.write(f"AI_MODEL={model}\n")
        f.write(f"OPENAI_BASE_URL=https://api-inference.huggingface.co/v1/\n")#changed for hugging face
    print(f"\n+  Configuration written to {args.output} (gitignored, never committed)")

    print("\n" + "=" * 60)
    print("  DONE. Next steps:")
    print("    docker compose up -d      # build and start the honeypot")
    print("    http://localhost:8080     # HMI dashboard")
    print("    python test_modbus.py     # optional Modbus self-test")
    print("    docker compose logs -f    # watch attacker activity + AI")
    print("=" * 60)


if __name__ == "__main__":
    main()
