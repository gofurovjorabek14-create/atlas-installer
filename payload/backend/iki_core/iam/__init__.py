"""iam — общий привилегированный контур доступа iki_core.

Даёт всем платформам единый RBAC (rbac.py) и единый контур КОНТРОЛИРУЕМОЙ
реидентификации (reident.py): обратный путь псевдоним → личность существует
ТОЛЬКО здесь, за обязательным контролем «в четыре глаза» (4-eyes), с правами,
обоснованием, лимитом частоты и неизменяемым аудитом. Аналитический контур иного
пути к личности не имеет.
"""

from iki_core.iam.rbac import (
    KNOWN_PERMISSIONS,
    REIDENT_APPROVE,
    REIDENT_EXECUTE,
    Principal,
    Role,
    has_permission,
    role,
)
from iki_core.iam.reident import (
    AuditLog,
    FakePseudonymMapLookup,
    JustificationRequired,
    PseudonymMapLookup,
    RateLimitExceeded,
    ReidentAuditEntry,
    ReidentError,
    ReidentNotFound,
    ReidentPermissionDenied,
    ReidentRecord,
    ReidentRequest,
    ReidentService,
    ReidentStateError,
    SelfApprovalRejected,
)

__all__ = [
    # rbac
    "Role",
    "Principal",
    "has_permission",
    "role",
    "REIDENT_EXECUTE",
    "REIDENT_APPROVE",
    "KNOWN_PERMISSIONS",
    # reident
    "ReidentService",
    "ReidentRequest",
    "ReidentRecord",
    "ReidentAuditEntry",
    "AuditLog",
    "PseudonymMapLookup",
    "FakePseudonymMapLookup",
    "ReidentError",
    "ReidentPermissionDenied",
    "SelfApprovalRejected",
    "JustificationRequired",
    "RateLimitExceeded",
    "ReidentNotFound",
    "ReidentStateError",
]
