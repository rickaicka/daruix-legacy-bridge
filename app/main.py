from fastapi import Depends, FastAPI, HTTPException, Query, status

from app.dependencies import get_repository
from app.legacy.connection import LegacyDatabaseUnavailable
from app.legacy.repository import (
    LegacyColumnNotFound,
    LegacyRepository,
    LegacyResourceNotFound,
    LegacyTableNotFound,
)
from app.schemas import (
    AuthenticationRequest,
    AuthenticationResponse,
    BudgetStageCatalogItemResponse,
    ClientCatalogItemResponse,
    ClientResponse,
    CommercialCatalogItemResponse,
    LegacyTableInfoResponse,
    LegacyTablePageResponse,
    SupplyGroupResponse,
    WorkResponse,
)
from app.security import require_service_auth
from app.payment_orders import router as payment_orders_router
from app.payment_oc_catalog import router as payment_oc_catalog_router
from app.fiscal_invoices import router as fiscal_invoices_router
from app.fiscal_extensions import router as fiscal_extensions_router
from app.fiscal_search import router as fiscal_search_router

app = FastAPI(
    title="Daruix Legacy Bridge",
    version="0.5.0",
    docs_url=None,
    redoc_url=None,
)


app.include_router(payment_orders_router)
app.include_router(payment_oc_catalog_router)
app.include_router(fiscal_invoices_router)
app.include_router(fiscal_extensions_router)
app.include_router(fiscal_search_router)


@app.exception_handler(LegacyDatabaseUnavailable)
async def database_unavailable_handler(_, error: LegacyDatabaseUnavailable):
    from fastapi.responses import JSONResponse

    return JSONResponse(
        status_code=503,
        content={
            "detail": str(error),
            "code": "legacy_database_unavailable",
        },
    )


@app.get("/health/live")
def liveness():
    return {"status": "ok"}


@app.get("/health/ready", dependencies=[Depends(require_service_auth)])
def readiness(repository: LegacyRepository = Depends(get_repository)):
    repository.ping()
    return {"status": "ok", "database": "reachable"}


@app.post(
    "/v1/authenticate",
    response_model=AuthenticationResponse,
    dependencies=[Depends(require_service_auth)],
)
def authenticate(
    payload: AuthenticationRequest,
    repository: LegacyRepository = Depends(get_repository),
):
    return repository.authenticate(payload.username, payload.password)


@app.get(
    "/v1/clients",
    response_model=list[ClientResponse],
    dependencies=[Depends(require_service_auth)],
)
def clients(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    repository: LegacyRepository = Depends(get_repository),
):
    return repository.list_clients(search.strip(), limit)


@app.get(
    "/v1/clients/catalog",
    response_model=list[ClientCatalogItemResponse],
    dependencies=[Depends(require_service_auth)],
)
def client_catalog(repository: LegacyRepository = Depends(get_repository)):
    return repository.list_client_catalog()


@app.get(
    "/v1/works",
    response_model=list[WorkResponse],
    dependencies=[Depends(require_service_auth)],
)
def works(
    client_name: str = Query(default="", max_length=255),
    client_document: str = Query(default="", max_length=30),
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    repository: LegacyRepository = Depends(get_repository),
):
    return repository.list_works(
        client_name.strip(),
        client_document.strip(),
        search.strip(),
        limit,
    )


@app.get(
    "/v1/works/{work_id}",
    response_model=WorkResponse,
    dependencies=[Depends(require_service_auth)],
)
def work(
    work_id: int,
    repository: LegacyRepository = Depends(get_repository),
):
    result = repository.get_work(work_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Obra não encontrada.",
        )
    return result


@app.get(
    "/v1/budgeting/tables",
    response_model=list[LegacyTableInfoResponse],
    dependencies=[Depends(require_service_auth)],
)
def budgeting_tables(repository: LegacyRepository = Depends(get_repository)):
    return repository.list_budgeting_tables()


@app.get(
    "/v1/supply-groups",
    response_model=list[SupplyGroupResponse],
    dependencies=[Depends(require_service_auth)],
)
def supply_groups(repository: LegacyRepository = Depends(get_repository)):
    return repository.list_supply_groups()


@app.get(
    "/v1/commercial/tables",
    response_model=list[LegacyTableInfoResponse],
    dependencies=[Depends(require_service_auth)],
)
def commercial_tables(repository: LegacyRepository = Depends(get_repository)):
    return repository.list_commercial_tables()


