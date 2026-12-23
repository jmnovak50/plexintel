# Python dependency qualification on Birch

23 December 2026 · Linux ARM64 · CPython 3.13.5 · MCP source at `3dc7eb1`

**Birch qualification passed.** The reconciled full package set passed all 2,158 tests with PostgreSQL enabled. All 25,564 frozen recommendations matched the independent reference exactly. SHAP values had small numerical differences with unchanged selection. Use a clean target environment because the installed Birch NCCL packages overlap. Native x86-64 execution and operational review remain open.

The evidence below covers the retained Birch artifacts and synthetic local tests. Acorn and its active model pointer, proxy, credentials, scheduler and service limits were outside this run. No publication, catalog inference, production fit, application deployment or Git publication took place.

## What changed

The [package inventory](python-dependency-inventory.md) uses normalized distribution names. Blank cells mean absent from that snapshot or no direct pin in that manifest. The baseline has 116 packages. Of those, 89 changed versions, 27 stayed fixed and none disappeared. Three packages were added (kernels, nvidia-nccl-cu13 and tomlkit). All 119 updated versions match installed distribution metadata. The only additional installed distribution was pip 26.3.1. `pip check` passed.

| Capability | Principal changes | Evidence and limits |
|---|---|---|
| Prediction and explanation | XGBoost 3.3.0 → 3.5.0, scikit-learn 1.9.0 → 1.10.0, joblib 1.5.3 → 1.6.0, SHAP 0.52.0 → 0.54.1 | Serialized state, feature order, probabilities, margins, contribution precision and ranking checked below. |
| Numeric processing and reports | NumPy 2.4.6 → 2.5.5, SciPy 1.18.0 → 1.18.1, pandas 3.0.5 → 3.1.2, Numba 0.66.0 → 0.68.1 | Matrix reconstruction, vector round trips, TreeExplainer, reporting and label governance exercised. |
| Database | psycopg2-binary 2.9.12 → 2.9.13, pgvector 0.5.0 → 0.5.1, SQLAlchemy 2.0.51 → 2.1.10 | Real PostgreSQL fixtures and driver adaptation. NumPy is now an explicit API requirement. |
| Web and agent tools | FastAPI 0.141.1 → 0.168.4, Starlette 1.3.1 → 1.11.2, Pydantic 2.13.4 → 2.14.4, HTTPX 0.28.1 → 0.29.0, MCP 1.29.0 → 2.4.1 | ASGI routing, serialization, OAuth discovery, JWT and tool contracts. MCP migration retained. Real clients and proxy remain separate checks. |
| External integrations | OpenAI 2.52.0 → 3.76.1, Pillow 12.3.0 → 13.0.0, cryptography 50.0.0 → 51.0.1 | Mocked requests, posters and token checks. Verified the installed chat and video SDK methods exist. No external calls or paid requests. |
| Optional local RAG | CPU Torch 2.12.0 → 2.16.0, Transformers 5.14.1 → 5.27.1, Sentence Transformers 5.6.1 → 6.3.0 | CPU tensor operation and offline imports passed. No model downloads or RAG encoding. The predictive text path uses Ollama. |
| Operations | python-dateutil 2.9.0.post0 → 4.0.0, tzdata 2026.3 → 2026.6, Uvicorn 0.52.1 → 0.58.0, pytest 9.1.1 → 9.2.0 | Scheduling, date boundaries, recovery, status and log tests. No live jobs. |

## Frozen predictions and trained artifacts

All inputs stayed local. The independent reference was the November `realfit-2244fbd` acceptance set. Its preparation record identifies the pre-upgrade numerical and database packages. Checked files against the retained analysis manifest (SHA-256 prefix `da016a3b97e5`) and model bytes against the corresponding fit receipts before deserialization. No fitting or rewriting was used to obtain matching predictions.

For chronological validation, split the retained ordered observations with `chronological_split` and attach the corresponding rows of the frozen 1,536-column matrix. For show validation, use its own held-out matrix and observations. Check the complete non-vector records and ordered identity fingerprints against both validation receipts. Reconstruct each saved vocabulary and compare its names, order and width with the bundle and the booster. The all-data transform exactly matched the stored 9,302-row training feature matrix.

