# Acorn native Python qualification

**23 December 2026 · Passed in isolation · Production remains on the incumbent.**

The candidate is local to Birch and staged on Acorn. Nothing was pushed. No cutover, service restart, scheduled job, production training, acquisition run, catalog refresh, database mutation or model conversion was performed. The native test cluster was stopped.

| Item | Verified state |
|---|---|
| Production | `/opt/plexintel`, main at `fb1e3f0029947f13a1915b80e1507dbff6e2eaff`, tracked tree clean |
| Candidate | MCP `3dc7eb1` followed by Birch qualification `4bce24c0daf0bbbf26ae8088ad21f15210b7f827` |
| Review directory | `/home/jmnovak/plexintel-qualification-4bce24c` on Acorn, mode 0700, outside the live mount |
| Incumbent service | `plexintel-backend.service`, enabled, active, user `jmnovak`, PID 214 since 21 December 23:45:18 UTC, same before and after |
| Launch | Working directory `/opt/plexintel`, `plexenv/bin/uvicorn` with the `plexenv/bin/python` interpreter, `api.main:app` on 8489, environment file `/opt/plexintel/.env` |
| Limits | Unit MemoryMax 3 GiB, no explicit CPU quota, TasksMax 37,664. Container reported 20 allowed CPUs, about 31 GiB RAM and no swap. Native checks ran outside the service cgroup. |
| Schedule | In-app daily 08:20 America/Chicago, labeling enabled. No active or cancellation-pending run at either inspection. Keep Acorn as sole scheduler owner. |
| Data | Production PostgreSQL on Birch, pgvector 0.8.7. Inference on Habanero. Persistent application storage is mounted at `/opt/plexintel`. |

## Candidate and package integrity

The [Birch report](python-dependency-qualification.md) and [inventory](python-dependency-inventory.md) describe the baseline. The Birch commit preserves the three original dependency snapshots. The Acorn review directory contains `source/`, `plexenv/`, `approved.bundle` (two commits, requires the incumbent), the source archive, an offline wheelhouse, pip installation report, freeze and checksums. All 608 selected application, documentation and test files matched both staging and test copies. All 39 served frontend files matched staging. Importing the candidate from its application root succeeded with the production path and network blocked, without entering the ASGI lifespan. The working directory matters for the relative frontend path.

A new environment used the **existing** Debian x86-64 CPython 3.13.5 with glibc 2.41. The full manifest produced 118 pins plus pip 26.3.1. Installed versions matched all 119 expected distributions and `pip check` passed. Of 119 wheels, 34 were x86-64 builds. The portable pip-review wheel was built from its source release. The CPU-specific Torch page supplied `torch-2.16.0+cpu-cp313-cp313-manylinux_2_28_x86_64.whl`. Torch reported no CUDA runtime and a CPU tensor operation passed. XGBoost 3.5.0 selected the Linux x86-64 build and requires NCCL cu13 independently of Torch.

* All 33,818 recorded file hashes checked matched. The 369 shared-object records had no multiple owners.
* No `nvidia-nccl-cu12` distribution was present. Only `nvidia-nccl-cu13==2.32.7` owned `libnccl.so.2`. Its SHA-256 was `bea5508ef8a61ce4df029ec9a8adf9516f79dffc1dbaad13b69a43de8792d679`.
* The incremental bundle SHA-256 was `efaa0cac4dca1634328bbe76a089ad2f6e4f72d1eda8d50ab8ba461ed91d970d`. Its prerequisite was verified against Acorn. The SHA-256 of `source.sha256` was `3892415c3c93e41805c0a7e94b2a6978698df95cd5dc879a1fa8ea3f03596ecc`.
* The private review directory occupies 2.2 GiB. It retains the aggregate results in `qualification.txt` (SHA-256 `cd18a0ba5ee5dd10df68c2e9fe6054301b4b60c0875ef930a6795912c54a664d`). The [runbook](acorn-native-dependency-rollout.md) pins the wheel inventory, freeze, source and frontend checksums.

## Native model and prediction evidence

