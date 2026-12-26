"""Recorded clinical concept instances and recorded FHIR references, read from one patient Bundle.

One instance per clinical event resource (Condition, Procedure, MedicationRequest, MedicationAdministration,
MedicationDispense, MedicationStatement, DiagnosticReport). Observation instances are not re-read here: they come
from the frozen Stage 1 records (``observations_from_stage1``), so they keep the same ``record_id`` that Stage 2 and
Stage 3 features point to.

Identity is the record's own coding: source codings (unmarked + recovered from the HDS ``replaced-codings``
extension) and, for a referenced Medication, its identifiers. One of them, chosen by a fixed system priority, is the
non-lifted anchor identity; the rest are aliases. HDS-added codings are carried only as unverified candidates with
their rule and stage1 ids: no canonical identifier is assigned from them.

References are every ``reference`` inside the resource (``contained`` and extensions excluded), with path name,
direction (source -> target), resolution inside the same bundle, and whether the spec 2.3 allow-list admits the
path as a patient-graph edge. Nothing is inferred: no reference is created that the record does not hold.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from semgen2.fhir.bundle import BundleIndex, ref_id
from semgen2.fhir.coding import split_concept
from semgen2.observations.context import EncounterNode
from semgen2.observations.timefmt import parse_fhir_datetime

EVENT_TYPES = ("Condition", "Procedure", "MedicationRequest", "MedicationAdministration", "MedicationDispense",
               "MedicationStatement", "DiagnosticReport")
CODE_FIELD = {"Condition": "code", "Procedure": "code", "DiagnosticReport": "code",
              "MedicationRequest": "medicationCodeableConcept", "MedicationAdministration": "medicationCodeableConcept",
              "MedicationDispense": "medicationCodeableConcept", "MedicationStatement": "medicationCodeableConcept"}
TIME_FIELDS = {"Procedure": ("performedDateTime", "performedPeriod"),
               "MedicationRequest": ("authoredOn",),
               "MedicationAdministration": ("effectiveDateTime", "effectivePeriod"),
               "MedicationDispense": ("whenHandedOver", "whenPrepared"),
               "MedicationStatement": ("effectiveDateTime", "effectivePeriod", "dateAsserted"),
               "DiagnosticReport": ("effectiveDateTime", "effectivePeriod", "issued"),
               "Condition": ("onsetDateTime", "onsetPeriod", "recordedDate")}
ROLE_BY_TYPE = {"Procedure": "procedure_performed", "MedicationRequest": "medication_requested",
                "MedicationAdministration": "medication_administered", "MedicationDispense": "medication_dispensed",
                "MedicationStatement": "medication_statement", "DiagnosticReport": "diagnostic_report"}
SEMANTIC_BY_TYPE = {"Condition": "condition", "Procedure": "procedure", "DiagnosticReport": "diagnostic_report",
                    "MedicationRequest": "medication", "MedicationAdministration": "medication",
                    "MedicationDispense": "medication", "MedicationStatement": "medication"}

UNRESOLVED_CANDIDATE = "unresolved_hds_candidate_unverified"
UNRESOLVED_NONE = "unresolved_no_candidate"


@dataclass(frozen=True)
class Config:
    priority: tuple[str, ...]
    med_identifier_systems: frozenset[str]
    allow_list: dict[str, frozenset[str]]
    encounter_path: dict[str, str]
    invalid_status: dict[str, frozenset[str]]
    intent_allowed: frozenset[str]
    admin_categories: dict[str, dict[str, frozenset[str]]]
    condition_category_role: dict[str, str]
    condition_default_role: str
    suspected: frozenset[str]
    observation_role_by_profile: dict[str, str]
    observation_default_role: str
    observation_semantic: dict[str, str]

    @classmethod
    def from_json(cls, raw: dict) -> "Config":
        inv = raw["invalid_status"]
        roles = raw["roles"]
        return cls(
            priority=tuple(raw["identity_system_priority"]["value"]),
            med_identifier_systems=frozenset(raw["medication_identifier_systems"]["value"]),
            allow_list={k: frozenset(v) for k, v in raw["reference_allow_list"]["value"].items()},
            encounter_path=dict(raw["encounter_reference_path"]["value"]),
            invalid_status={k: frozenset(v) for k, v in inv.items() if isinstance(v, list)},
            intent_allowed=frozenset(inv["MedicationRequest.intent_allowed"]),
            admin_categories={rt: {s: frozenset(c) for s, c in v.items()}
                              for rt, v in raw["administrative_categories"].items() if isinstance(v, dict)},
            condition_category_role=dict(roles["condition_category_role"]),
            condition_default_role=roles["condition_default_role"],
            suspected=frozenset(roles["condition_suspected_verification"]),
            observation_role_by_profile=dict(roles["observation_role_by_profile"]),
            observation_default_role=roles["observation_default_role"],
            observation_semantic=dict(roles["observation_role_semantic_type"]))


def _json(v) -> str | None:
    return json.dumps(v, ensure_ascii=False, sort_keys=True) if v not in (None, [], {}) else None


def _cc_codes(cc) -> list[str]:
    if isinstance(cc, dict):
        return [c.get("code") for c in cc.get("coding", []) or [] if c.get("code")]
    return []


def _profile(r: dict) -> str | None:
    p = (r.get("meta") or {}).get("profile") or []
    return p[0].rsplit("/", 1)[-1] if p else None


def choose_identity(codings: list[dict], priority: tuple[str, ...]) -> dict | None:
    """The coding that is the anchor identity: highest system priority, then lexicographic (system, code)."""
    usable = [c for c in codings if c.get("code")]
    if not usable:
        return None
    rank = {s: i for i, s in enumerate(priority)}
    return min(usable, key=lambda c: (rank.get(c.get("system") or "", len(rank)), c.get("system") or "", c["code"]))


def _event_time(r: dict, rt: str) -> tuple[str | None, str | None, object]:
    for f in TIME_FIELDS.get(rt, ()):
        v = r.get(f)
        if isinstance(v, dict):                      # Period: the start is the event time; end kept in raw
            raw = v.get("start") or v.get("end")
            if raw:
                t = parse_fhir_datetime(raw)
                return f, json.dumps(v, sort_keys=True), t.utc if t else None
        elif isinstance(v, str) and v:
            t = parse_fhir_datetime(v)
            return f, v, t.utc if t else None
    return None, None, None


def walk_references(node, path: str = ""):
    """(path, reference string) for every reference in a resource, skipping contained resources and extensions."""
    if isinstance(node, dict):
        ref = node.get("reference")
        if isinstance(ref, str) and path:
            yield path, ref
        for k, v in node.items():
            if k in ("contained", "extension", "modifierExtension", "reference") or k.startswith("_"):
                continue
            yield from walk_references(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        for v in node:
            yield from walk_references(v, path)


def references(idx: BundleIndex, cfg: Config) -> list[dict]:
    rows = []
    for key, r in idx.by_ref.items():
        rt = r["resourceType"]
        allowed = cfg.allow_list.get(rt, frozenset())
        for path, ref in walk_references(r):
            tkey, target = idx.resolve(ref)
            rows.append({"patient_id": idx.patient_key, "source_type": rt, "source_id": r["id"], "path": path,
                         "target_reference": ref,
                         "target_type": target["resourceType"] if target else (tkey.split("/")[0] if tkey and "/" in tkey else None),
                         "target_id": target["id"] if target else ref_id(tkey),
                         "resolved": target is not None, "allow_listed": path in allowed})
    return rows


def _status_reason(rt: str, r: dict, cfg: Config) -> str | None:
    if rt == "Condition":
        ver = set(_cc_codes(r.get("verificationStatus")))
        if ver & cfg.invalid_status.get("Condition.verificationStatus", frozenset()):
            return "invalid_verification_status"
        if set(_cc_codes(r.get("clinicalStatus"))) & cfg.invalid_status.get("Condition.clinicalStatus", frozenset()):
            return "invalid_clinical_status"
        return None
    if r.get("status") in cfg.invalid_status.get(rt, frozenset()):
        return "invalid_status"
    if rt == "MedicationRequest" and r.get("intent") not in cfg.intent_allowed:
        return "request_intent_not_order"
    return None


def _admin_category(rt: str, r: dict, cfg: Config) -> bool:
    rules = cfg.admin_categories.get(rt)
    if not rules:
        return False
    cats = r.get("category")
    for cc in (cats if isinstance(cats, list) else [cats]):
        for c in (cc or {}).get("coding", []) or []:
            if c.get("code") in rules.get(c.get("system"), frozenset()):
                return True
    return False


def event_instances(idx: BundleIndex, encounters: dict[str, EncounterNode], cfg: Config, optimus_ids: set[str],
                    source_member: str, source_sha: str, mapping_version: str) -> list[dict]:
    rows = []
    for rt in EVENT_TYPES:
        for r in sorted(idx.by_type.get(rt, []), key=lambda x: x["id"]):
            rows.append(_event_row(idx, encounters, cfg, optimus_ids, rt, r, source_member, source_sha, mapping_version))
    return rows


def _event_row(idx, encounters, cfg, optimus_ids, rt, r, source_member, source_sha, mapping_version) -> dict:
    med_id = None
    codings: list[dict] = []
    hds: list = []
    text = None
    cc = r.get(CODE_FIELD[rt])
    if cc is None and rt.startswith("Medication") and isinstance(r.get("medicationReference"), dict):
        mkey, med = idx.resolve(r["medicationReference"])
        med_id = ref_id(mkey)
        if med is not None:
            cc = med.get("code")
            for i in med.get("identifier", []) or []:
                if i.get("system") in cfg.med_identifier_systems and i.get("value"):
                    codings.append({"system": i["system"], "code": i["value"], "display": None, "origin": "medication_identifier"})
    split = split_concept(cc)
    text = split.text
    codings = [{"system": c.system, "code": c.code, "display": c.display, "origin": c.origin}
               for c in split.source if c.code] + codings
    hds = list(split.canonical)
    ident = choose_identity(codings, cfg.priority)

    # role and assertion
    ver = _cc_codes(r.get("verificationStatus"))
    clin = _cc_codes(r.get("clinicalStatus"))
    cats = r.get("category")
    cat_codes = [c for cc_ in (cats if isinstance(cats, list) else [cats]) for c in _cc_codes(cc_)]
    if rt == "Condition":
        role = next((cfg.condition_category_role[c] for c in cat_codes if c in cfg.condition_category_role),
                    cfg.condition_default_role)
        if set(ver) & cfg.suspected:
            role += "_suspected"
    else:
        role = ROLE_BY_TYPE[rt]

    # encounter binding: only the recorded reference path, never inferred
    path = cfg.encounter_path.get(rt)
    eref = (r.get(path) or {}).get("reference") if path and isinstance(r.get(path), dict) else None
    enc_id, enc_status, root = None, "absent", None
    if eref:
        ekey, enc = idx.resolve(eref)
        if enc is not None and enc.get("resourceType") == "Encounter":
            enc_id, enc_status = enc["id"], "resolved"
            node = encounters.get(enc_id)
            root = node.root_id if node else None
        else:
            enc_id, enc_status = ref_id(ekey), "unresolved"
    subj_key, _ = idx.resolve(r.get("subject"))
    subject_ok = subj_key is not None and subj_key == idx.patient_ref

    reason = None
    if not subject_ok:
        reason = "subject_not_bundle_patient"
    elif ident is None:
        reason = "no_source_identity"
    elif enc_status == "unresolved":
        reason = "encounter_reference_unresolved"
    else:
        reason = _status_reason(rt, r, cfg)
    if reason is None and _admin_category(rt, r, cfg):
        reason = "administrative_category"

    tfield, traw, tutc = _event_time(r, rt)
    s1 = sorted({i for c in hds for i in c.stage1_ids})
    kg = sorted(i for i in s1 if i in optimus_ids)
    label = ((ident or {}).get("display") or next((c["display"] for c in codings if c.get("display")), None) or text
             or next((c["code"] for c in codings if c["system"] and c["system"].endswith("medication-name")), None)
             or (ident or {}).get("code"))
    sys_, code = (ident or {}).get("system"), (ident or {}).get("code")
    return {
        "concept_instance_id": f"{rt}/{r['id']}", "patient_id": idx.patient_key, "patient_resource_id": ref_id(idx.patient_ref),
        "resource_type": rt, "resource_id": r["id"], "component_index": None, "record_id": None, "profile": _profile(r),
        "clinical_semantic_type": SEMANTIC_BY_TYPE[rt], "clinical_role": role,
        "source_system": sys_, "source_code": code, "source_display": (ident or {}).get("display"),
        "source_identity_key": f"{sys_}|{code}" if ident else None,
        "anchor_key": f"{rt}|{role}|{sys_}|{code}" if ident else None,
        "source_codings_json": _json(codings), "label": label,
        "canonical_concept_id": None, "canonical_label": None,
        "canonical_mapping_status": UNRESOLVED_CANDIDATE if hds else UNRESOLVED_NONE,
        "mapping_relation": "unverified" if hds else None,
        "hds_candidate_codings_json": _json([{"system": c.system, "code": c.code, "rule": c.rule,
                                              "stage1_ids": list(c.stage1_ids)} for c in hds]),
        "mapping_provenance": "urn:hds:fhir:coding-added" if hds else None,
        "mapping_version": mapping_version if hds else None,
        "hds_stage1_ids_json": _json(s1), "optimuskg_candidate_ids_json": _json(kg),
        "optimuskg_mapping_status": ("hds_candidate_unverified" if kg else "no_candidate_in_kg") if s1 else "no_candidate",
        "status": r.get("status"), "clinical_status": "|".join(clin) or None, "verification_status": "|".join(ver) or None,
        "intent": r.get("intent"), "category_codes": "|".join(cat_codes) or None,
        "event_time_field": tfield, "event_time_raw": traw, "event_time_utc": tutc,
        "encounter_reference_path": path, "encounter_id": enc_id, "encounter_ref_status": enc_status,
        "root_episode_id": root, "medication_resource_id": med_id,
        "request_id": ref_id(idx.resolve(r.get("request"))[0]) if isinstance(r.get("request"), dict) else None,
        "instance_valid": reason is None, "instance_exclusion_reason": reason,
        "source_member": source_member, "source_sha256": source_sha,
    }


def observations_from_stage1(obs, cfg: Config, optimus_ids: set[str], mapping_version: str):
    """Observation concept instances from the Stage 1 records (polars DataFrame in, polars DataFrame out)."""
    import polars as pl
    role = pl.col("profile").str.split("/").list.last().replace_strict(
        cfg.observation_role_by_profile, default=cfg.observation_default_role)
    inv = sorted(cfg.invalid_status.get("Observation", frozenset()))
    ids_of = {j: sorted({i for c in json.loads(j) for i in c.get("stage1_ids") or []})
              for j in obs["canonical_codings_json"].drop_nulls().unique().to_list()}
    hds_ids = pl.col("canonical_codings_json").replace_strict(ids_of, default=[], return_dtype=pl.List(pl.Utf8))
    df = obs.select(
        pl.concat_str([pl.lit("Observation/"), pl.col("observation_id"),
                       pl.when(pl.col("component_index").is_not_null()).then(pl.concat_str([pl.lit("#"), pl.col("component_index").cast(pl.Utf8)])).otherwise(pl.lit(""))]).alias("concept_instance_id"),
        "patient_id", "patient_resource_id", pl.lit("Observation").alias("resource_type"),
        pl.col("observation_id").alias("resource_id"), "component_index", "record_id",
        pl.col("profile").str.split("/").list.last().alias("profile"),
        role.alias("clinical_role"),
        pl.col("source_system"), pl.col("source_code"), pl.col("source_display"),
        pl.col("observable_key"), pl.col("observable_label").alias("label"),
        pl.col("source_codings_json"), pl.col("canonical_codings_json"), pl.col("canonical_rule"),
        pl.col("status"), pl.col("category_json"), pl.col("effective_raw"), pl.col("effective_start_utc"),
        pl.col("encounter_id"), pl.col("encounter_ref_status"), pl.col("episode_id"),
        pl.col("subject_matches_patient"), pl.col("source_member"), pl.col("source_sha256"),
    ).with_columns(hds_ids.alias("_s1"))
    df = df.with_columns(
        pl.col("clinical_role").replace_strict(cfg.observation_semantic, default="observable").alias("clinical_semantic_type"),
        pl.col("observable_key").alias("source_identity_key"),
        pl.concat_str([pl.lit("Observation|"), pl.col("clinical_role"), pl.lit("|"), pl.col("observable_key")]).alias("anchor_key"),
        pl.lit(None, pl.Utf8).alias("canonical_concept_id"), pl.lit(None, pl.Utf8).alias("canonical_label"),
        pl.when(pl.col("canonical_codings_json").is_not_null()).then(pl.lit(UNRESOLVED_CANDIDATE)).otherwise(pl.lit(UNRESOLVED_NONE)).alias("canonical_mapping_status"),
        pl.when(pl.col("canonical_codings_json").is_not_null()).then(pl.lit("unverified")).alias("mapping_relation"),
        pl.col("canonical_codings_json").alias("hds_candidate_codings_json"),
        pl.when(pl.col("canonical_codings_json").is_not_null()).then(pl.lit("urn:hds:fhir:coding-added")).alias("mapping_provenance"),
        pl.when(pl.col("canonical_codings_json").is_not_null()).then(pl.lit(mapping_version)).alias("mapping_version"),
    )
    kg = df.select("record_id", "_s1").explode("_s1").filter(pl.col("_s1").is_in(sorted(optimus_ids)))
    kg = kg.group_by("record_id").agg(pl.col("_s1").sort().alias("_kg"))
    df = df.join(kg, on="record_id", how="left")
    to_json = lambda c: pl.when(pl.col(c).list.len() > 0).then(
        pl.concat_str([pl.lit('["'), pl.col(c).list.join('", "'), pl.lit('"]')]))
    reason = (pl.when(~pl.col("subject_matches_patient").fill_null(False)).then(pl.lit("subject_not_bundle_patient"))
              .when(pl.col("source_identity_key").is_null()).then(pl.lit("no_source_identity"))
              .when(pl.col("encounter_ref_status") == "unresolved").then(pl.lit("encounter_reference_unresolved"))
              .when(pl.col("status").is_in(inv)).then(pl.lit("invalid_status")))
    return df.with_columns(
        to_json("_s1").alias("hds_stage1_ids_json"), to_json("_kg").alias("optimuskg_candidate_ids_json"),
        pl.when(pl.col("_s1").list.len() == 0).then(pl.lit("no_candidate"))
          .when(pl.col("_kg").list.len() > 0).then(pl.lit("hds_candidate_unverified"))
          .otherwise(pl.lit("no_candidate_in_kg")).alias("optimuskg_mapping_status"),
        pl.lit(None, pl.Utf8).alias("clinical_status"), pl.lit(None, pl.Utf8).alias("verification_status"),
        pl.lit(None, pl.Utf8).alias("intent"), pl.lit(None, pl.Utf8).alias("category_codes"),
        pl.when(pl.col("effective_raw").is_not_null()).then(pl.lit("effective")).alias("event_time_field"),
        pl.col("effective_raw").alias("event_time_raw"), pl.col("effective_start_utc").alias("event_time_utc"),
        pl.lit("encounter").alias("encounter_reference_path"), pl.col("episode_id").alias("root_episode_id"),
        pl.lit(None, pl.Utf8).alias("medication_resource_id"), pl.lit(None, pl.Utf8).alias("request_id"),
        reason.is_null().alias("instance_valid"), reason.alias("instance_exclusion_reason"),
    )
