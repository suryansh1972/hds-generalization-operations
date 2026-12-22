import os
import tempfile
from pathlib import Path

# Parsed-release caches go to a throwaway directory unless the developer points SEMGEN_CACHE_DIR somewhere (e.g. to
# reuse a cache of the full release); tests never write into the user's cache.
os.environ.setdefault("SEMGEN_CACHE_DIR", tempfile.mkdtemp(prefix="semgen-test-cache-"))
# A developer's ./.env (real data locations) is read by default, so the real-data tests find their inputs there;
# set SEMGEN_ENV_FILE= (empty) to run the suite without it.

import pytest

from semgen.terminology.snomed import default_rf2_dir, load_rf2

# Fake concept constants live in tests.support.fake_snomed; re-exported here.
from tests.support.fake_snomed import (  # noqa: F401
    ANTHRA,
    BIGUANIDE,
    BRCA,
    CKD,
    DAUNO,
    DISEASE,
    DM,
    DOX,
    GFR,
    LVEF,
    MAL_THORAX,
    MALIG,
    MET,
    NEO_BREAST,
    OBS,
    RA,
    RA_OLD_PARENT,
    ROOT,
    STRUCT,
    SUBST,
    T1DM,
    T2DM,
    fake_hierarchy,
)


@pytest.fixture
def fake_h():
    return fake_hierarchy()


def require_rf2() -> Path:
    """The licensed release named by SEMGEN_RF2_DIR; tests that need it are skipped when it is unset or missing."""
    d = default_rf2_dir()
    if d is None or not d.exists():
        pytest.skip("SNOMED CT RF2 release not available (set SEMGEN_RF2_DIR to run real-SNOMED tests)")
    return d


@pytest.fixture(scope="session")
def real_h():
    return load_rf2(require_rf2())
