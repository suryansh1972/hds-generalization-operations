"""Evaluate one numeric measurement: semantics -> unit -> reference interval -> normative state; and magnitude bucket.

The evaluator receives only the columns in ``EVALUATOR_INPUT``. HDS mapping fields (canonical code, mapping status)
are deliberately not among them, so HDS coding cannot influence any result.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

from semgen2.observations.units import unit_key
from semgen2.vertical.intervals import Span, constraint, magnitude, normative, scale
from semgen2.vertical.registry import Registry

LAB_CATEGORY = "http://terminology.hl7.org/CodeSystem/observation-category|laboratory"
QUANT_SEMANTICS = {"quantitative", "continuous_quantitative", "dimensionless_quantitative"}
NON_QUANT_SEMANTICS = {"ordinal_score", "encoded_categorical_state", "categorical"}
TIER_ORDER = ("mayo", "other_authoritative")
DAYS_PER_YEAR = 365.25

EVALUATOR_INPUT = (
    "patient_id", "record_id", "observable_key", "source_system", "source_code", "category_json",
    "value_num", "comparator", "unit", "unit_key", "reference_ranges_json", "effective_start_utc",
    "specimen_type_key",
)


@dataclass(frozen=True)
class Demographics:
    sex: str | None              # FHIR administrative gender
    birth_date: str | None       # YYYY-MM-DD (shifted consistently with event dates)


def _categories(category_json: str | None) -> set[str]:
    out = set()
    for cc in json.loads(category_json) if category_json else []:
        for c in cc.get("coding", []) or []:
            out.add(f"{c.get('system')}|{c.get('code')}")
    return out


VERIFY_FIELDS = ("sex", "age_text", "low_op", "low", "high_op", "high", "unit", "pdf_page")


def _verified(cand: dict, row: dict) -> bool:
    """A Mayo row may produce a classification only if the registry records it as checked against the handbook."""
    v = cand.get("verification") or {}
    if v.get("status") != "source_verified":
        return False
    return any(all(vr.get(k) == row.get(k) for k in VERIFY_FIELDS) for vr in v.get("rows", []))


class Evaluator:
    def __init__(self, registry: Registry, demographics: dict[str, Demographics]):
        self.reg = registry
        self.demo = demographics
        self.rule_version = registry.version

    # -- context ------------------------------------------------------------------------------------------------
    def _age_days(self, row: dict) -> float | None:
        d = self.demo.get(row["patient_id"])
        t = row.get("effective_start_utc")
        if not d or not d.birth_date or t is None:
            return None
        from datetime import date
        try:
            b = date.fromisoformat(d.birth_date[:10])
        except ValueError:
            return None
        return float((t.date() - b).days)

    def _sex(self, row: dict) -> str | None:
        d = self.demo.get(row["patient_id"])
        return d.sex if d else None

    def _conditions(self, cond: dict, age_days: float | None, sex: str | None) -> str | None:
        """None when the population conditions hold, else a reason code."""
        if not cond:
            return None
        if "age_min_years" in cond or "age_max_years" in cond:
            if age_days is None:
                return "insufficient_population_context"
            years = age_days / DAYS_PER_YEAR
            if "age_min_years" in cond and years < cond["age_min_years"]:
                return "not_applicable_population"
            if "age_max_years" in cond and years >= cond["age_max_years"] + 1:   # "15-65 years" includes age 65
                return "not_applicable_population"
        if cond.get("sex"):
            if sex is None:
                return "insufficient_population_context"
            if sex not in cond["sex"]:
                return "not_applicable_population"
        if cond.get("requires_not_pregnant"):
            if sex is None or sex == "female":       # pregnancy status is not recorded
                return "insufficient_population_context"
        if cond.get("requires_context"):              # e.g. smoking status, residence elevation: not recorded
            return "insufficient_population_context"
        return None

    # -- semantics ------------------------------------------------------------------------------------------------
    def semantics(self, row: dict) -> tuple[str, bool, str]:
        """(semantics, unit_required, rule id)."""
        entry = self.reg.observables.get(row["observable_key"])
        if entry:
            return entry["semantics"], entry.get("unit_required", True), f"REG:{entry['observable_key']}"
        dname = self.reg.code_system_dictionary.get(row["source_system"])
        cats = _categories(row["category_json"])
        for rule in self.reg.raw["semantic_rules"]:
            if "dictionary" in rule and rule["dictionary"] == dname:
                item = self.reg.dictionaries.get(dname, {}).get(row["source_code"])
                if item is not None and item.get(rule["field"]) in rule["values"]:
                    return rule["semantics"], rule["unit_required"], rule["rule_id"]
            elif "category" in rule and rule["category"] in cats:
                return rule["semantics"], rule["unit_required"], rule["rule_id"]
        return "unknown", True, "NONE"

    # -- units ----------------------------------------------------------------------------------------------------
    def _unit(self, row: dict, unit_required: bool) -> tuple[str, str | None]:
        """(unit status, UCUM code or None). Generic observables keep the recorded unit key as-is."""
        entry = self.reg.observables.get(row["observable_key"])
        if entry and (entry.get("unit_reliability") or {}).get("status") == "documented_unreliable":
            return "unverifiable", None
        if row["unit_key"] is None:
            return ("missing_required", None) if unit_required else ("acceptable_missing", "1")
        if entry is None:
            return "as_recorded", None
        for u in entry.get("accepted_units", []):
            if u["unit_key"] == row["unit_key"]:
                return "compatible", u["ucum"]
        return "incompatible", None

    def _to(self, span: Span, from_ucum: str | None, to_ucum: str, scope: list[str]) -> tuple[Span | None, str | None]:
        if from_ucum == to_ucum:
            return span, None
        if from_ucum is None:
            return None, None
        conv = self.reg.conversion(from_ucum, to_ucum, scope)
        if conv is None:
            return None, None
        return scale(span, conv["factor"], conv["pre_offset"]), conv["conversion_id"]

    # -- reference intervals --------------------------------------------------------------------------------------
    def _recorded(self, row: dict, span: Span, sem: str, unit_required: bool) -> dict:
        ranges = json.loads(row["reference_ranges_json"]) if row["reference_ranges_json"] else []
        if not ranges:
            return {"status": "absent"}
        cats = _categories(row["category_json"])
        dname = self.reg.code_system_dictionary.get(row["source_system"])
        policy = None
        for p in self.reg.raw["recorded_range_policy"]:
            if ("category" in p and p["category"] in cats) or ("dictionary" in p and p["dictionary"] == dname):
                policy = p
                break
        policy = policy or {"policy_id": "RRP-DEFAULT", **self.reg.raw["recorded_range_default"]}
        if not policy["use"]:
            return {"status": "rejected", "reason": policy["reason"], "policy": policy["policy_id"]}
        usable = [r for r in ranges if self._range_applies(r)]
        if not usable:
            return {"status": "rejected", "reason": "not_applicable_population", "policy": policy["policy_id"]}
        distinct = {json.dumps(r, sort_keys=True) for r in usable}
        if len(distinct) > 1:
            return {"status": "final", "state": None, "reason": "ambiguous_reference_interval", "policy": policy["policy_id"]}
        r = usable[0]
        lo, hi = (r.get("low") or {}), (r.get("high") or {})
        low = lo.get("value") if isinstance(lo.get("value"), (int, float)) else None
        high = hi.get("value") if isinstance(hi.get("value"), (int, float)) else None
        bound_units = {unit_key(q.get("system"), q.get("code"), q.get("unit")) for q in (lo, hi) if q}
        if row["unit_key"] is not None:
            unit_ok = bound_units == {row["unit_key"]}
        else:
            unit_ok = bound_units <= {None} and not unit_required
        out = {"status": "final", "policy": policy["policy_id"], "low": low, "high": high, "unit": row["unit_key"],
               "source_kind": "fhir_recorded", "source_id": "SRC-FHIR-RECORDED", "rule_id": policy["policy_id"],
               "sidedness": "two_sided" if low is not None and high is not None else "incomplete"}
        if not unit_ok:
            out.update(state=None, reason="incompatible_unit")
            return out
        state, reason = normative(span, low, high)
        out.update(state=state, reason=reason)
        return out

    def _range_applies(self, r: dict) -> bool:
        types = {c.get("code") for c in ((r.get("type") or {}).get("coding") or [])}
        if types and not types <= {"normal"}:
            return False
        if r.get("appliesTo") or r.get("age"):
            return False     # conditions this engine cannot evaluate are never assumed to hold
        return True

    def _mayo(self, entry: dict, cand: dict, span: Span, ucum: str | None, age_days, sex) -> dict:
        base = {"source_kind": "mayo", "source_id": "SRC-MAYO-HANDBOOK-2026", "rule_id": f"MAYO:{cand['mnemonic']}:{cand['analyte']}"}
        spec = entry.get("specimen")
        if spec is None:
            return {**base, "state": None, "reason": "unestablished_specimen"}
        if spec != cand["specimen"]:
            return {**base, "state": None, "reason": "incompatible_specimen"}
        rows = self.reg.mayo_rows.get((cand["mnemonic"], cand["analyte"]), [])
        if not rows:
            return {**base, "state": None, "reason": "missing_reference_interval", "detail": "no numeric reference row in the codified Mayo data"}
        if age_days is None:
            return {**base, "state": None, "reason": "insufficient_population_context"}
        app = [r for r in rows if (r["age_min_days"] is None or r["age_min_days"] <= age_days)
               and (r["age_max_days"] is None or age_days < r["age_max_days"])]
        if any(r["sex"] in ("male", "female") for r in app):
            if sex is None:
                return {**base, "state": None, "reason": "insufficient_population_context"}
            app = [r for r in app if r["sex"] in ("any", sex)]
        if not app:
            return {**base, "state": None, "reason": "not_applicable_population"}
        app = [r for r in app if r["low"] is not None or r["high"] is not None]
        if not app:
            return {**base, "state": None, "reason": "missing_reference_interval", "detail": "Mayo states not established"}
        conf = self.reg.raw["mayo_selection"]["confidence"]
        if not all(r["confidence"] in conf for r in app):
            return {**base, "state": None, "reason": "missing_reference_interval", "detail": "codified row below confidence threshold"}
        if len({(r["low"], r["high"], r["unit"]) for r in app}) > 1:
            return {**base, "state": None, "reason": "ambiguous_reference_interval"}
        r = app[0]
        if not _verified(cand, r):
            return {**base, "state": None, "reason": "unverified_reference_rule",
                    "detail": "the selected Mayo row has no matching source verification in the registry"}
        to_ucum = self.reg.raw["mayo_selection"]["unit_map"].get(r["unit"] or "")
        conv_span, conv_id = self._to(span, ucum, to_ucum, entry.get("conversion_scope", [])) if to_ucum else (None, None)
        if conv_span is None:
            return {**base, "state": None, "reason": "incompatible_unit"}
        state, reason = normative(conv_span, r["low"], r["high"], low_inc=r["low_op"] != ">", high_inc=r["high_op"] != "<",
                                  explicit_one_sided=(r["low"] is None) != (r["high"] is None))
        return {**base, "state": state, "reason": reason, "low": r["low"], "high": r["high"], "unit": to_ucum,
                "conversion_id": conv_id, "value_in_interval_unit": conv_span.lo if conv_span.is_point else None,
                "sidedness": "two_sided" if r["low"] is not None and r["high"] is not None else "one_sided_source",
                "provenance": {"mnemonic": r["mnemonic"], "test": self.reg.mayo_tests.get(r["mnemonic"], {}).get("name"),
                               "age_text": r["age_text"], "sex": r["sex"], "pdf_page": r["pdf_page"], "raw": r["raw"],
                               "confidence": r["confidence"]}}

    def _curated(self, entry: dict, ri: dict, span: Span, ucum: str | None, age_days, sex) -> dict:
        src = self.reg.sources[ri["source"]]
        base = {"source_kind": src.get("tier", "other_authoritative"), "source_id": ri["source"], "rule_id": ri["interval_id"],
                "assumptions": ri.get("assumptions", [])}
        reason = self._conditions(ri.get("conditions", {}), age_days, sex)
        if reason:
            return {**base, "state": None, "reason": reason}
        for ctx in ri.get("required_measurement_context", []):
            if not self.reg.raw["measurement_context_sources"][ctx]["sources"]:
                return {**base, "state": None, "reason": "missing_measurement_context", "detail": ctx}
        conv_span, conv_id = self._to(span, ucum, ri["unit"], entry.get("conversion_scope", []))
        if conv_span is None:
            return {**base, "state": None, "reason": "incompatible_unit"}
        one = ri.get("sidedness", "two_sided").startswith("one_sided")
        state, reason = normative(conv_span, ri.get("low"), ri.get("high"), explicit_one_sided=one)
        return {**base, "state": state, "reason": reason, "low": ri.get("low"), "high": ri.get("high"), "unit": ri["unit"],
                "conversion_id": conv_id, "sidedness": ri.get("sidedness", "two_sided")}

    def _normative(self, row, entry, span, sem, unit_required, ucum, age_days, sex) -> tuple[dict, list]:
        attempts = []
        rec = self._recorded(row, span, sem, unit_required)
        if rec["status"] == "final":
            return rec, [{"source_kind": "fhir_recorded", "reason": rec.get("reason")}]
        if rec["status"] == "rejected":
            attempts.append({"source_kind": "fhir_recorded", "reason": rec["reason"], "policy": rec["policy"]})
        candidates: dict[str, list[dict]] = {t: [] for t in TIER_ORDER}
        for cand in (entry or {}).get("mayo", []):
            candidates["mayo"].append(self._mayo(entry, cand, span, ucum, age_days, sex))
        for ri in (entry or {}).get("reference_intervals", []):
            res = self._curated(entry, ri, span, ucum, age_days, sex)
            candidates.setdefault(res["source_kind"], []).append(res)
        for tier in TIER_ORDER:
            applicable = [c for c in candidates[tier] if c.get("low") is not None or c.get("high") is not None]
            attempts += [{"source_kind": c["source_kind"], "rule_id": c["rule_id"], "reason": c.get("reason")}
                         for c in candidates[tier] if c not in applicable]
            if applicable:
                if len({(c["low"], c["high"], c["unit"]) for c in applicable}) > 1:
                    return {"state": None, "reason": "ambiguous_reference_interval", "source_kind": tier}, attempts
                return applicable[0], attempts + [{"source_kind": tier, "rule_id": applicable[0]["rule_id"],
                                                   "reason": applicable[0].get("reason")}]
        specific = [a["reason"] for a in attempts if a.get("reason")]
        return {"state": None, "reason": specific[0] if specific else "missing_reference_interval",
                "source_kind": "none"}, attempts

    # -- magnitude ------------------------------------------------------------------------------------------------
    def _magnitude(self, entry, span, ucum, age_days, sex) -> dict:
        if not entry:
            return {"bucket": None, "reason": "no_magnitude_definition"}
        for ex in entry.get("excluded_bucket_sets", []):
            return {"bucket": None, "reason": ex["reason"], "set_id": ex["set_id"]}
        reasons = []
        for set_id in entry.get("bucket_sets", []):
            bs = self.reg.bucket_sets[set_id]
            r = self._conditions(bs.get("conditions", {}), age_days, sex)
            if r is None and bs.get("method") and bs["method"] != entry.get("method"):
                r = "incompatible_method"
            if r:
                reasons.append((set_id, r))
                continue
            conv_span, conv_id = self._to(span, ucum, bs["unit"], entry.get("conversion_scope", []))
            if conv_span is None:
                reasons.append((set_id, "incompatible_unit"))
                continue
            b, reason = magnitude(conv_span, bs["buckets"])
            if b is not None:
                return {"bucket": b["label"], "set_id": set_id, "min": b["min"], "max": b["max"], "unit": bs["unit"],
                        "source_id": bs["source"], "threshold_kind": bs["threshold_kind"], "conversion_id": conv_id,
                        "value_in_bucket_unit": conv_span.lo if conv_span.is_point else None, "reason": None}
            reasons.append((set_id, reason))
        if not reasons:
            return {"bucket": None, "reason": "no_magnitude_definition"}
        relevant = [x for x in reasons if x[1] != "not_applicable_population"] or reasons
        return {"bucket": None, "reason": relevant[0][1], "set_id": relevant[0][0]}

    # -- one measurement ------------------------------------------------------------------------------------------
    def evaluate(self, row: dict) -> dict:
        entry = self.reg.observables.get(row["observable_key"])
        sem, unit_required, sem_rule = self.semantics(row)
        age_days, sex = self._age_days(row), self._sex(row)
        out = {"semantics": sem, "semantics_rule": sem_rule, "unit_status": "not_evaluated", "unit_ucum": None,
               "age_years": round(age_days / DAYS_PER_YEAR, 2) if age_days is not None else None, "sex": sex,
               "normative": {"state": None, "reason": None, "source_kind": "none"}, "normative_attempts": [],
               "magnitude": {"bucket": None, "reason": None}}

        def both(reason):
            out["normative"] = {"state": None, "reason": reason, "source_kind": "none"}
            out["magnitude"] = {"bucket": None, "reason": reason}
            return out

        x = row["value_num"]
        span = constraint(x, row["comparator"]) if x is not None and math.isfinite(x) else None
        if span is None:
            return both("invalid_measurement")
        dom = (entry or {}).get("value_domain")
        if dom and (x < dom["min"] or x > dom["max"] or (dom.get("integer") and x != int(x)) or row["comparator"]):
            return both("invalid_measurement")
        if sem in NON_QUANT_SEMANTICS:
            return both("not_applicable_for_semantics")
        if sem not in QUANT_SEMANTICS:
            return both("unsupported_observable" if sem_rule == "NONE" else "unknown_measurement_semantics")
        status, ucum = self._unit(row, unit_required)
        out["unit_status"], out["unit_ucum"] = status, ucum
        if status == "missing_required":
            return both("missing_required_unit")
        if status == "unverifiable":
            return both("unit_unverifiable")
        if status == "incompatible":
            return both("incompatible_unit")
        out["normative"], out["normative_attempts"] = self._normative(row, entry, span, sem, unit_required, ucum,
                                                                      age_days, sex)
        out["magnitude"] = self._magnitude(entry, span, ucum, age_days, sex)
        return out
