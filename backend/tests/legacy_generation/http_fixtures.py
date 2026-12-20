"""Install retired handlers only on a historical test app."""

from contextlib import contextmanager

from fastapi.routing import APIRoute

from app.core.product_mode import require_legacy_course_generation
from legacy_generation import free_course_routes, learning_routes, reexplanation_routes


def install(app):
    handlers = {
        "/api/free-courses": free_course_routes.create,
        "/api/free-courses/{course_id}/operations": free_course_routes.operation,
        "/api/free-courses/{course_id}/tutor-turns": free_course_routes.tutor_create,
        "/api/learning-sessions": learning_routes.start_learning_session,
        "/api/learning-units/{unit_id}/classroom/scenes/{scene_key}/reexplanations": (
            reexplanation_routes.stream_reexplanation
        ),
    }
    for index, route in enumerate(app.router.routes):
        if isinstance(route, APIRoute) and route.methods == {"POST"} and route.path in handlers:
            app.router.routes[index] = APIRoute(
                route.path,
                handlers[route.path],
                methods=["POST"],
                status_code=route.status_code,
                response_model=None,
                dependencies=[
                    dep
                    for dep in route.dependencies
                    if dep.dependency is not require_legacy_course_generation
                ],
                dependency_overrides_provider=app,
            )


@contextmanager
def historical_routes(app):
    original = list(app.router.routes)
    try:
        install(app)
        yield
    finally:
        app.router.routes[:] = original