| Independent saved reference | Model SHA-256 prefix | Features | Rows | At or above 0.70 | Mean / p95 / max absolute probability difference | Moved ranks | Up / down at 0.70 |
|---|---|---:|---:|---:|---|---:|---|
| Chronological fold | `6bf6c80c5a29` | 1,602 | 1,861 | 1,774 | 0 / 0 / 0 | 0 | 0 / 0 |
| Show fold | `1fd304a39805` | 1,602 | 463 | 444 | 0 / 0 / 0 | 0 | 0 / 0 |
| Four saved recommendation lists | `074153fd78c3` | 1,605 | 25,564 | 17,757 | 0 / 0 / 0 | 0 | 0 / 0 |

The third comparison fixes the archived identity index, verifies its signature and uses exactly the saved keys, metadata, event history, cutoff and arithmetic vectors. It rebuilds per-user contexts and feature rows in batches of 128. Compare by user and item, ordering within each user by descending probability then ascending numeric key. Top-20 membership changes, maximum rank displacement and crossings in either direction at 0.50 were also zero. Fold ordering is diagnostic. Only the last row represents saved serving lists. The display default is 0.70 in application settings. Neither this default nor 0.50 is an acceptance tolerance. Exact equality also precludes a crossing at any other fixed threshold on these rows.

### Same-code comparison

For the paired runs, separate processes used the same Birch interpreter, application source and owner-written artifacts. A temporary import path supplied the six pre-upgrade numerical wheels (NumPy, SciPy, scikit-learn, XGBoost, joblib and threadpoolctl 3.6.0). The upgraded process used the installed stack including threadpoolctl 3.8.0. This is a controlled numerical comparison, with the saved scores above providing independent historical evidence.

The December recovery archive supplied a checksummed model, configuration and database dump. The application loader accepted the archived configuration and model `495848d452d7`. For `6df233f0e05b`, verified the file hash, source and feature-space IDs against the retained December evaluation receipt. Its recorded source differs from today's source. This second check does not verify an active database pointer. Both models have 1,607 named features. All five predictor models have 100 boosting rounds.

On the same 1,861 chronological observations used as compatibility inputs for each December model, both stacks produced identical feature matrices, probabilities and margins. No per-user rank, top-20 or threshold changes occurred. These older observations do not measure December generalization. The rollback-only `xgb_model.pkl` matched the retained cutover copy (`d812b3660aec`). Its 128-row smoke test used frozen embedding halves with zero auxiliary columns and verified the 1,605-column layout, inference and contributions. That probe provides no historical serving claim.

XGBoost warned on deserializing older configuration state. Keep the original files and their matching environment available. Compatibility was observed for these bytes and library versions only.

### SHAP

The production path returns raw-margin contributions including a bias column. On 128 rows per predictor, the upgraded SHAP TreeExplainer values and base value agreed exactly with the native XGBoost contributions and bias. The largest absolute sum-to-margin residual was 2.39 × 10⁻⁶. In the larger paired December runs, the maximum absolute contribution differences were 1.1921 × 10⁻⁷ and 8.9407 × 10⁻⁸ respectively. The maximum upgraded sum-to-margin residual was below 2.6 × 10⁻⁶. Contribution signs, top-three feature ordering and the ordered retained dimensions under the default raw selection policy were unchanged on those inputs. Individual SHAP floats do differ. These are observed values, with no tolerance applied.

## EmbeddingGemma 2

Verified the recovery dump checksum and streamed only its three embedding tables through offline COPY decoding. No restore into a live database was needed. The contract identified `embeddinggemma-2:latest`, digest prefix `f4981a15b998`, 768 dimensions, unit normalization for encoder outputs, and media then user ordering for the 1,536-dimensional fused vector. The current specification and contract fingerprints agreed with the archive.

| Archived population | Rows | Recheck |
|---|---:|---|
| Media | 8,539 | All reused from published vectors. Maximum absolute unit norm error 8.87 × 10⁻⁷. |
| Watch | 10,244 | All reused from published vectors. Maximum absolute unit norm error 7.41 × 10⁻⁷. |
| User | 31 | Profile keys and constituent hashes matched. Maximum component difference from the recomputed mean 2.42 × 10⁻⁸. User means need not have unit length. |

