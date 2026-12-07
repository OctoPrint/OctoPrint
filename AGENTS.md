# Working in this repository

This is a fork of [OctoPrint](https://octoprint.org) (`upstream` remote) that is being
developed as **DecaPrint**. The rebrand is **not applied yet**: the Python package,
console script, config directory, plugin API and most docs still say
`octoprint` / `OctoPrint`. Keep it that way unless a rename is explicitly requested.

**The plugin API is frozen.** An OctoPrint plugin must run unmodified on DecaPrint;
never remove, rename or incompatibly change anything a plugin can depend on. See
[Plugin API compatibility](#plugin-api-compatibility).

DecaPrint is a server plus web UI for controlling consumer 3D printers. Back end is
Python (Flask for the app, Tornado for HTTP/WebSocket, SockJS for push), front end is
Knockout.js with jQuery on Bootstrap 2. Everything is driven by a plugin system.

## Quick start

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -e ".[develop,plugins,docs]"
prek install                      # git hook, pre-commit compatible
octoprint serve                   # http://127.0.0.1:5000
```

`octoprint -b /tmp/basedir serve` keeps test data out of the real basedir
(`~/.octoprint`, `%APPDATA%\OctoPrint` on Windows, appdirs dir on macOS).
`octoprint serve --debug` (or `octoprint -v serve`) gives verbose logging.

[go-task](https://taskfile.dev) wraps the common commands (`task --list` for all):

| Command | Does |
| --- | --- |
| `task install-dev` | editable install with `develop,plugins,docs` extras |
| `task test-unit` | `pytest` |
| `task test-e2e` | Playwright suite (starts a server if needed) |
| `task test-qunit` | QUnit JS unit tests |
| `task pre-commit` | `prek run --all-files` (ruff, djlint, prettier, eslint, …) |
| `task docs-build` | Sphinx → `docs/_build` |
| `task babel-refresh` / `babel-compile` / `babel-bundle` | translations |
| `task update-assets` | rebuild `.css` from `.less` |

## Layout

| Path | Contents |
| --- | --- |
| `src/octoprint/` | the application package (installed as `octoprint`, entry point `octoprint:main`) |
| `src/octoprint/server/` | Flask app, `Server` bootstrap, Tornado/SockJS, REST API, views |
| `src/octoprint/plugin/` | plugin manager, plugin info, mixin types |
| `src/octoprint/plugins/` | 21 bundled plugins (serial connector, virtual printer, softwareupdate, …) |
| `src/octoprint/printer/` | `PrinterInterface` and the standard printer implementation |
| `src/octoprint/filemanager/` | file manager and storage backends (`storage/common.py` = interface) |
| `src/octoprint/settings/` | `Settings` singleton, `config.yaml` handling, defaults |
| `src/octoprint/schema/` | pydantic models for config (`schema/config/`) and API payloads |
| `src/octoprint/access/` | users, groups, permissions |
| `src/octoprint/slicing/` | slicing manager; slicers are plugins |
| `src/octoprint/events.py` | event constants and the event manager |
| `src/octoprint/cli/` | Click commands (`serve`, `daemon`, `config`, `plugins`, `user`, `dev`, …) |
| `src/octoprint/static/` | LESS, JS SPA (`js/app`), JS client library (`js/app/client`), vendored libs |
| `src/octoprint/templates/` | Jinja2 templates |
| `src/octoprint/util/` | helpers; `util/comm.py` is only a deprecated shim |
| `src/octoprint_client/` | requests/websocket client for the API |
| `src/octoprint_setuptools/` | legacy plugin helpers (deprecated, ruff bans importing it) |
| `tests/` | pytest suite mirroring the package layout, plus `http_api`, `playwright`, `static/js` |
| `docs/` | Sphinx docs; `docs/api`, `docs/plugins`, `docs/development` are the useful ones |
| `translations/` | gettext sources (`.pot`, `de`) — compiled copies are bundled into the package |

## How a request is served

1. `octoprint.main()` → Click group `octoprint.cli.octo` → `serve` command.
2. `init_platform()` then `Server.run()` in `server/__init__.py`. `Server` is a large
   class whose `_setup_*` methods create the singletons (`settings`, `pluginManager`,
   `printer`, `fileManager`, `slicingManager`, `eventManager`, `userManager`, …). Those
   are module-level globals imported all over the codebase.
3. Flask `app` serves the UI (`server/views.py`, templates) and the REST API
   (`server/api/*.py`, blueprint `api` mounted at `/api`).
4. Tornado `Application` + `CustomHTTPServer` wrap the Flask WSGI app and serve SockJS
   at `/sockjs`.

REST endpoints live in `server/api/<area>.py`, are imported at the bottom of
`server/api/__init__.py`, and use `@api.route(...)` plus permission decorators from
`octoprint.access.permissions.Permissions`. API versioning uses the
`X-OctoPrint-Api-Version` header (`api_versioned` helper).

## Settings

`settings()` is a process-wide singleton. Values are a layered chain map:
pydantic defaults → overlays → `config.yaml` in the basedir. **Defaults come from the
pydantic models**, not from a hand-written dict (`settings/__init__.py` builds them via
`Config().model_dump(by_alias=True)`), so adding a config option means adding a field
with an attribute docstring to `src/octoprint/schema/config/<section>.py`. The docs for
`config.yaml` are generated from those models (`docs/sphinxext/pydanticext.py`).

Read with `settings.get(["section", "key"])`; plugin-scoped settings go through
`PluginSettings` (`self._settings` in a `SettingsPlugin`).

## Plugins

A plugin is a module exposing `__plugin_implementation__`, `__plugin_hooks__` and
metadata (`__plugin_name__`, `__plugin_version__`, `__plugin_pythoncompat__`, …) —
see `src/octoprint/plugin/core.py` and `plugin/types.py` for the mixins
(`StartupPlugin`, `UiPlugin`, `AssetPlugin`, `TemplatePlugin`, `BlueprintPlugin`,
`SimpleApiPlugin`, `SettingsPlugin`, `EventHandlerPlugin`, `SlicerPlugin`, `MfaPlugin`,
…). Discovery is via the `octoprint.plugin` entry point, the `plugins` folder in the
basedir, and bundled modules under `octoprint.plugins.*`. Hooks are invoked with
`call_plugin(...)`.

Scaffold a plugin with `octoprint dev plugin:new`; migrate legacy packaging with
`octoprint dev plugin:migrate-to-pyproject`. Docs: `docs/plugins/`.

## Plugin API compatibility

**The OctoPrint plugin API is a hard compatibility contract.** DecaPrint is a drop-in
replacement, so a plugin written against OctoPrint must run unmodified. Never remove,
rename, reorder or incompatibly change anything a plugin can depend on. Additions are
welcome; breaking changes are not — not even with a deprecation period. The old name
stays, permanently.

The contract covers at least:

- every mixin in `octoprint.plugin` / `plugin/types.py`, its base classes, methods,
  properties and signatures (new parameters must be optional and appended);
- the public names in `octoprint.plugin` and `octoprint.plugin.core` (`Plugin`,
  `PluginInfo`, `PluginManager`, `PluginSettings`, `PluginFlags`, the exception
  types, `call_plugin`, …);
- `PluginSettings` accessors (`get`, `set_int`, `global_*`, the deprecated camelCase
  aliases, `add_overlay`, …);
- module level `__plugin_*` metadata in `ControlProperties` and the attributes of
  `PluginInfo`;
- hook names documented in `docs/plugins/hooks.rst`, including the dynamic
  `<phase>`/`<dialog>` forms, and the helper contracts plugins provide through
  `__plugin_helpers__`;
- event names in `octoprint.events.Events`, permission keys in
  `octoprint.access.permissions.Permissions`, and the `octoprint.plugin` entry point
  group;
- the JS client plugin API (`OctoPrintClient.registerPluginComponent`,
  `OctoPrint.plugins`, `getSimpleApiUrl`, `simpleApiGet`, `simpleApiCommand`,
  `getBlueprintUrl`).

Extend the frozen baseline whenever you add API. It lives in
`tests/plugin/_plugin_api_snapshot.json` and is checked by
`tests/plugin/test_api_compatibility.py`; `tests/plugin/_compat_plugins/` contains a
legacy plugin that must keep loading. The snapshot is append-only:

```bash
pytest tests/plugin/test_api_compatibility.py
python tests/plugin/test_api_compatibility.py --update   # additive only, refuses on breakage
```

`--update` refuses to run when an existing entry disappeared, changed shape or got an
incompatible signature, so a green run after `--update` proves the change was
additive. Never delete or rewrite existing snapshot entries, and never relax a test to
accept a break — fix the code or keep a compatibility shim/alias indefinitely instead.
The same guarantee applies to the JS client tests in `tests/static/js/test-client-base.js`.

## Tests

`pytest` runs `src` **and** `tests` with `--doctest-modules`, so `>>>` examples in
docstrings are executed. Outputs are compared with `octoprint.util.pp`, warnings are
errors (`filterwarnings = error`), and `src/octoprint/vendor` plus `util/comm.py` are
ignored.

- Unit tests: `tests/**/test_*.py`, mirroring the package. Fixtures live in
  `tests/util/_files/`.
- `http_api` tests are skipped by default (`-m "not http_api"`) and need a running
  server, e.g. `pytest -m http_api` against `http://127.0.0.1:5000` (see
  `tests/http_api/conftest.py` and `.github/ci/e2econfig`).
- E2E: Playwright in `tests/playwright` (`NO_SERVER` to reuse a server).
- QUnit: `tests/static/js`, run through `node-qunit-puppeteer`.
- Plugin API compatibility: `tests/plugin/test_api_compatibility.py` checks the frozen
  snapshot in `tests/plugin/_plugin_api_snapshot.json` and loads a legacy plugin from
  `tests/plugin/_compat_plugins/`; `tests/static/js/test-client-base.js` covers the JS
  client plugin helpers. Run it for anything touching `src/octoprint/plugin/`, hooks,
  events, permissions, plugin metadata or the JS client.

## Style and linting

`prek` (pre-commit runner) is the gate. Ruff formats and lints Python with
line length 90, double quotes, LF, `E/W/B/F/I/UP` and `TID251`; `pyupgrade` targets
3.11+; `ty` type-checks. Templates go through `djlint` (Jinja2 profile); JS/JSON/
CSS/LESS/Markdown/YAML through `prettier`; JS through `eslint`; LESS through `lessc`;
workflows through `zizmor`. Do not hand-format generated CSS or vendored code.

Python is supported on 3.11–3.15 (`requires-python = ">=3.11, <3.16"`); CI runs the
full matrix.

## Common changes

| Change | Start at |
| --- | --- |
| New REST endpoint | `server/api/<area>.py`, import it in `server/api/__init__.py`, add a permission |
| New config option | field + docstring in `schema/config/<section>.py`, read with `settings.get` |
| New event | constant in `events.py`, fire with `eventManager().fire`, document in `docs/events/index.rst` |
| Plugin API / mixin / hook | additive only; extend the frozen snapshot and run the compatibility suite — see [Plugin API compatibility](#plugin-api-compatibility) |
| New bundled plugin | `src/octoprint/plugins/<name>/` with `__plugin_*` metadata |
| New CLI command | `src/octoprint/cli/<name>.py`, expose `cli`, register in `cli/__init__.py` |
| UI text | `{{ _("…") }}` / `gettext`, then `task babel-refresh` |
| JS client method | `static/js/app/client/<area>.js`, document in `docs/jsclientlib/` |
| New printer backend | implement `PrinterInterface` in `printer/`; serial comm lives in `plugins/serial_connector/serial_comm.py` |

## Gotchas

- `OctoPrint` is a **JavaScript global** (`window.OctoPrint`, `OctoPrintClient`) used
  throughout `static/js/app`. Renaming it in strings is safe; renaming the identifier
  breaks the UI. The same goes for Python API names such as `OctoPrintPlugin`.
- The UI is Bootstrap **2.3** markup (`span*`, `control-group`, `icon-*`), not Bootstrap
  4/5, and templates are server-rendered Jinja2 with Knockout bindings. Check the
  surrounding template before reaching for modern UI idioms.
- The import package and PyPI distribution are both `octoprint`/`OctoPrint`. Third-party
  plugins pin against that name, so renaming it breaks the plugin ecosystem.
- `tests/plugin/_plugin_api_snapshot.json` is a compatibility baseline, not a
  changelog. Deleting entries or regenerating it from scratch defeats the guarantee;
  `--update` never removes an entry or tightens a signature.
- Translations exist twice: sources in `translations/`, compiled runtime copies in
  `src/octoprint/translations/`. After changing strings run `babel-refresh`,
  `babel-compile` and `babel-bundle`.
- `src/octoprint/_version.py` derives the version from the git branch/tag; only release
  builds carry a generated `_static_version.py`. Branch names (`dev`, `bugfix`, `next`,
  `fix/...`) feed the version scheme — see `docs/development/versioning.rst`.
- Bundled plugins are part of the wheel but external ones (`OctoPrint-FileCheck`,
  `-FirmwareCheck`, `-PiSupport`) are PyPI dependencies in `pyproject.toml`.
- `docs/` is English prose that still points at `octoprint.org`; `README.md` is the
  project landing page and is also used as the package long description.
