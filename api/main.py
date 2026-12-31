from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import ORJSONResponse, FileResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
import psycopg2
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

from api.db.connection import connect_db
from api.db.schema import ensure_app_schema
from api.db.users import get_or_create_user
from api.routes import auth_routes
from api.routes import enrollment
from api.routes import admin_routes
from api.routes import discovery_admin_routes
from api.routes import eligibility_admin_routes
from api.routes import agent_tools
from api.routes import feedback_routes  # <- wherever your route is
from api.routes import fintel_routes
from api.routes import library_catalog
from api.routes import plex_oauth_routes
from api.routes import poster_routes
from api.routes import rag_routes
from api.routes import digest_routes
from api.routes import user_preferences_routes
from api.routes import pipeline_admin_routes, dimension_admin_routes
from api.routes import video_router
from api.routes import mcp_oauth_metadata
from api.routes.recommendation_routes import router as rec_router
from api.routes.public_recommendation_routes import router as public_router
from api.services.plex_service import get_plex_user_info
from api.services.app_settings import get_setting_value
from api.services.digest_scheduler import start_digest_scheduler, stop_digest_scheduler
from api.services.dimension_review_worker import start_dimension_review_worker, stop_dimension_review_worker
from api.services.pipeline_scheduler import start_pipeline_scheduler, stop_pipeline_scheduler
from api.services.mcp_server import MCPPathCompatibilityMiddleware, mcp_mount_app, mcp_runtime
from api.services.recommendation_filter_service import (
    latest_feedback_cte,
    leaf_feedback_join,
    leaf_feedback_visibility_clause,
)
from api.services.recommendation_query_service import (
    TASTE_MATCH_DIMENSION_PREDICATE,
    TITLE_TRAIT_DIMENSION_PREDICATE,
    _positive_label_array_sql,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.getenv("PLEXINTEL_DB_WORKLOAD"):
        raise RuntimeError("Web workers must use the general runtime identity")
    ensure_app_schema()
    print("🚀 Backend started with session middleware active.")
    async with mcp_runtime.lifespan():
        start_digest_scheduler()
        start_pipeline_scheduler()
        start_dimension_review_worker()
        try:
            yield
        finally:
            await stop_dimension_review_worker()
            await stop_pipeline_scheduler()
            await stop_digest_scheduler()


app = FastAPI(lifespan=lifespan)


class SPAStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as ex:
            # Preserve API 404 behavior.
            if ex.status_code == 404 and not path.startswith("api/"):
                response = await super().get_response("index.html", scope)
            else:
                raise
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _has_admin_session(request: Request) -> bool:
    username = request.session.get("username")
    token = request.session.get("plex_token")

    if not username and token:
        plex_user = get_plex_user_info(token)
        if plex_user and plex_user.get("username"):
            username = plex_user["username"]
            user_id, _ = get_or_create_user(
                username=username,
                email=plex_user.get("email"),
                token=token,
            )
            request.session["username"] = username
            request.session["user_id"] = user_id

    if not username:
        return False

    conn = None
    cur = None
    try:
        conn = connect_db()
        cur = conn.cursor()
        cur.execute("SELECT is_admin FROM users WHERE username = %s", (username,))
        row = cur.fetchone()
        return bool(row and row[0])
    except Exception:
        return False
    finally:
        if cur is not None:
            cur.close()
        if conn is not None:
            conn.close()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # or ["https://<your-openwebui-host>"]
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)

session_secret = os.getenv("SESSION_SECRET", "dev-secret-key")
# Snapshot the actual signer configuration; a later dotenv read cannot authorize
# cookies which were verified with the development fallback key.
app.state.agent_session_auth_enabled = len(session_secret) >= 32 and session_secret != "dev-secret-key"
app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    https_only=os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true",
)

app.add_middleware(MCPPathCompatibilityMiddleware)

