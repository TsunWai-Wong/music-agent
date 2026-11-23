## Code Style & Conventions

- **Keep It Simple:** Prefer simple, direct and minimalist solutions. Avoid unnecessary complexity, overengineering, or fancy approaches.
- **No global variables or hard-coded values:** Do not use global variables, and do not hard-code tunable values in code. Marking a module-level name `Final` or writing it in `UPPER_CASE` does not make it acceptable. This covers limits and bounds (for example minimum and maximum song counts, text lengths, list sizes), defaults, thresholds, weights, timeouts, retry counts, URLs, model names, and file paths. Each such value must live in exactly one of these places:
  - **`.env`** (with a placeholder in `.env.example`) for secrets and values that differ between machines or deployments: API keys, URLs, providers, model names.
  - **`config.toml`** (committed) for application tuning that is reviewed with the code and shared by every environment: limits, bounds, defaults, pool sizes. Add the key named after its `Settings` field; never put secrets here.
  - **A parameter** of the function or method that uses it, supplied by its caller.

  `src/config.py` (the `Settings` class) loads both files into one typed object and validates them. A new setting is declared there and listed in exactly one of `.env.example` or `config.toml`. Pass configuration in (hand down `Settings` or the specific values) instead of importing it as a global.

  Env vars that only Docker Compose or a skill script reads are not `Settings` fields, because the app never reads them. List them in `.env.example`, with a comment that says what reads them.
- **Minimize inline comments:** Prefer clear, self-explanatory code over comments. Avoid inline comments unless they explain a non-obvious, exceptional, or otherwise important piece of logic.
- **Short comments:** Write comments in short, simple sentences and cover only the important details. Keep docstrings short too.
- **Long notes:** Put long explanations in `docs/`, not in code comments.
- **Function names:** Name functions and methods in `verb_object` form, and keep the names short.
- **Internal names:** Prefix methods, module-level functions, and attributes with a single underscore when they are only used inside their class or module. Do not use a double underscore.
- **PEP 8/257 documentation:** All classes, methods, and functions must have appropriate PEP-style (Google style) docstrings describing their purpose and, where useful, their parameters, return values.
- **Type hints:** All function and method parameters must have explicit type hints, and all functions and methods must have an explicit return type annotation. Use precise types rather than overly broad types such as `Any` whenever practical.

## Checks

Before you commit, run these. All must pass.

- `uv run ruff check .` and `uv run ruff format .`
- `uv run mypy`
- `uv run pytest`

Use `# type: ignore[code]` only when the code is right and mypy cannot see it, such as a third-party library with wrong types. Say why in a short comment.

When committing, do not include Claude as the co-author. Start the message with a [Conventional Commits](https://www.conventionalcommits.org/) type, such as `feat:`, `fix:`, `docs:`, `refactor:`, `test:` or `chore:`.

When opening a PR, fill in `.github/pull_request_template.md`. `gh pr create --body` does not use it on its own.