Reconstructed the versioned media and watch text from retained sources. Checked input and modality hashes, encoder digest, feature space, status, little-endian float32 checksums, pgvector round trips and complete reconstructed provenance. Passed individual published rows through `refresh_vector` without an encoder or pending fallback. All 18,783 eligible rows reused with zero inference. Rejection probes covered changed inputs, digest, modality, checksum, wrong width, zero, non-finite and unnormalized vectors. Tested NFC and whitespace normalization, list ordering and removal of viewer identifiers from watch text. Mocked tags, show and embed calls checked digest pinning, text input, 768 dimensions and disabled truncation using an archived response vector. PostgreSQL tests exercise pending persistence, invalidation and recovery. Live Ollama availability and output remain unverified.

## Scoring, performance and operations

Rebuilding candidate eligibility from current code changes the historical identity index. Relative to the saved November keys, **five drop out and eight enter on both numerical stacks**. All 25,559 common rows matched their saved scores exactly. The historical reconstruction above freezes membership to avoid conflating selection changes with dependency effects.

Running today's `score` generator twice with the same archived inputs, November final model and current default policy produced 25,567 candidates per run. Both stacks returned exactly the same keys, probabilities, cosine values and ranks, including 17,758 at or above 0.70. Mean, p95 and maximum absolute probability differences, top-20 turnover and crossings at 0.50 and 0.70 were all zero. The generator emitted four ordered progress updates, four each of scoring start, scored and completion events, and 2,336 ranked explanations. Both runs selected the same targets and 46,720 retained dimensions in identical order. Of those contributions, 23,050 differed numerically, with mean absolute difference across all values 6.97 × 10⁻⁹ and maximum 1.49 × 10⁻⁷.

### Paired measurements

Single-host measurements used the saved two-thread models, batches of 128 and one OpenBLAS and OpenMP environment thread. Each December model probe transformed the same 1,861 observations, called `predict_proba`, built DMatrix batches and computed native contributions and margins on **every** row. Each table entry is the median of three process-level results per stack, interleaved old/new, new/old, old/new. Each process warmed up once per model and timed five repetitions, checking identical outputs within a stack. Wall columns use the per-process median. CPU uses average process time per repetition. Peak RSS is the cumulative process high-water mark, including imports and retained inputs. Both December models ran in sequence in each process.

| Model / stack | Transform ms | Probability ms | DMatrix, contributions and margins ms | Total ms | CPU ms | Peak MiB |
|---|---:|---:|---:|---:|---:|---:|
| Recovery, baseline | 43.6 | 29.2 | 904.9 | 990.2 | 1,005.9 | 323.5 |
| Recovery, upgraded | 38.9 | 20.9 | 710.6 | 767.6 | 780.3 | 238.3 |
| December evaluation, baseline | 42.3 | 28.0 | 897.5 | 964.6 | 992.4 | 323.5 |
| December evaluation, upgraded | 39.0 | 20.6 | 716.2 | 777.3 | 792.8 | 239.3 |

The two median wall times fell about 22% and 19%. Much of the difference was in native contribution computation. The full four-user default-policy replay took 91.75 → 74.75 seconds wall and 79.38 → 73.53 seconds CPU, with process peak RSS 355.0 → 276.7 MiB. A separate single run limited to 20 global targets per user took 66.87 → 68.33 seconds wall. Birch was shared with other test activity, so that isolated increase is inconclusive. These figures describe specific offline workloads and do not predict Acorn capacity.

The December evaluation receipt records 1,386.67 seconds, 9,770 observations, 226,940 recommendations, 18,536 contexts and 741,440 contributions. That job included other phases and a different population. No equivalent upgraded end-to-end job ran. Historical peak worker memory, external latency, live progress delivery, journald retention and scheduler behavior remain unpaired. The application reports SHAP within scoring, so do not add a second SHAP duration to the reported stage total. Local monitoring tests cover progress and recovery, item formatting, stage durations, counters and log access.

### Historical log replay

Matched the retained December stdout receipt to the evaluation by model hash, verified status and counts. A direct line scan found 604 stage events and 27,278 item events. Under the reconciled package set, the existing bounded `EventReader` returned all 604 stage events exactly in order, leaving the shared file offset unchanged. `event_details` recovered the following historical values. These are baseline timings from the log.