# 👇 ADD THIS TO WIRE UP THE ROUTES
app.include_router(enrollment.router)
app.include_router(auth_routes.router, prefix="/api/auth", tags=["auth"])
app.include_router(plex_oauth_routes.router, prefix="/api/auth", tags=["auth"])
app.include_router(rec_router, prefix="/api")               # ✅ only once
app.include_router(public_router)                           # ✅ public routes, no prefix
app.include_router(fintel_routes.router)
app.include_router(feedback_routes.router, prefix="/api")
app.include_router(admin_routes.router, prefix="/api")
app.include_router(discovery_admin_routes.router, prefix="/api", tags=["content-discovery"])
app.include_router(eligibility_admin_routes.router, prefix="/api", tags=["global-eligibility"])
app.include_router(rag_routes.router, prefix="/api")
app.include_router(poster_routes.router, prefix="/api")
app.include_router(library_catalog.router, prefix="/api/library", tags=["library"])
app.include_router(digest_routes.router, prefix="/api", tags=["digests"])
app.include_router(user_preferences_routes.router, prefix="/api", tags=["user-preferences"])
app.include_router(pipeline_admin_routes.router, prefix="/api", tags=["pipeline"])
app.include_router(dimension_admin_routes.router, prefix="/api", tags=["dimension-explorer"])
app.include_router(agent_tools.router, prefix="/api/agent", tags=["agent-tools"])
app.include_router(video_router.router, prefix="/api/agent", tags=["sora-video"])
app.include_router(mcp_oauth_metadata.router, tags=["mcp-oauth"])
app.mount("/mcp", mcp_mount_app, name="mcp")


@app.get("/admin", include_in_schema=False)
async def admin_entry(request: Request):
    if not _has_admin_session(request):
        return RedirectResponse(url="/", status_code=307)
    return FileResponse("frontend/dist/index.html")


# ✅ Define route BEFORE mounting static
@app.get("/api/recs")
async def get_recommendations(
    username: str = Query(...),
    min_probability: float | None = Query(None, ge=0.0, le=1.0),
):
    try:
        display_threshold = (
            float(get_setting_value("recommendations.display_threshold", default=0.70))
            if min_probability is None
            else min_probability
        )
        conn = connect_db()
        cur = conn.cursor()

        title_traits_sql = _positive_label_array_sql(TITLE_TRAIT_DIMENSION_PREDICATE)
        taste_match_sql = _positive_label_array_sql(TASTE_MATCH_DIMENSION_PREDICATE)
        query = latest_feedback_cte() + f"""
            SELECT recs.rating_key, recs.username, recs.friendly_name, recs.scored_at, recs.media_type,
                   recs.show_title, recs.title, recs.season_number, recs.episode_number, recs.year,
                   recs.genres, recs.predicted_probability, recs.semantic_themes,
                   {title_traits_sql} AS title_traits,
                   {taste_match_sql} AS taste_match
            FROM expanded_recs_w_label_v recs
        """ + leaf_feedback_join("recs") + """
            WHERE recs.username = %s
              AND recs.predicted_probability >= %s
        """ + leaf_feedback_visibility_clause() + """
            ORDER BY recs.predicted_probability DESC
        """
        cur.execute(query, (username, username, display_threshold))
        rows = cur.fetchall()
        columns = [desc[0] for desc in cur.description]
        results = [dict(zip(columns, row)) for row in rows]
        for result in results:
            for theme_field in ("title_traits", "taste_match"):
                value = result.get(theme_field)
                result[theme_field] = list(value) if isinstance(value, (list, tuple)) else []

        cur.close()
        conn.close()
        return ORJSONResponse(content=results)

    except Exception as e:
        print("❌ ERROR during /api/recs:", e)
        return ORJSONResponse(content={"error": str(e)}, status_code=500)

# ✅ Serve everything in the built frontend directory so favicon and other assets resolve
app.mount(
    "/",
    SPAStaticFiles(directory="frontend/dist", html=True),
    name="frontend",
)