Production reads used read-only repeatable-read transactions with connection, statement and lock timeouts. The active file, configuration, source fingerprint, evaluation receipt and feature space agreed. Active model prefix `2aef066a103d`, recovery model `4a76d64a82a6`, feature space `d0b43dccb6eb`, predictor source `15a678ccc1f0`. Both loaded with 1,607 ordered features and 100 boosting rounds. The backup model and dump inside `last-good.tar` passed their recorded checksums. A restoration was not performed. Before and after, the same configuration and receipt identified 228,396 recommendations and 18,544 SHAP contexts, with zero context/model mismatches. The pending table had 41 rows at both checks. The checks covered aggregate consistency and model identity. They did not audit every live row.

The independent references were the November fit receipts and saved validation and serving probabilities used on Birch. Birch checked the original hashes, ordered held-out identities and historical identity signature before creating minimized, pseudonymized temporary inputs. Acorn reproduced the feature transformation, folded predictions and frozen serving contexts, including history cutoffs, exclusions and arithmetic vectors. All 9,302 rows of the final training matrix matched the archived file hash. No estimator was refit for these comparisons.

| Comparison | Rows | At or above 0.70 | Mean / p95 / max absolute score change | Ranks moved | Crossings up / down |
|---|---:|---:|---:|---:|---:|
| Historical chronological fold vs saved | 1,861 | 1,774 | 0 / 0 / 0 | 0 | 0 / 0 |
| Historical show fold vs saved | 463 | 444 | 0 / 0 / 0 | 0 | 0 / 0 |
| Historical final model vs saved serving scores | 25,564 | 17,757 | 0 / 0 / 0 | 0 | 0 / 0 |
| Acorn active model, incumbent vs candidate libraries | 1,861 | 1,526 | 0 / 0 / 0 | 0 | 0 / 0 |
| Acorn fallback model, incumbent vs candidate libraries | 1,861 | 1,540 | 0 / 0 / 0 | 0 | 0 / 0 |
| Acorn active model, same four frozen lists under both environments | 25,564 | 15,350 | 0 / 0 / 0 | 0 | 0 / 0 |

Within each comparison the model and inputs were identical. Ranking used descending probability then ascending numeric key per user. Top-20 turnover and 0.50 crossings also stayed at zero. The active display setting was 0.70. The active watched-engagement rule was 0.90. Frozen membership intentionally holds eligibility constant. Different model vintages produce different counts above threshold. The older inputs test runtime compatibility and do not estimate current accuracy or reproduce the entire live catalog.

The paired Acorn processes used the candidate feature code and the real incumbent or candidate interpreter, respectively. The active four-list replay had identical feature bytes. Applying Acorn's per-media-type SHAP targeting and raw policy (minimum 5, maximum 40, cumulative target 0.95) gave identical 2,336 targets, 93,440 retained dimensions, signs, order, top-three log features and margins. Of those values, 47,723 differed numerically. Mean absolute difference was 4.27 × 10⁻⁹ and maximum was 1.79 × 10⁻⁷ in raw-margin units.

On the separate 1,861-row probes both Acorn models produced identical matrices, margins and probabilities. The largest native contribution difference was 1.19 × 10⁻⁷. The fallback model had one order change at positions 19 and 20 when two magnitudes rounded to a tie. The retained set and top three stayed fixed. TreeExplainer 0.54.1 matched native contributions and bias on 128 rows of each of the five models. XGBoost warned when reading older serialized configuration. Keep the original artifact bytes and matching interpreter together. No numerical tolerance was used to declare score equality.

## Embeddings, integration and operations

The decoder streamed only the three embedding tables from a checksummed temporary copy of the **recovery** dump without connecting pg_restore to a database. Its contract matched the current configuration. Both recorded revisit periods were 30 days. The first probe assumed the code defaults of 21 and 14 and was corrected to reconstruct the actual policy. No setting changed.

