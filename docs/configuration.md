# Configuration reference

## Defaults and profiles

Run `jobsfr setup` to create your default configuration, or run
`jobsfr setup --profile PATH` to create a named profile. Pass the same
`--profile PATH` to subsequent commands. To edit a YAML file by hand, copy the
example or print it with `jobsfr setup --example`. [YAML example](config.local.example.yaml) · [Bundled defaults](../src/jobsfr/config/config.yaml)

Run `jobsfr status --profile PATH` to validate a profile offline. Add `--json`
to see effective settings, their origins, and file paths. Keep credentials in
`.env`. [Environment file example](../.env.example)

## Search terms and geography

Set `queries` to the terms you send to job boards and `locations` to one or
more French municipalities. For a single search, pass `--query` or `--location`
once per value to override the corresponding list.

Use `filters` to decide which listings to keep. Each populated `include` list
requires a match, and any `exclude` match rejects the listing. Use `include` and
`exclude` under `title`, `description`, and `contract`, and `include` and
`exclude.names` under `company`. Plain strings match whole words or phrases.
Python patterns such as `{regex: '\bporte a porte\b'}` run on lowercase,
unaccented text with punctuation replaced by spaces. The built-in contract
policy already excludes internships and apprenticeships.

| Optional filter | Effect |
| --- | --- |
| `remote` | Set to `true` for remote listings or `false` for on-site listings. |
| `salary.min_annual_eur` and `salary.max_annual_eur` | Set either limit for the corresponding annual EUR salary bound. |
| `posted_after` and `posted_before` | Set inclusive dates in `YYYY-MM-DD` format. |
| `by_source` | Add filters for individual source keys. |

Listings with unknown remote status, salary, or posting date pass the
corresponding filter. Set a source to `false` under `enabled_sources` to skip
it on future searches. Its saved listings remain eligible for export. [Source keys](../README.md#job-sources)

The location filter uses `distance_km` unless you set
`location_scope.radius_km`. Use `location_scope.city_aliases` for verified
alternate names. The tracker uses official municipality names when it can
resolve them and keeps ambiguous or unrecognized labels by default. Include
`À vérifier` to flag them, or set `location_scope.include_unrecognized: false`
to exclude them. The filter excludes blank, region-only, and explicitly foreign
locations and towns outside the radius. Offline export and replay reuse cached geography.

Run `jobsfr export` to apply updated filters to saved offers without scraping.

## Keep reposts in the tracker

The tracker gives reposts their own row and application status by default.
Set `export.keep_reposts` to `false` to show one row per vacancy. With reposts
enabled, the tracker includes `Statut` and `Lien` in custom layouts.

## Excluding employer types

List types under `filters.company.exclude.types`. Use `filters.company.exclude.names`
to exclude individual employers by name or regex.

| Type | Covers |
| --- | --- |
| `esn` | IT services firms, including systems integrators and outsourcing providers |
| `sirene_it_services` | Additional IT services firms identified by registered activity |
| `consulting_advisory` | Strategy, management, audit, and advisory firms |
| `recruitment_agency` | Recruiters and executive search firms |
| `temporary_staffing` | Temp agencies (intérim) |
| `private_school` | Private post-secondary schools and training providers |

With type filters enabled, live searches check for catalog updates daily.
Offline exports use the cached catalog or bundled snapshot. Set
`company_catalog_path` to pin a UTF-8 CSV with `company`, `type`, and `sources`
columns. A pinned CSV also accepts an `aliases` column with names separated by
`|`. [Community employer catalog](../datasets/employers/v1/company_types.csv)

The catalog includes data from INSEE’s Sirene register, published under the Open
Licence 2.0, and the Syntec Conseil member directory. [Sirene dataset](https://www.data.gouv.fr/datasets/base-sirene-des-entreprises-et-de-leurs-etablissements-siren-siret) · [Syntec Conseil directory](https://syntec-conseil.fr/nos-membres/)

## Aggregator overrides

To change a built-in provider in your YAML, use its source name as a key under
`aggregators.direct_specs` or `aggregators.site_search_sources`. Keep the
existing `query_template` to reuse the search history in DuckDB.
See the [built-in provider specs](../src/jobsfr/config/aggregator_specs.py).

## Database, export, and log paths

Installed builds, including Homebrew, export to the `jobsfr` folder in your
system Documents folder.

| Platform | Configuration file | DuckDB and its caches | Run logs |
| --- | --- | --- | --- |
| macOS | `~/.config/jobsfr/config.yaml` | `~/Library/Application Support/jobsfr` | `~/Library/Logs/jobsfr` |
| Linux | `~/.config/jobsfr/config.yaml` | `~/.local/share/jobsfr` | `~/.local/state/jobsfr` |
| Windows | `%APPDATA%\jobsfr\config.yaml` | `%LOCALAPPDATA%\jobsfr` | `%LOCALAPPDATA%\jobsfr\Logs` |

Linux honors absolute `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and `XDG_STATE_HOME`.
Installed builds look for `.env` in the configuration folder, then in the
working directory.

Checkouts and Docker use `src/jobsfr/config/config.local.yaml` and default to
`data/` and `exports/`. Relative YAML paths resolve from the checkout root or,
for installed builds, the working directory. Each `--profile` gets separate
output paths. Override them with `paths.database_path`, `paths.export_dir`, or
`paths.log_file`. [Docker setup](../deploy/README.md#docker-cli)

Set `JOBSFR_USE_WORKING_DIRECTORY=1` in the process environment to use local
paths in an installed build. Set `JOBSFR_DISABLE_LOCAL_CONFIG=1` to skip the
default YAML and continue loading any explicit `--profile`.
