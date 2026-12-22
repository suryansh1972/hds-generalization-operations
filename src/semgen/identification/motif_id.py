"""Motif identity: one motif per matched anchor, ``motif_id = H(patient, anchor key, MOTIF_DEFINITION_VERSION)``."""
from __future__ import annotations

import hashlib

MOTIF_DEFINITION_VERSION = "patient-disease-centred-1"


def _h(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def motif_id_of(patient_id: str, disease_key: str) -> str:
    return _h(patient_id, disease_key, MOTIF_DEFINITION_VERSION)