* All 8,574 media and 10,454 watch vectors passed the native published-reuse path with zero inference. The maximum absolute norm errors were 8.87 × 10⁻⁷ and 7.41 × 10⁻⁷. All 31 user profiles matched their constituent hashes, with maximum recomputed component difference 2.56 × 10⁻⁸.
* Serialization, text normalization, modality and input hashes, provenance, 768-wide pgvector conversion and float32 checksums passed. Invalid size, zero, non-finite, unnormalized, changed text, encoder and checksum probes were rejected. SQL tests exercised pending reuse and recovery.
* Ollama tags and show matched the configured EmbeddingGemma 2 digest prefix `f4981a15b998`. The output dimension is 768. The separate internal width is 512. With no models resident, one short synthetic digest-pinned request used no private text, no truncation and zero keep-alive. It returned HTTP 200, 768 values and norm 1.0000000782. No models remained resident. No catalog row was generated.
* The configured Authentik discovery document matched the issuer exactly. Its verbatim JWKS URI returned 200 and the application's client found one RS256 signing key. The initial diagnostic removed a trailing slash and was corrected. No token was minted or exchanged.
* Both direct and proxied production health and protected-resource metadata paths returned 200. The two MCP paths opened the expected event stream. The initial body reader timed out waiting for an open stream to end. Reading headers and closing promptly succeeded. Stateless discovery negotiated 2025-11-25, listed 14 tools and returned the expected unauthenticated tool-level challenge directly and via the proxy. These routes served the **incumbent**. Candidate behavior was exercised in isolated tests.
* Tautulli server info, Plex identity and Seerr public status returned 200. No acquisition, notification, cloud labeling or paid model call was made. Authenticated client journeys and live routing to the replacement require a later authorized window.

## Tests and resources

The temporary x86-64 PostgreSQL 18.7 and pgvector 0.8.7 binaries were unpacked from repository packages in private scratch space. No system installation, unit or TCP listener was added. Test settings blocked production files and network access, and allowed only four verified private Unix sockets. Production data was not loaded into the cluster. The first pass exposed missing tracked SQL test inputs and three ignored historical Seerr fixtures. Adding the SQL files and minimized copies of those fixtures yielded 80 focused passes and 8 passing subtests. The complete rerun passed **2,158 tests and 134 subtests, zero skips**, with the pre-existing FastAPI ORJSONResponse deprecation warning. The suite took 248.84 seconds. Peak child RSS was 374.6 MiB. Existing synthetic test classifiers were confined to fixture tests.

| Native workload | Incumbent wall | Candidate wall | Incumbent / candidate peak RSS |
|---|---:|---:|---:|
| Active, 1,861 predictions and all contributions | 578 ms | 456 ms | 243.3 / 189.0 MiB |
| Recovery, same probe | 609 ms | 453 ms | 244.0 / 189.2 MiB |
| Active, four lists with feature construction and selected explanations | 19.79 s | 19.48 s | 281.8 / 218.8 MiB |

The smaller probes report medians of five warm repetitions per process, with two native threads, 128-row batches and single-thread BLAS. RSS includes imports and frozen inputs and is cumulative within each process. The four-list comparison was a single run per environment. It used 19.79 and 19.48 CPU seconds respectively. The tests and replay ran at lower priority on different CPU pairs. The recovery vector pass took 11.40 seconds and 155.0 MiB peak process RSS. The live receipt recorded 527.18 predictive seconds for a different workload. No matched end-to-end production run or peak service-cgroup measurement was attempted. These results do not establish whole-pipeline speed or headroom under the service cap.

## Final readiness checks on 23 December 2026

**Deployment target** is `4bce24c0daf0bbbf26ae8088ad21f15210b7f827` from the verified two-commit bundle. The subsequent documentation commit stays on Birch. The application changes since `fb1e3f0` are confined to `api/services/mcp_server.py` and `api/services/digest_service.py`. Neither service below has any tracked change in this range.

### Sibling services

Birch source paths below are relative to `/home/jmnovak/projects/plexintel`. Acorn production paths are relative to `/opt/plexintel`. Each service uses its own directory as the working directory. Both use CPython 3.13.5 with a base interpreter at `/usr/bin/python3.13`. The common interpreter binary provides separate site-packages through each venv.

| Service | Birch interpreter | Acorn running interpreter | Project manifest and installed MCP on both hosts |
|---|---|---|---|
| `immich-mcp.service` | `immich-mcp/.venv/bin/python` | `immich-mcp/.venv/bin/python` | `immich-mcp/pyproject.toml` requires Python ≥3.11 and `mcp>=2.1.1,<3`. Installed 2.1.1. |
| `mealie-mcp.service` | `mealie-mcp/.venv/bin/python` | `mealie-mcp/.venv/bin/python` | `mealie-mcp/pyproject.toml` requires Python ≥3.12 and `mcp>=2.2,<3`. Installed 2.2.0. |

