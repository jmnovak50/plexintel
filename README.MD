📺 PlexIntel Recommendation System

Contributor and agent working conventions are documented in [AGENTS.md](AGENTS.md).

PlexIntel is a personalized media recommendation system built for Plex users. It uses watch history, content metadata, and vector embeddings to generate personalized recommendations powered by machine learning.

🔧 Tech Stack

Frontend: React + Tailwind CSS (Vite)

Backend API: FastAPI (Python)

Database: PostgreSQL with pgvector extension

Embeddings: SentenceTransformers (768-dim vectors)

Modeling: XGBoost with SHAP explainability

Production training excludes direct `actor_*` binary model features by default because actor rows can behave like TV/show proxy signals. Actor metadata is still retained for UI, labels, prompts, and analytics. Use `python train_model.py --include-actors` only for actor-feature experiments.

Auth: Plex OAuth PIN-based login

Production runs on Acorn. See [Production in AGENTS.md](AGENTS.md#production) for the deployment target, storage, database, and inference host.

🚀 Features

🎯 Personalized recommendations using user/media embeddings

📊 Machine learning scoring with XGBoost

📈 Explainability via SHAP

📺 Filter by media type, score, themes, and more

🔄 Nightly update pipeline (media sync, embeddings, scoring)

🧠 Embedding dimension explorer

🔐 Plex login support

🛠️ Development setup

1. Clone the repo

git clone https://github.com/jmnovak50/plexintel.git
cd plexintel

2. Install frontend dependencies

cd frontend
npm install

3. Build frontend

npm run build

4. Set up environment variables

Create a bootstrap-only `.env` file in the project root:

```
DATABASE_URL=postgresql://username:password@localhost:5432/plexintel
SESSION_SECRET=replace-me
```

Optional: if you are migrating from an older `.env`-driven install, you can temporarily keep legacy config vars in `.env`. PlexIntel now auto-imports missing settings into the database on startup, and after that you should manage them from the admin settings workspace at `/admin/settings`.

An example bootstrap file is included at `.env.bootstrap.example`.

5. Start the backend

uvicorn api.main:app --host 0.0.0.0 --port 8489

6. Configure integrations in admin

Start the app, sign in as an admin user, then open `/admin/settings` to configure:

- Tautulli connectivity
- Plex client metadata
- Public API access
- Ollama / OpenAI / labeling defaults
- Training and scoring thresholds

⚙️ Nightly Pipeline

Acorn's in-app scheduler owns the production schedule. Preserve its configured frequency, run time, and time zone during deployment. Use **Admin → Pipeline runs** (`/admin/pipeline`) to inspect retained production runs.

The in-app scheduler and the manual `run_daily_pipeline.sh` launcher use the same predictive worker. Production entry points share the file lock at `logs/daily-pipeline.lock` by default, and the worker also takes a database advisory lock. Semantic dimension labeling is an optional media-only stage after verified publication. It uses its own cloud authorization and spending limits.

Worker stdout and stderr are retained in per-run files. The combined log and the guarded restart procedure are documented in [Pipeline log recovery](docs/pipeline-log-recovery.md).

Admins can cancel an active in-app run from **Admin → Pipeline runs**. Cancellation is cooperative: the API marks the run for cancellation, the active stage receives `SIGTERM`, and it is force-killed if it does not exit within the grace period. Cancelled scheduled runs count as terminal for that schedule slot, so the scheduler will not immediately retry the same nightly run. This control does not apply to host cron jobs that launch `run_daily_pipeline.sh` outside the API process.

For independent installations, use one scheduler owner if you choose to schedule `run_daily_pipeline.sh` externally.

📦 Prerequisites

Python 3.11+

PostgreSQL 15+ with vector chord

Node.js 18+

Plex Media Server

Tautulli installed anf API access

📂 Project Structure

plexintel/
├── api/                  # FastAPI routes
├── frontend/             # React + Tailwind app
├── fetch_tautulli_data.py
├── build_user_embeddings.py
├── build_training_data.py
├── train_model.py
├── score_model.py
├── explore_embedding_dimension.py
├── .env.bootstrap.example
└── run_daily_pipeline.sh

🧪 Testing

Use Vite dev server during development:

cd frontend
npm run dev

🧠 Credits

Built by Jason Novak to bring smarter discovery to Plex libraries. 🧩

Administrative dimension oversight is available at `/admin/dimensions`. See [Dimension Explorer setup, data limits, and walkthrough](docs/dimension-explorer.md) for the additive migration and model-metadata registration commands.

## Library statistics

Use authenticated `GET /api/agent/library/stats` or MCP `get_library_stats` for exact
SQL counts without search limits. See [contract, limitations, tests, and deployment](docs/library-statistics.md).

Aster is the primary development host. See [development commands and fixture safeguards](docs/aster-development.md) and the [accepted application qualification](docs/aster-application-qualification.md).