| Historical stage | Seconds | Recovered details |
|---|---:|---|
| Source sync | 103.84 | Success |
| Media text | 36.24 | 8,535 reused and 10 inferred and persisted |
| Watch | 19.38 | 10,237 reused and 23 inferred and persisted |
| Users | 5.40 | 31 profiles |
| Training data | 275.49 | 9,770 of 9,770 complete |
| Train | 257.54 | Success |
| Score | 524.20 | 31 users and 226,940 predictions |
| SHAP | Within scoring | 18,536 contexts and 741,440 contributions |
| Publication | 136.24 | Success |
| Verification | 19.31 | Success |
| Semantic labels | 0.47 | Skipped |

## Regression coverage on disposable PostgreSQL

Birch PostgreSQL 18.7 with pgvector extension 0.8.7 used a private UTF-8 cluster with TCP disabled. Dedicated Unix socket paths and a port check constrained database connections. Synthetic settings, a temporary home, a disabled production dotenv source and blocked external connections kept the tests separate from live services. Existing SQL tests that fit classifiers use synthetic examples only.

The first opt-in run executed every original test and returned 2,139 passes and 17 failures. Thirteen depended on missing fixture schema. For the temporary publication and Explorer databases the setup needed pgvector, `create.sql`, uniqueness on `users.user_id` for the app foreign key, and `ensure_app_schema`. The publication fixture also needed the existing optional `simple_predictor/001_public_provenance.sql` for columns such as `sample_weight`. No production migration or new schema file is proposed.

The four other failures reproduced with baseline application wheels, including the older FastAPI, pandas, pgvector and psycopg2 packages. Legacy labels without matching provenance were correctly hidden. The four tests now exercise a matched synthetic model, label and scoring context. A separate negative test verifies that the legacy records remain hidden. The Explorer subset passed 15/15 with each stack. The three targeted publication, adoption and recovery checks passed after fixture initialization.

| Original opt-in group | Originally skipped |
|---|---:|
| Metadata ingestion, deferral, refresh and viewing connections | 180 |
| Seerr and discovery | 176 |
| Embedding generation, materialization, visibility and recovery | 57 |
| Semantic labeling and policy | 44 |
| Pending inference, predictive publication and quality warnings | 44 |
| Pipeline and manual labeling ledgers | 17 |
| Watch history and playback | 16 |
| Global eligibility | 15 |
| Dimension Explorer and media-only labeling | 14 |
| Library statistics | 6 |
| Engagement settings | 3 |
| **Total** | **572** |

| Run of the project `tests/` suite | Passed | Skipped | Passing subtests |
|---|---:|---:|---:|
| Existing environment, original offline | 1,584 | 572 | 130 |
| Existing environment, PostgreSQL with additional legacy check | 2,157 | 0 | 134 |
| Existing environment, final offline including digest check | 1,585 | 573 | 130 |
| Reconciled full package set, final PostgreSQL | **2,158** | **0** | **134** |

The final PostgreSQL run took 464.85 seconds. Matching JUnit class and test names confirmed every original skip and every final offline case passed, with no unmatched tests. The existing FastAPI `ORJSONResponse` deprecation warning in the recommendation route remains. The disposable cluster was stopped after verification.

## Dependency manifests and runtime defects

| Environment | Packages | What was tested |
|---|---:|---|
| Existing Birch `plexenv` | 119 snapshot packages + pip | Actual installed distribution metadata, offline and database suites, saved models and paired probes |
| [Full Linux manifest](../requirements.txt), Python 3.13 | 118 direct pins + pip | Resolver reports for ARM64 and x86-64, separate ARM64 package verification below |
| [API runtime](../requirements.runtime.txt), Python 3.11 | 15 direct pins, 46 resolved | Resolver reports on both architectures and fresh ARM64 Python 3.11.2 package staging |
| API runtime, Python 3.13 | 15 direct pins, 46 resolved | Both architecture resolutions matched all corresponding Birch versions |

The full manifest retains the predictive, reporting, test and environment tooling in the updated snapshot. It specifies `torch==2.16.0+cpu` and the PyTorch CPU wheel page via `--find-links`. Both architecture resolutions selected CPU-tagged CPython 3.13 manylinux 2.28 wheels. XGBoost's Linux distribution independently requires NCCL. The full manifest keeps `nvidia-nccl-cu13==2.32.7`. The CPU Torch pin does not remove that XGBoost requirement.

