"""Load production router/model registrations for isolated per-file test runs."""

import pytest

from app.main import app

# These historical tests still exercise the retired write handlers using isolated data.
HISTORICAL_GENERATION_TESTS = {
    "test_database_lifespan.py",
    "test_first_screen_diagnostics.py",
    "test_free_course_api.py",
    "test_free_course_profile_create.py",
    "test_free_course_tutor_api.py",
    "test_free_course_records_api.py",
    "test_head_course_empty.py",
    "test_head_course_fixed.py",
    "test_head_course_goal.py",
    "test_head_course_reuse.py",
    "test_hybrid_learning_operations.py",
    "test_learning_closed_loop.py",
    "test_learning_sessions.py",
    "test_p15_free_course_integration.py",
    "test_plan_check_flow.py",
    "test_scene_reexplanation_api.py",
    "test_teaching_node_operations.py",
}


@pytest.fixture(autouse=True)
def historical_generation_handlers(request):
    if request.node.path.name not in HISTORICAL_GENERATION_TESTS:
        yield
        return
    from legacy_generation.http_fixtures import historical_routes

    with historical_routes(app):
        yield