* Both Birch unit definitions are disabled and inactive. Their old paths under `/opt/plexintel` are absent. The development venv Uvicorn scripts use `bin/python` for Immich and `bin/python3` for Mealie. Both aliases resolve to the same base interpreter. Birch's separate development `plexenv/bin/python` uses the `/usr/local` base and MCP 2.4.1.
* Both Acorn units are enabled, active and owned by `jmnovak`. Actual command lines and Uvicorn shebangs select each service's own `.venv/bin/python` and `.venv/bin/uvicorn` with `app.main:create_app`. The project manifests matched Birch byte for byte. All 52 pins in `.migration/immich-mcp-install.txt` and 56 pins in `.migration/mealie-mcp-install.txt` matched the installed distributions. Both retained venv requirement snapshots agree on the SDK versions.
* Neither production venv has a symlink into `plexenv`. Neither process had a path override or mapped library pointing there. All three units lacked restart propagation or binding relationships with one another. The production PlexIntel process uses `/opt/plexintel/plexenv/bin/python` with MCP 1.29.0. Only this environment will change. Keep the shared checkout in place and leave both sibling directories, configurations, environments and units alone.

### Operator and persistent storage

The operator confirmed that the authenticated command listing `sudo -l /usr/bin/systemctl restart plexintel-backend.service` permitted the exact operation on Acorn. The account belongs to the sudo group. Six prior entries in the sudo journal showed the same command as root on 18–20 December. The noninteractive SSH session lacked a valid sudo timestamp and required a password. Refresh and validate credentials in the same interactive terminal as the guard. No live restart or guard execution was used to test permission.

The rehearsal ran under a new private directory in `/opt/plexintel/.migration` on the persistent ZFS mount. Device identity matched the incumbent. A populated disposable venv represented the old directory. A second venv was built offline at a fixed physical path with all 119 qualified distributions. Both the physical and promoted paths passed `pip check` and matched the freeze. The native NCCL owner, digest and CPU Torch checks passed again.

1. The initial preflight stopped before exchange because bootstrap pip used `bin/python3.13`. The repeat verified the alias and its parent directory. The qualified pip and Uvicorn scripts both required the exact physical `runtime/bin/python` shebang.
2. The same `mv --exchange --no-copy -T` operation as the runbook swapped an absolute symlink and the populated directory across different parent directories. The stable `plexenv/bin/python` invocation retained its logical path and resolved to the qualified prefix, MCP 2.4.1 and Uvicorn 0.58.0. Version-only Uvicorn and pip invocations worked before, during and after the exchange. No listener was started.
3. The parked interpreter imported its own packages directly. The reverse exchange restored the original directory and symlink device/inode pairs, shebangs, imports and bootstrap pip 25.1.1. Both disposable directories were removed. The incumbent environment remained in place throughout.

### Preserved production behavior

Before and after snapshots matched for all three service definitions and drop-ins, launch settings, environment files, venv and entry-point identities, repository state and operational log paths. PIDs remained 200 (Immich), 201 (Mealie) and 214 (PlexIntel). All 39 frontend SHA-256 checks passed. The pipeline log and all 152 retained worker log files inspected were owner-only (0600). The active process used the expected `logs/pipeline.log` and `logs/daily-pipeline.lock` paths. The journal configuration and 3 GiB service cap remain in force.

The read-only runbook receipt matched under the incumbent and staged interpreters, including the active model, feature space, recommendation and explanation counts above, daily schedule and labeling setting. Both interpreters imported the existing restart guard. The unchanged backend lifespan owns the scheduler and the pipeline launcher still prefers the canonical `plexenv/bin/python`. Birch remains inactive.

No outstanding technical blocker was identified. Follow the [guarded deployment and rollback procedure](acorn-native-dependency-rollout.md) only after explicit authorization. Recheck current privileges, release identity, recovery evidence and the idle window at deployment. Authenticated client journeys and the next normal scheduled run remain post-switch verification.
