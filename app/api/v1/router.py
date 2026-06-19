from fastapi import APIRouter, Depends
from app.api.v1 import sales, sync, auth, expenses, connections
from app.api.deps import require_auth

router = APIRouter(prefix="/api/v1")
router.include_router(auth.router)
router.include_router(sales.router, dependencies=[Depends(require_auth)])
router.include_router(sync.router, dependencies=[Depends(require_auth)])
router.include_router(expenses.router, dependencies=[Depends(require_auth)])
router.include_router(connections.router, dependencies=[Depends(require_auth)])
