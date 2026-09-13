# Cloud AI setup

Run `python setup_honeypot.py`, select OpenAI or Hugging Face, select a model,
then enter that provider's key. The wizard writes `AI_BASE_URL`, `AI_MODEL`,
`OPENAI_API_KEY` and an informational `AI_PROVIDER` to `.env`.
The existing OpenAI-compatible runtime uses the same configuration for both.

Hugging Face defaults to `https://router.huggingface.co/v1`. Copy a supported
model ID (including any provider suffix) from its Inference Providers example.
A Hub repository is not automatically a hosted model. No Llama 3B model is
hardcoded or guaranteed available. A fine-tuned model needs a compatible
hosted deployment before it can be selected. A dedicated endpoint must expose
OpenAI-compatible Chat Completions; use its documented HTTPS base URL.

References:
- https://huggingface.co/docs/inference-providers/tasks/chat-completion
- https://huggingface.co/docs/inference-endpoints

Verification sends one small request and can incur provider charges. Use
`--no-verify` for offline configuration only; it does not prove model access.
No real Hugging Face token is included or required by automated tests.
Keep keys private and do not commit custom `--output` files.

After changing `.env`, run `docker compose up -d --force-recreate conpot`.
A restart alone does not reload environment variables. The wizard replaces
the selected output file after confirmation: back up unrelated custom settings
first. Local inference remains configurable manually as described in OLLAMA.md.

## Runtime state migration

`data/factory_state.json` is removed from Git tracking. Before pulling this
change, stop Conpot and back up the file outside the checkout. Git can remove
the old tracked copy or refuse the pull if it has local modifications.
Restore the backup after pulling to keep your plant state and history, then
start Conpot. The restored file is ignored by `data/` in `.gitignore`.
Do not force checkout over local changes.

`data/conpot_events.json` remains an ignored, append-only local event journal.
Without a state file Conpot uses DEFAULT_STATE and creates runtime files when
it starts/saves, provided `/data` is writable. Other users' runtime state should
never be committed as configuration.
