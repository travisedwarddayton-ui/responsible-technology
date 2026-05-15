"""i2c webhook adapters — the hot path that i2c calls on every authorisation.

Public API (kept thin so the router can import without dragging the
whole transitive graph):

    from vm.service.i2c.signing  import verify, SignatureError, SignatureFailure
    from vm.service.i2c.types    import AuthRequest, AuthResponse, ReasonCode
    from vm.service.i2c.resolver import resolve_binding, ResolutionResult
"""

from vm.service.i2c.signing  import SignatureError, SignatureFailure, sign, verify  # noqa: F401
from vm.service.i2c.types    import (  # noqa: F401
    AuthRequest,
    AuthResponse,
    ReasonCode,
    TransactionPostedRequest,
    TransactionPostedResponse,
)
from vm.service.i2c.resolver import ResolutionFailure, ResolutionResult, resolve_binding  # noqa: F401
