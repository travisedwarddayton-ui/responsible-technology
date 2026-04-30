"""Spec §6 — compliance helpers (lawful basis, purpose binding, vault)."""
from vm.compliance.basis import (  # noqa: F401
    ProcessingBasis,
    BasisLookupError,
    VALID_BASES,
    get_basis,
    list_bases,
    load_catalog_from_yaml,
)
