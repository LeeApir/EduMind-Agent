"""Start the loopback Phase 2 API on port 8197 for the Web workspace on 5217."""

import os
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def api_environment() -> dict[str, str]:
    from scripts.local_om_workspace import local_workspace_database_url

    settings = dotenv_values(ROOT / ".env", interpolate=False)
    provider_keys = (
        "EDUMIND_PROVIDER_BASE_URL", "EDUMIND_PROVIDER_API_KEY", "EDUMIND_PROVIDER_MODEL",
    )
    provider = {key: settings.get(key) or "" for key in provider_keys}
    if not all(provider.values()):
        raise RuntimeError("The server Provider settings are incomplete.")
    if (
        provider["EDUMIND_PROVIDER_BASE_URL"] != "https://api.deepseek.com"
        or provider["EDUMIND_PROVIDER_MODEL"] != "deepseek-flash"
    ):
        raise RuntimeError("Configured Provider differs from the verified local profile.")
    return {
        **{key: os.environ[key] for key in ("PATH", "HOME", "USER", "LANG", "TMPDIR")
           if key in os.environ},
        **provider,
        "EDUMIND_DATABASE_URL": local_workspace_database_url(),
        "EDUMIND_PRODUCT_MODE": "dynamic",
        "EDUMIND_OM_GENERATION_DEV": "1",
        "EDUMIND_OM_ENABLE_PROCEDURAL_SKILL": settings.get("EDUMIND_OM_ENABLE_PROCEDURAL_SKILL") or "0",
        "EDUMIND_OM_SCHEDULER": settings.get("EDUMIND_OM_SCHEDULER") or "legacy",
        "EDUMIND_OM_MAX_MODEL_CALLS": "25",
        "EDUMIND_OM_MAX_PROMPT_BYTES": str(800 * 1024),
        "EDUMIND_PROVIDER_STRUCTURED_TRANSPORT": "responses_json_schema",
    }


def serve() -> None:
    import uvicorn

    from app.core.config import get_provider_settings
    from app.main import app
    from app.services import course_generation_jobs, course_runtime, course_step_worker
    from scripts.live_demo_courses import router
    from scripts.local_om_workspace import OWNER_FILE, enable_on_loopback

    if not OWNER_FILE.is_file():
        raise RuntimeError("The local learning identity file is missing.")
    enable_on_loopback(app)
    get_provider_settings()
    # Preserve the output allowance used by the existing local interactive courses.
    course_generation_jobs.P0_DEFAULT_MAX_OUTPUT_TOKENS = 16_384
    course_runtime.P0_DEFAULT_MAX_OUTPUT_TOKENS = 16_384
    course_step_worker.P0_DEFAULT_MAX_OUTPUT_TOKENS = 16_384
    app.state.test_course_catalog = True
    app.include_router(router())
    uvicorn.run(app, host="127.0.0.1", port=8197, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
    environment = api_environment()
    os.environ.clear()
    os.environ.update(environment)
    serve()