**Use a clean environment.** The upgraded Birch installation also retains cu12 from XGBoost 3.3.0. The cu12 and cu13 distributions both claim `nvidia/nccl/lib/libnccl.so.2`. The installed file matches only the cu12 RECORD. A successful `pip check` misses this collision. Do not install both or uninstall one in place over the other. The existing environment was preserved. For the reconciled ARM64 package set, used a disposable interpreter with a separate import path, linked the existing matching packages and extracted only the cu13 wheel verified against the resolver SHA-256. Distribution names and versions matched the 119 resolved entries including pip, 33,983 recorded file hashes matched and `pip check` passed. This tested the package set without a full fresh install of every wheel.

The isolated package set repeated both held-out folds, the 25,564 frozen recommendations, the December matrix, margin and SHAP comparisons, and the 25,567 current-code candidates. The score, rank, explanation-selection and vector-reuse results matched the findings above. One additional default-policy replay under that package set measured 71.35 seconds wall, 71.08 seconds CPU and 299.75 MiB peak process RSS. This single check is separate from the repeated benchmark in the existing environment.

The API manifest retains the smaller web and discovery scope. It excludes the training stack and optional local RAG model. A clean Python 3.11 import initially failed because pgvector 0.5.1 no longer supplies NumPy by default and the pipeline status service imports predictive features. NumPy 2.5.5 requires Python 3.12 or later. Python 3.11 therefore uses 2.4.6, also the version selected transitively by the prior runtime. Python 3.12 and later use the Birch pin. The next import exposed a pre-existing nested digest f-string invalid under Python 3.11. Separating the escaped subtitle expression preserves the HTML and optional empty state.

With site-packages disabled, Python 3.11.2 saw exactly the resolved 46 distributions. All shipped API and discovery Python sources compiled, the app and discovery CLI imported, and 116 MCP, digest and Sora tests passed. The host installer reported unrelated system-package conflicts during `--target` staging. Those system distributions were excluded from the tested process and all resolved dependency edges were independently checked. No container image was built. The existing database bootstrap dependency on a unique user key also means that a blank-database deployment needs separate schema qualification.

For resolution, pip 26.3.1 ignored installed packages. The full dry runs used a temporary universal wheel built from the `pip-review==1.3.0` source distribution. Allow that build or prepare its wheel when constructing an offline wheelhouse. Cross-platform checks used Linux x86-64 wheel tags and re-evaluated package markers and version constraints against each target, including extras. These reports demonstrate resolution on this date. They cannot establish x86-64 binary execution or future transitive versions. The runtime file intentionally pins direct dependencies only.

## Acorn review, deployment and rollback

1. Keep Acorn unchanged until review and explicit authorization. Before a rollout, confirm its actual Python, glibc, service interpreter paths, CPU limits and deployment receipt. Preserve the prior source and environment together. Capture the active configuration, matching checksummed model, evaluation receipt, publication counts, known-good backup and scheduler state. Keep the former Birch application inactive.
2. Stage a clean x86-64 CPython 3.13 environment alongside the existing one. Use the full manifest for the application and predictor host. Retain the resolved wheel set and hashes, including CPU Torch, and verify that only the cu13 distribution owns the shared NCCL file. Check native imports, CPU execution, package consistency, current model/config verification, the same frozen replay and isolated PostgreSQL tests. Check the API image separately if used.
3. Before switching, verify the configured Ollama digest, capability, dimension, normalization and contract with an authorized bounded probe. Confirm secrets, real OAuth discovery, proxy request limits, representative MCP clients and the relevant external SDK paths. Avoid catalog refresh, model replacement and new scheduler activation. Review any discrepancies against the incumbent and measured variability.
4. During an approved idle window in `/opt/plexintel`, use the [guarded backend procedure](pipeline-log-recovery.md) including `scripts/restart_backend_safely.py --check-only` and the guarded `--restart`. Honor a busy lock. Keep the existing service paths and schedule. Verify the deployed source receipt, health, API, authentication, model and recommendation reads, explanation availability, logs and progress. Observe the next authorized normal run for stage time, peak memory, reuse, candidate counts, publication integrity and log retention. Do not launch an extra production run to qualify the change.
5. On a failed verification, incompatible load, unexplained prediction drift or operational failure, halt the rollout. Preserve diagnostics and revert the application **and** interpreter to the recorded pair through the same guarded procedure. Recheck the active model and publication, service health and schedule. A dependency rollback alone requires no database, catalog or model rewrite. If a new publication already occurred, assess its matching artifact and database state together. Any data restore requires a separate recovery decision and authorization.