@app.get(
    "/v1/commercial/{resource}",
    response_model=LegacyTablePageResponse,
    dependencies=[Depends(require_service_auth)],
)
def commercial_table(
    resource: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    search: str = Query(default="", max_length=255),
    filter_column: str = Query(default="", max_length=255),
    filter_value: str = Query(default="", max_length=500),
    repository: LegacyRepository = Depends(get_repository),
):
    if bool(filter_column.strip()) != bool(filter_value.strip()):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="filter_column e filter_value devem ser enviados juntos.",
        )

    try:
        return repository.list_commercial_table(
            resource=resource.strip(),
            offset=offset,
            limit=limit,
            search=search.strip(),
            filter_column=filter_column.strip(),
            filter_value=filter_value.strip(),
        )
    except LegacyResourceNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error
    except LegacyTableNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error
    except LegacyColumnNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        ) from error


@app.get(
    "/v1/business-segments",
    response_model=list[CommercialCatalogItemResponse],
    dependencies=[Depends(require_service_auth)],
)
def business_segments(repository: LegacyRepository = Depends(get_repository)):
    try:
        return repository.list_business_segments()
    except (LegacyTableNotFound, LegacyColumnNotFound) as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error


@app.get(
    "/v1/company-types",
    response_model=list[CommercialCatalogItemResponse],
    dependencies=[Depends(require_service_auth)],
)
def company_types(repository: LegacyRepository = Depends(get_repository)):
    try:
        return repository.list_company_types()
    except (LegacyTableNotFound, LegacyColumnNotFound) as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error


@app.get(
    "/v1/budgeting/stage-catalog",
    response_model=list[BudgetStageCatalogItemResponse],
    dependencies=[Depends(require_service_auth)],
)
def budget_stage_catalog(
    repository: LegacyRepository = Depends(get_repository),
):
    try:
        return repository.list_budget_stage_catalog()
    except LegacyTableNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error

@app.get(
    "/v1/budgeting/{resource}",
    response_model=LegacyTablePageResponse,
    dependencies=[Depends(require_service_auth)],
)
def budgeting_table(
    resource: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    search: str = Query(default="", max_length=255),
    filter_column: str = Query(default="", max_length=255),
    filter_value: str = Query(default="", max_length=500),
    repository: LegacyRepository = Depends(get_repository),
):
    if bool(filter_column.strip()) != bool(filter_value.strip()):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="filter_column e filter_value devem ser enviados juntos.",
        )

    try:
        return repository.list_budgeting_table(
            resource=resource.strip(),
            offset=offset,
            limit=limit,
            search=search.strip(),
            filter_column=filter_column.strip(),
            filter_value=filter_value.strip(),
        )
    except LegacyResourceNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error
    except LegacyTableNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from error
    except LegacyColumnNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        ) from error


@app.get(
    "/v1/material-requisitions/tables",
    response_model=list[LegacyTableInfoResponse],
    dependencies=[Depends(require_service_auth)],
)
def material_requisition_tables(repository: LegacyRepository = Depends(get_repository)):
    return repository.list_material_requisition_tables()


@app.get(
    "/v1/material-requisitions/{resource}",
    response_model=LegacyTablePageResponse,
    dependencies=[Depends(require_service_auth)],
)
def material_requisition_table(
    resource: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    search: str = Query(default="", max_length=255),
    filter_column: str = Query(default="", max_length=255),
    filter_value: str = Query(default="", max_length=500),
    repository: LegacyRepository = Depends(get_repository),
):
    if bool(filter_column.strip()) != bool(filter_value.strip()):
        raise HTTPException(status_code=422,
                            detail="filter_column e filter_value devem ser enviados juntos.")
    try:
        return repository.list_material_requisition_table(
            resource=resource.strip(), offset=offset, limit=limit,
            search=search.strip(), filter_column=filter_column.strip(),
            filter_value=filter_value.strip(),
        )
    except (LegacyResourceNotFound, LegacyTableNotFound) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except LegacyColumnNotFound as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get(
    "/v1/purchase-orders/last-sequence",
    dependencies=[Depends(require_service_auth)],
)
def purchase_order_last_sequence(
    pc: str = Query(pattern=r"^PC[0-9]{5}$"),
    repository: LegacyRepository = Depends(get_repository),
):
    try:
        return repository.last_purchase_order_sequence(pc)
    except (LegacyTableNotFound, LegacyColumnNotFound, ValueError) as error:
        # Uma sequência ambígua nunca deve virar zero.
        raise HTTPException(status_code=409, detail=str(error)) from error
