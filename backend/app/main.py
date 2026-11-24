from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.auth import router as auth_router
from app.api.orders import router as orders_router
from app.api.scheduling import router as scheduling_router
from app.api.risk import router as risk_router
from app.api.integration import router as integration_router
from app.api.master import router as master_router
from app.api.evaluations import router as evaluations_router
from app.api.adjustments import router as adjustments_router
from app.api.tooling import router as tooling_router
from app.api.integration_sync import router as integration_sync_router
from app.api.outsource import router as outsource_router
from app.api.access_control import router as access_control_router
from app.config.settings import get_settings

settings = get_settings()
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="博众 APS 排程系统后端",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.allow_origins.split(",") if origin.strip()] or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router, prefix=settings.api_prefix)
app.include_router(auth_router, prefix=settings.api_prefix)
app.include_router(orders_router, prefix=settings.api_prefix)
app.include_router(scheduling_router, prefix=settings.api_prefix)
app.include_router(risk_router, prefix=settings.api_prefix)
app.include_router(integration_router, prefix=settings.api_prefix)
app.include_router(master_router, prefix=settings.api_prefix)
app.include_router(evaluations_router, prefix=settings.api_prefix)
app.include_router(adjustments_router, prefix=settings.api_prefix)
app.include_router(tooling_router, prefix=settings.api_prefix)
app.include_router(integration_sync_router, prefix=settings.api_prefix)
app.include_router(outsource_router, prefix=settings.api_prefix)
app.include_router(access_control_router, prefix=settings.api_prefix)

# 本地开发仅提供 frontend/ 静态资源，容器部署由 Nginx 提供页面。
frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
if (frontend_dir / "index.html").exists():
    app.mount("/prototype", StaticFiles(directory=str(frontend_dir), html=True), name="bozhong-prototype")


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    return {"name": settings.app_name, "version": settings.app_version}
