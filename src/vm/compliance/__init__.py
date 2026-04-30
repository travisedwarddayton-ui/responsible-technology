"""Spec §6 — compliance helpers (lawful basis, purpose binding, vault)."""
from vm.compliance.basis import (  # noqa: F401
    ProcessingBasis,
    BasisLookupError,
    VALID_BASES,
    get_basis,
    list_bases,
    load_catalog_from_yaml,
)
from vm.compliance.vault import (  # noqa: F401
    Vault,
    LocalAESGCMBackend,
    hash_for_lookup,
    default_vault,
    register_active_key,
)
from vm.compliance.purpose import (  # noqa: F401
    UnknownPurposeError,
    with_purpose,
    current_purpose,
)
