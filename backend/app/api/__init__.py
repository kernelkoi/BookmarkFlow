"""REST entry layer. ``api_router`` is what ``create_app`` includes under ``/api``.

One module per section of design §6: ``system`` (§6.1), ``sources`` (§6.2), ``workspace`` (§6.3)
and ``resources`` (§6.4, with the export). What they must not do is write SQL, which
``tests/test_architecture.py`` checks.
"""

from fastapi import APIRouter

from app.api import insights, resources, sources, system, workspace

api_router = APIRouter()
api_router.include_router(system.router)
api_router.include_router(sources.router)
api_router.include_router(workspace.router)
api_router.include_router(resources.router)
api_router.include_router(insights.router)
