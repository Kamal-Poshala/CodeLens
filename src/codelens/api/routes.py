from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from codelens import __version__
from codelens.api.schemas import (
    AnalysisOut,
    FileOut,
    FunctionOut,
    HealthOut,
    PageOut,
    ProjectCreate,
    ProjectOut,
    SnippetIn,
    TrendPoint,
)
from codelens.api.service import AnalysisService
from codelens.parsers import registry
from codelens.reporting import get_reporter
from codelens.storage import (
    AnalysisStatus,
    FileQuery,
    FunctionQuery,
    NotFoundError,
)

router = APIRouter()

Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0)]


def get_service(request: Request) -> AnalysisService:
    service: AnalysisService = request.app.state.service
    return service


Service = Annotated[AnalysisService, Depends(get_service)]


def _page(page: Any, model: type[Any]) -> dict[str, Any]:
    return {
        "items": [model.model_validate(item) for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
    }


# ---------------------------------------------------------------- meta
@router.get("/health", response_model=HealthOut, tags=["meta"], summary="Liveness")
def health() -> dict[str, Any]:
    return {"status": "ok", "version": __version__, "languages": registry.languages}


@router.get(
    "/health/ready",
    tags=["meta"],
    summary="Readiness: database reachable and schema up to date",
    responses={503: {"description": "Not ready"}},
)
def ready(service: Service) -> JSONResponse:
    checks = {"database": service.repo.ping()}
    checks["migrations"] = checks["database"] and service.repo.schema_is_current()
    ok = all(checks.values())
    return JSONResponse(
        status_code=200 if ok else 503,
        content={
            "status": "ready" if ok else "not ready",
            "checks": checks,
            "execution": service.settings.execution,
        },
    )


# ------------------------------------------------------------ projects
@router.post("/projects", response_model=ProjectOut, status_code=201, tags=["projects"])
def create_project(body: ProjectCreate, service: Service) -> Any:
    return service.create_project(body.source, body.name)


@router.get("/projects", response_model=PageOut[ProjectOut], tags=["projects"])
def list_projects(service: Service, limit: Limit = 50, offset: Offset = 0) -> Any:
    return _page(service.repo.list_projects(limit, offset), ProjectOut)


@router.get("/projects/{project_id}", response_model=ProjectOut, tags=["projects"])
def get_project(project_id: int, service: Service) -> Any:
    return service.require_project(project_id)


@router.delete("/projects/{project_id}", status_code=204, tags=["projects"])
def delete_project(project_id: int, service: Service) -> Response:
    if not service.repo.delete_project(project_id):
        raise NotFoundError(f"project {project_id} not found")
    return Response(status_code=204)


@router.post(
    "/projects/{project_id}/analyses",
    response_model=AnalysisOut,
    status_code=202,
    tags=["analyses"],
    summary="Start an analysis (runs in the background; poll GET /analyses/{id})",
)
def start_analysis(project_id: int, service: Service, background: BackgroundTasks) -> Any:
    record = service.start_analysis(project_id)
    if service.settings.execution == "inline":
        background.add_task(service.run_analysis, record.id)
    # in "queue" mode the record is already queued: a worker will claim it
    return record


@router.get(
    "/projects/{project_id}/analyses", response_model=PageOut[AnalysisOut], tags=["analyses"]
)
def list_analyses(project_id: int, service: Service, limit: Limit = 50, offset: Offset = 0) -> Any:
    service.require_project(project_id)
    return _page(service.repo.list_analyses(project_id, limit, offset), AnalysisOut)


@router.get(
    "/projects/{project_id}/trend",
    response_model=list[TrendPoint],
    tags=["analyses"],
    summary="Headline metrics of every completed analysis, oldest first",
)
def project_trend(project_id: int, service: Service, limit: Limit = 100) -> Any:
    service.require_project(project_id)
    records = service.repo.list_analyses(project_id, limit=limit).items
    points = []
    for r in reversed(records):
        if r.status is not AnalysisStatus.COMPLETED or not r.summary:
            continue
        s = r.summary
        points.append(
            TrendPoint(
                analysis_id=r.id,
                finished_at=r.finished_at,
                revision=r.revision,
                files=s["files"],
                code_lines=s["lines"]["code"],
                functions=s["functions"],
                average_complexity=s["average_complexity"],
                documentation_coverage=s["documentation_coverage"],
                circular_dependencies=s.get("circular_dependencies", 0),
            )
        )
    return points


# ------------------------------------------------------------ analyses
@router.get("/analyses/{analysis_id}", response_model=AnalysisOut, tags=["analyses"])
def get_analysis(analysis_id: int, service: Service) -> Any:
    record = service.repo.get_analysis(analysis_id)
    if record is None:
        raise NotFoundError(f"analysis {analysis_id} not found")
    return record


@router.get(
    "/analyses/{analysis_id}/report",
    tags=["reports"],
    summary="The full report as JSON, or rendered as markdown or text",
    response_model=None,
)
def get_report(
    analysis_id: int,
    service: Service,
    format: Literal["json", "markdown", "text"] = "json",
) -> Any:
    service.require_completed(analysis_id)
    report = service.repo.get_report(analysis_id)
    assert report is not None
    if format == "json":
        return report.to_dict()
    media = "text/markdown" if format == "markdown" else "text/plain"
    return PlainTextResponse(get_reporter(format).render(report), media_type=media)


@router.get(
    "/analyses/{analysis_id}/functions", response_model=PageOut[FunctionOut], tags=["reports"]
)
def list_functions(
    analysis_id: int,
    service: Service,
    min_complexity: Annotated[int, Query(ge=0)] = 0,
    language: str | None = None,
    path_prefix: str | None = None,
    order_by: Literal["complexity", "length", "parameters", "path"] = "complexity",
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    service.require_completed(analysis_id)
    query = FunctionQuery(min_complexity, language, path_prefix, order_by, limit, offset)
    return _page(service.repo.query_functions(analysis_id, query), FunctionOut)


@router.get("/analyses/{analysis_id}/files", response_model=PageOut[FileOut], tags=["reports"])
def list_files(
    analysis_id: int,
    service: Service,
    language: str | None = None,
    path_prefix: str | None = None,
    order_by: Literal["code_lines", "max_complexity", "imported_by", "path"] = "code_lines",
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    service.require_completed(analysis_id)
    query = FileQuery(language, path_prefix, order_by, limit, offset)
    return _page(service.repo.query_files(analysis_id, query), FileOut)


@router.get("/analyses/{analysis_id}/dependencies", tags=["reports"])
def get_dependencies(analysis_id: int, service: Service) -> dict[str, Any]:
    service.require_completed(analysis_id)
    report = service.repo.get_report(analysis_id)
    assert report is not None
    return report.dependencies.to_dict()


@router.get(
    "/analyses/{analysis_id}/compare",
    tags=["reports"],
    summary="What changed since an earlier analysis of the same project",
)
def compare_analyses(
    analysis_id: int,
    service: Service,
    base: Annotated[int, Query(description="ID of the earlier analysis")],
    complexity_threshold: Annotated[int, Query(ge=1)] = 10,
) -> dict[str, Any]:
    return service.compare(base, analysis_id, complexity_threshold).to_dict()


# ------------------------------------------------------------- snippets
@router.post(
    "/snippets/analyze",
    tags=["snippets"],
    summary="Analyze one file sent in the request body (synchronous)",
)
def analyze_snippet(body: SnippetIn, service: Service) -> dict[str, Any]:
    data = body.source.encode("utf-8")
    if len(data) > service.settings.max_snippet_bytes:
        raise HTTPException(
            413, f"source is larger than {service.settings.max_snippet_bytes} bytes"
        )
    parser = registry.for_path(body.filename)
    if parser is None:
        raise HTTPException(422, f"unsupported file type: {body.filename}")
    return parser.parse(data, body.filename).to_dict()
