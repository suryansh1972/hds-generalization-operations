"""Stage 6: context-constrained, evidence-guided clinical motif identification and construction.

Four separate layers, never mixed:
  1. recorded patient graph: clinical resource instances (Stage 5 eligible identities, Stage 4 instances) and Encounter
     connectors, joined only by recorded, allow-listed FHIR references (Stage 4 ``fhir_references``); the Patient hub is
     never traversed; reverse traversal keeps each edge's original direction and predicate;
  2. clinical relevance evidence: the frozen Stage 5 final tables (KG pair statuses, empirical associations);
  3. membership decisions: the admission policy below (one implementation, configurable policies A-E);
  4. exploratory associations: empirical-only extensions (policy E), kept in their own output category.

Expansion starts from every selected Stage 5 anchor occurrence (grouped when structurally interchangeable: same
patient, root episode, anchor role, encounter and order reference), stays inside the root episode, admits a candidate
role only with positive admissible relevance to an anchor already in the group (or, policy D, a documented
order-administration reference to an admitted member), ranks admissible candidates by the coverage-aware group
compatibility baseline, and stops when nothing is admissible or a budget is reached. Structures are induced
subgraphs on members + their encounters + tree connectors, canonicalised exactly (permutations within label classes).
"""
from __future__ import annotations

import hashlib
import itertools
import json
import resource
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.anchors.pipeline import _sha

STAGE6_VERSION = "stage6-motifs-0.2.0"  # 0.2.0 = Stage 6.1 corrections (A-E behaviour unchanged)
EVALUATED = ("applicable_evidence_found", "no_admissible_path", "contextual_evidence_only", "evidence_blocked_by_policy")
MED_ROLES = ("medication_request", "medication_administration")


# ------------------------------------------------------------------ evidence registry (read-only view of Stage 5 final)

class Evidence:
    def __init__(self, pairs: pl.DataFrame, emp: pl.DataFrame, cand: pl.DataFrame, policy: dict, tau: float, counted: list[str]):
        self.tau, self.counted = tau, set(counted)
        self.p = {}
        for a, b, st, r, basis, fam, pids, reason in pairs.select("source_ct", "target_ct", "status", "r_kg", "evidence_basis", "r_by_family_json",
                                                                  "path_ids", "reason").iter_rows():
            self.p[(a, b) if a < b else (b, a)] = (st, r, basis, fam, pids, reason)
        self.e = {}
        for a, b, st, q, qby, n11, lift, lo, dep in emp.filter(pl.col("a_kind").ne("kbta_feature") & pl.col("b_kind").ne("kbta_feature")).select(
                "a", "b", "empirical_status", "q_bh", "q_by", "n11", "smoothed_lift", "ci_low", "definitional_dependency").iter_rows():
            self.e[(a, b)] = (st, q, qby, n11, lift, lo, dep)
        self.kbta = defaultdict(list)
        for a, b, q, lift in emp.filter((pl.col("empirical_status") == "supported") & (pl.col("a_kind").eq("kbta_feature") | pl.col("b_kind").eq("kbta_feature"))).select(
                "a", "b", "q_bh", "smoothed_lift").iter_rows():
            k, f = (b, a) if a.startswith("KBTA::") else (a, b)
            self.kbta[k].append((f, q, lift))
        self.role = dict(zip(cand["anchor_key"], cand["evidence_role"]))
        self.eps = {k: {x.split("[")[0] for x in (v or "").split(";") if x.endswith("[exact_identity]") or x.endswith("[ingredient_level]")}
                    for k, v in zip(cand["anchor_key"], cand["okg_endpoints"])}
        comp = set()
        for r1, lst in policy.items():
            for x in lst:
                comp.add((r1, x["role"]))
                comp.add((x["role"], r1))
        self.comp = comp

    def pair(self, u: str, v: str) -> dict:
        """Status of one unordered concept pair as Stage 5 recorded it, with the comparison-type decision first."""
        ru, rv = self.role.get(u), self.role.get(v)
        if (ru, rv) not in self.comp:
            return {"class": "incompatible", "status": f"no comparison policy for {ru} x {rv}"}
        if self.eps.get(u) and self.eps.get(u) & self.eps.get(v, set()):
            return {"class": "incompatible", "status": "self_equivalent (shared exact KG endpoint)"}
        x = self.p.get((u, v) if u < v else (v, u))
        if x is None:
            return {"class": "unavailable", "status": "not_in_stage5_cache"}
        st, r, basis, fam, pids, reason = x
        if st not in EVALUATED:
            return {"class": "unavailable", "status": st}
        fams = sorted(f for f, val in (json.loads(fam) if fam else {}).items() if f in self.counted and val >= self.tau)
        adm = r is not None and r >= self.tau
        return {"class": "admitted" if adm else "evaluated", "status": st, "r_kg": r, "basis": basis, "families": fams, "path_ids": pids,
                "broader_context": st == "contextual_evidence_only", "reason": reason,
                "direction": "medication -> condition" if (ru in MED_ROLES or rv in MED_ROLES) else "condition -- condition"}

    def unit(self, u: str, v: str, p: dict) -> tuple:
        """Evidence-unit key for one eligible pair (Stage 6.1 correction 3). Two role pairs share a unit only when both
        sides carry Stage 5 validated KG endpoints (exact_identity / ingredient_level), the endpoint SETS are identical
        (combination products keep their own multi-ingredient set) and Stage 5 recorded identical evidence for them
        (status, r_kg, counted families, KG path ids). Otherwise the role pair is its own unit; a pair with a side lacking
        validated endpoints is an unresolved equivalence. Returns (key, resolved)."""
        eu, evv = self.eps.get(u), self.eps.get(v)
        if not eu or not evv:
            return ("role", min(u, v), max(u, v)), False
        a, b = (frozenset(eu), frozenset(evv)) if self.role.get(u, "") >= self.role.get(v, "") else (frozenset(evv), frozenset(eu))
        if p["class"] in ("admitted", "evaluated"):
            return ("unit", tuple(sorted(a)), tuple(sorted(b)), p["status"], round(p["r_kg"] or 0, 9), tuple(p.get("families") or ()), p.get("path_ids") or "",
                    p.get("direction")), True
        return ("unit_unavailable", tuple(sorted(a)), tuple(sorted(b)), p["status"]), True

    def empirical(self, u: str, v: str) -> dict | None:
        x = self.e.get((u, v) if u < v else (v, u))
        if x is None:
            return None
        st, q, qby, n11, lift, lo, dep = x
        return {"status": st, "q_bh": q, "q_by": qby, "n11": n11, "smoothed_lift": lift, "ci_low": lo, "definitional": dep}


# ------------------------------------------------------------------ recorded patient graph

@dataclass
class Episode:
    patient_id: str
    root: str
    parent: dict                         # encounter -> parent encounter (recorded partOf, inside this root episode)
    by_role: dict = field(default_factory=lambda: defaultdict(list))
    req_of: dict = field(default_factory=dict)          # MA instance id -> MR instance id (recorded request)
    reqd_by: dict = field(default_factory=lambda: defaultdict(list))   # MR instance id -> [MA instance ids]

    def chain(self, e):
        out = [e]
        while out[-1] in self.parent:
            out.append(self.parent[out[-1]])
        return out

    def tree_path(self, e1, e2):
        """Encounter-to-encounter edges along the recorded partOf tree (original direction child -partOf-> parent)."""
        if e1 == e2:
            return []
        c1, c2 = self.chain(e1), self.chain(e2)
        lca = next((x for x in c1 if x in set(c2)), None)
        if lca is None:
            return None
        up = c1[:c1.index(lca)]
        down = c2[:c2.index(lca)]
        return [(f"Encounter/{x}", "partOf", f"Encounter/{self.parent[x]}") for x in up + down]

    def path(self, x: dict, y: dict):
        """Shortest recorded connecting path between two instances of this episode: a direct order-administration
        reference, else instance -> encounter -(partOf tree)- encounter <- instance."""
        if self.req_of.get(x["id"]) == y["id"]:
            return [(x["node"], "request", y["node"])]
        if self.req_of.get(y["id"]) == x["id"]:
            return [(y["node"], "request", x["node"])]
        t = self.tree_path(x["enc"], y["enc"])
        if t is None:
            return None
        return [(x["node"], x["enc_path"], f"Encounter/{x['enc']}")] + t + [(y["node"], y["enc_path"], f"Encounter/{y['enc']}")]


def load_graph(stage1: Path, stage4: Path, stage5f: Path) -> dict:
    items = pl.read_parquet(stage5f / "context_items.parquet").filter(pl.col("item_source") == "recorded_concept")
    cc = pl.read_parquet(stage4 / "clinical_concepts.parquet", columns=["concept_instance_id", "resource_type", "resource_id", "clinical_role", "encounter_reference_path",
                                                                       "encounter_id", "root_episode_id", "event_time_utc", "status", "request_id", "instance_valid"])
    inst = items.join(cc, left_on="source_instance_id", right_on="concept_instance_id", how="left", suffix="_s4")
    enc = pl.read_parquet(stage1 / "encounters.parquet")
    refs = pl.read_parquet(stage4 / "fhir_references.parquet")
    return {"inst": inst, "enc": enc, "refs": refs}


def build_episodes(inst: pl.DataFrame, enc: pl.DataFrame, refs: pl.DataFrame) -> tuple[dict, dict]:
    pof = refs.filter((pl.col("source_type") == "Encounter") & (pl.col("path") == "partOf") & pl.col("resolved") & pl.col("allow_listed"))
    parent = dict(zip(pof["source_id"], pof["target_id"]))
    root = dict(zip(enc["encounter_id"], enc["root_id"]))
    enc_patient = dict(zip(enc["encounter_id"], enc["patient_id"]))
    eps, nodes = {}, {}
    mr_res = {}
    for r in inst.iter_rows(named=True):
        n = {"id": r["source_instance_id"], "node": r["source_instance_id"], "role": r["item_key"], "kind": r["item_kind"], "patient": r["patient_id"],
             "rtype": r["resource_type"], "rid": r["resource_id"], "enc": r["encounter_id"], "root": r["root_episode_id"], "enc_path": r["encounter_reference_path"],
             "time": r["event_time_utc"].isoformat() if r["event_time_utc"] else None, "status": r["status"], "request_id": r["request_id"]}
        nodes[n["id"]] = n
        if r["resource_type"] == "MedicationRequest":
            mr_res[(r["patient_id"], r["resource_id"])] = n["id"]
        if n["root"] is None:
            continue
        key = (n["patient"], n["root"])
        if key not in eps:
            eps[key] = Episode(n["patient"], n["root"], {e: p for e, p in parent.items() if root.get(e) == n["root"] and enc_patient.get(e) == n["patient"]})
        eps[key].by_role[n["role"]].append(n)
    cross = []
    for n in nodes.values():
        if n["rtype"] == "MedicationAdministration" and n["request_id"]:
            t = mr_res.get((n["patient"], n["request_id"]))
            if t is None:
                continue
            m = nodes[t]
            if n["root"] is not None and n["root"] == m["root"]:
                eps[(n["patient"], n["root"])].req_of[n["id"]] = t
                eps[(n["patient"], n["root"])].reqd_by[t].append(n["id"])
            else:
                cross.append({"source": n["id"], "target": t, "source_root": n["root"], "target_root": m["root"]})
    for e in eps.values():
        for lst in e.by_role.values():
            lst.sort(key=lambda x: (x["time"] is None, x["time"] or "", x["id"]))
    return eps, {"nodes": nodes, "cross_episode_request_refs": cross}


# ------------------------------------------------------------------ admission and group compatibility

def group_compat(ev: Evidence, members: dict, v: str) -> dict:
    pairs = []
    for u in sorted(members):
        p = ev.pair(u, v)
        pairs.append((u, p))
    elig = [(u, p) for u, p in pairs if p["class"] != "incompatible"]
    evald = [(u, p) for u, p in elig if p["class"] in ("admitted", "evaluated")]
    adm = [(u, p) for u, p in elig if p["class"] == "admitted"]
    ne, nv, na = len(elig), len(evald), len(adm)
    return {"pairs": pairs, "eligible": ne, "evaluated": nv, "admitted": na, "unavailable": ne - nv, "incompatible": len(pairs) - ne,
            "admitted_fraction_evaluated": na / nv if nv else None, "evidence_coverage": nv / ne if ne else None,
            "admitted_fraction_all_eligible": na / ne if ne else None, **unit_compat(ev, [(u, v, p) for u, p in elig])}


def unit_compat(ev: Evidence, elig: list) -> dict:
    """Effective (evidence-unit) counterpart of the binary-admission baseline: the same eligible pairs, deduplicated by
    evidence unit in numerator AND denominator; a unit's class is the class of its (identical) pairs."""
    units, unresolved = {}, 0
    for u, v, p in elig:
        k, ok = ev.unit(u, v, p)
        unresolved += (not ok)
        units.setdefault(k, p["class"])
    ue = len(units)
    uv = sum(1 for c in units.values() if c in ("admitted", "evaluated"))
    ua = sum(1 for c in units.values() if c == "admitted")
    return {"units_eligible": ue, "units_evaluated": uv, "units_admitted": ua, "unresolved_equivalence_pairs": unresolved,
            "eff_admitted_fraction_evaluated": ua / uv if uv else None, "eff_evidence_coverage": uv / ue if ue else None,
            "eff_admitted_fraction_all_eligible": ua / ue if ue else None}


def _nearest(ep: Episode, src: dict, cands: list[dict], radius: int):
    best = None
    for c in cands:
        p = ep.path(src, c)
        if p is None:
            continue
        k = (len(p), c["time"] is None, c["time"] or "", c["id"])
        if best is None or k < best[0]:
            best = (k, c, p)
    if best is None or len(best[2]) > radius:
        return None, (len(best[2]) if best else None)
    return best[1], best[2]


def evaluate(ep: Episode, ev: Evidence, pol: dict, budgets: dict, members: dict, seed_role: str, v: str) -> dict:
    """Decision for candidate role v against the current group. members: role -> member dict."""
    gc = group_compat(ev, members, v)
    anchors = [u for u, m in members.items() if m["is_anchor"]] if pol["relevance_sources"] == "anchors" else [seed_role]
    if pol.get("condition_group_safeguard") and v.startswith("Condition|"):
        conds = [u for u in sorted(members) if u.startswith("Condition|")]
        if conds and not any(ev.pair(u, v)["class"] == "admitted" for u in conds):
            # no admitted condition-condition KG evidence and no recorded condition-condition reference exists in the
            # allow-list (Condition.evidence / stage.assessment / Encounter.diagnosis are absent in the source)
            return {"role": v, "gc": gc, "admissible": False, "basis": None, "source": None, "inst": None, "path": None, "evidence": None,
                    "radius_rejected": 0, "reason": "insufficient_condition_group_evidence",
                    "condition_group": [{"condition": u, **{k: ev.pair(u, v).get(k) for k in ("class", "status", "r_kg")}} for u in conds]}
    srcs = []
    adm = pol["admission"]
    if "context" in adm:
        srcs.append(("context", seed_role, None))
    if "kg" in adm:
        for u, p in gc["pairs"]:
            if u in anchors and p["class"] == "admitted":
                srcs.append(("kg", u, p))
    if "documented_reference" in adm:
        for u, m in members.items():
            inst = m["inst"]
            refs = [ep.reqd_by.get(inst["id"], [])] if inst["rtype"] == "MedicationRequest" else [[ep.req_of[inst["id"]]] if inst["id"] in ep.req_of else []]
            ids = {i for lst in refs for i in lst}
            hits = [c for c in ep.by_role[v] if c["id"] in ids]
            if hits:
                srcs.append(("documented_reference", u, hits))
    if "empirical" in adm:
        for u in anchors:
            e = ev.empirical(u, v)
            if e and e["status"] == "supported" and not e["definitional"]:
                srcs.append(("empirical", u, e))
    out = {"role": v, "gc": gc, "admissible": False, "basis": None, "source": None, "inst": None, "path": None, "reason": None, "evidence": None,
           "radius_rejected": 0}
    order = {"kg": 0, "documented_reference": 1, "empirical": 2, "context": 3}
    srcs.sort(key=lambda s: (order[s[0]], -(s[2]["r_kg"] or 0) if s[0] == "kg" else 0, s[1]))
    for basis, u, info in srcs:
        cands = info if basis == "documented_reference" else ep.by_role[v]
        inst, path = _nearest(ep, members[u]["inst"], cands, budgets["max_radius"])
        if inst is None:
            out["radius_rejected"] += 1
            continue
        out.update(admissible=True, basis=basis, source=u, inst=inst, path=path, evidence=info if basis != "documented_reference" else
                   {"reference": "MedicationAdministration.request", "semantics": "order_administration"})
        break
    if not out["admissible"]:
        out["reason"] = rejection_reason(gc, srcs, out["radius_rejected"], ev, anchors, v, pol)
    return out


def rejection_reason(gc, srcs, radius_rej, ev, anchors, v, pol) -> str:
    if radius_rej:
        return "outside_traversal_radius"
    if gc["eligible"] == 0:
        return "no_compatible_comparison_role"
    if any(p["class"] == "admitted" for _, p in gc["pairs"]):
        return "admitted_relation_only_with_non_anchor_member"
    emp = any((ev.empirical(u, v) or {}).get("status") == "supported" for u in anchors)
    if gc["evaluated"] == 0:
        return "evidence_unavailable" + ("; empirical_only_association" if emp else "")
    sts = {p["status"] for _, p in gc["pairs"] if p["class"] == "evaluated"}
    tag = ("contextual_broader_only" if "contextual_evidence_only" in sts else "blocked_by_policy" if "evidence_blocked_by_policy" in sts
           else "non_counted_family_only" if "applicable_evidence_found" in sts else "no_admissible_path")
    return f"evaluated_not_admitted:{tag}" + ("; empirical_only_association" if emp else "")


def rank_key(pol, e, seed_role):
    gc = e["gc"]
    if pol["rank"] == "path_length":
        return (len(e["path"]), e["role"])
    if pol["rank"] == "seed_r_kg":
        p = dict(gc["pairs"]).get(seed_role, {})
        return (-(p.get("r_kg") or 0), len(e["path"]), e["role"])
    if pol["rank"] == "group_compatibility_effective":
        f, c = gc["eff_admitted_fraction_all_eligible"], gc["eff_evidence_coverage"]
        return (-(f if f is not None else -1), -(c if c is not None else -1), -gc["units_admitted"], len(e["path"]), e["role"])
    f = gc["admitted_fraction_all_eligible"]
    c = gc["evidence_coverage"]
    return (-(f if f is not None else -1), -(c if c is not None else -1), -gc["admitted"], {"kg": 0, "documented_reference": 1, "empirical": 2, "context": 3}[e["basis"]],
            len(e["path"]), e["role"])


def expand(ep: Episode, ev: Evidence, pol: dict, budgets: dict, seed: dict, selected: set[str]) -> dict:
    """Deterministic bounded greedy growth from one seed instance. Returns accepted steps, first-step admissible
    candidates (for the retained 2-role subpatterns), final decisions for every other candidate role, stop reason."""
    members = {seed["role"]: {"inst": seed, "is_anchor": True, "basis": "seed", "source": None, "step": 0, "path": [], "evidence": None, "gc": None}}
    roles = sorted(r for r in ep.by_role if r != seed["role"])
    steps, first, evals, truncated = [], None, 0, False
    stop = None
    while True:
        if len(members) >= budgets["max_roles"]:
            stop = "max_roles"
            break
        adm = []
        for r in roles:
            if r in members:
                continue
            evals += 1
            if evals > budgets["max_candidate_evaluations"]:
                truncated = True
                break
            e = evaluate(ep, ev, pol, budgets, members, seed["role"], r)
            if e["admissible"]:
                adm.append(e)
        if first is None:
            first = sorted(adm, key=lambda e: rank_key(pol, e, seed["role"]))
        if truncated:
            stop = "candidate_evaluation_budget"
            break
        if not adm:
            stop = "no_admissible_extension"
            break
        best = min(adm, key=lambda e: rank_key(pol, e, seed["role"]))
        members[best["role"]] = {"inst": best["inst"], "is_anchor": bool(pol["secondary_anchors"] and best["role"] in selected), "basis": best["basis"],
                                 "source": best["source"], "step": len(steps) + 1, "path": best["path"], "evidence": best["evidence"], "gc": best["gc"]}
        steps.append(best)
    final = {r: evaluate(ep, ev, pol, budgets, members, seed["role"], r) for r in roles if r not in members}
    return {"members": members, "steps": steps, "first": first or [], "final": final, "stop": stop, "evaluations": min(evals, budgets["max_candidate_evaluations"]),
            "truncated": truncated}


# ------------------------------------------------------------------ structure and canonical identity

def structure(ep: Episode, insts: list[dict]) -> tuple[list, list]:
    """Induced recorded subgraph on: member instances + their own encounters + the partOf tree connectors between
    those encounters (unique in a tree), with every allow-listed recorded edge among these nodes. Independent of seed
    and of the path used during search."""
    encs = sorted({i["enc"] for i in insts})
    keep = set(encs)
    for a, b in itertools.combinations(encs, 2):
        for s, _, d in ep.tree_path(a, b) or []:
            keep |= {s.split("/", 1)[1], d.split("/", 1)[1]}
    nodes = [(i["node"], i["role"], "clinical") for i in insts] + [(f"Encounter/{e}", "Encounter", "connector") for e in sorted(keep)]
    ids = {n for n, _, _ in nodes}
    edges = set()
    for i in insts:
        edges.add((i["node"], i["enc_path"], f"Encounter/{i['enc']}"))
        if ep.req_of.get(i["id"]) in ids:
            edges.add((i["node"], "request", ep.req_of[i["id"]]))
    for e in keep:
        p = ep.parent.get(e)
        if p in keep:
            edges.add((f"Encounter/{e}", "partOf", f"Encounter/{p}"))
    return nodes, sorted(edges)


def canonical(nodes: list, edges: list) -> tuple[str, list]:
    """Exact canonical code for a small labelled directed graph: nodes are ordered by label, and every permutation
    inside each equal-label class is tried; the lexicographically smallest (labels, edges) encoding is the code. Two
    graphs get the same code iff they are isomorphic as labelled directed graphs with typed edges."""
    lab = {n: l for n, l, _ in nodes}
    classes = defaultdict(list)
    for n, l, _ in nodes:
        classes[l].append(n)
    order = sorted(classes)
    best, best_map = None, None
    for perm in itertools.product(*[itertools.permutations(sorted(classes[l])) for l in order]):
        seq = [n for grp in perm for n in grp]
        idx = {n: i for i, n in enumerate(seq)}
        code = json.dumps([[lab[n] for n in seq], sorted([idx[s], p, idx[d]] for s, p, d in edges)], separators=(",", ":"))
        if best is None or code < best:
            best, best_map = code, seq
    return best, best_map


def pattern_id(code: str) -> str:
    return "M" + hashlib.sha256(code.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ run one policy over the cohort

def seed_groups(pa: pl.DataFrame, nodes: dict) -> list[dict]:
    """Selected anchor occurrences grouped when structurally interchangeable for expansion: same patient, root episode,
    anchor role, encounter and (administrations) order reference. Every occurrence id is kept as seed provenance."""
    g = defaultdict(list)
    for r in pa.iter_rows(named=True):
        n = nodes.get(r["concept_instance_id"])
        req = n["request_id"] if n else None
        g[(r["patient_id"], r["root_episode_id"], r["anchor_key"], r["encounter_id"], req)].append(r)
    out = []
    for k, rows in sorted(g.items(), key=lambda kv: tuple("" if x is None else x for x in kv[0])):
        rows.sort(key=lambda r: r["concept_instance_id"])
        out.append({"key": k, "rows": rows, "rep": rows[0]["concept_instance_id"]})
    return out


def run_policy(name: str, pol: dict, budgets: dict, eps: dict, graph: dict, ev: Evidence, seeds: list[dict], selected: set[str], anchor_info: dict) -> dict:
    nodes = graph["nodes"]
    occ, dec, steps_out = {}, [], []
    pats = {}
    seed_results = []
    t0 = time.time()
    for s in seeds:
        rep = s["rows"][0]
        seed = nodes.get(rep["concept_instance_id"])
        pid, root, role = s["key"][0], s["key"][1], s["key"][2]
        status5 = min((x["occurrence_evidence_status"] for x in s["rows"]), key=lambda v: v.startswith("unresolved"))
        base = {"config": name, "seed_key": "|".join("" if x is None else str(x) for x in s["key"]), "patient_id": pid, "root_episode_id": root, "seed_role": role}
        info = {"seed_encounter_id": s["key"][3], "seed_request_id": s["key"][4], "seed_instance": rep["concept_instance_id"], "n_seed_occurrences": len(s["rows"]),
                "stage5_statuses": sorted({x["occurrence_evidence_status"] for x in s["rows"]}), "stage5_tier": rep["evidence_tier"]}
        if seed is None or root is None:
            seed_results.append({**base, **info, "category": "anchor_without_episode", "stop": "no_episode_context", "multi_role_groups": 0})
            if not pol.get("exploratory") and not pol.get("workflow_only"):
                _singleton(occ, pats, name, None, seed or {"node": rep["concept_instance_id"], "role": role, "enc": None, "id": rep["concept_instance_id"]},
                           s, "anchor_without_episode", anchor_info)
            continue
        ep = eps[(pid, root)]
        res = expand(ep, ev, pol, budgets, seed, selected)
        groups = []
        for e in res["first"][: budgets["max_branching"]]:
            groups.append(("subpattern_2role", {role: {"inst": seed, "is_anchor": True, "basis": "seed"}, e["role"]: {"inst": e["inst"], "basis": e["basis"],
                                                                                                               "is_anchor": bool(pol["secondary_anchors"] and e["role"] in selected)}}))
        if len(res["members"]) > 2 or (len(res["members"]) == 2 and not groups):
            groups.append(("greedy_maximal", res["members"]))
        if pol.get("exploratory"):
            groups = [(k, m) for k, m in groups if any(x["basis"] == "empirical" for x in m.values())]
        if pol.get("workflow_only"):
            groups = [(k, m) for k, m in groups if all(x["basis"] in ("seed", "documented_reference") for x in m.values())]
        cat = ("multi_role" if groups else "no_exploratory_extension" if pol.get("exploratory") else "no_workflow_link" if pol.get("workflow_only") else
               "unresolved_selected_anchor" if status5.startswith("unresolved") else "singleton_anchor_pattern")
        seed_results.append({**base, **info, "category": cat, "stop": res["stop"], "multi_role_groups": len(groups), "evaluations": res["evaluations"],
                             "truncated": res["truncated"], "candidate_roles": len(res["final"]) + len(res["steps"]), "accepted_steps": len(res["steps"]),
                             "secondary_anchors": sum(1 for r, m in res["members"].items() if m["is_anchor"] and r != role),
                             "context_pairs_eligible": sum(e["gc"]["eligible"] for e in res["final"].values()),
                             "context_pairs_evaluated": sum(e["gc"]["evaluated"] for e in res["final"].values()),
                             "condition_group_rejections": sum(1 for e in res["final"].values() if e["reason"] == "insufficient_condition_group_evidence")})
        if not groups and not pol.get("exploratory") and not pol.get("workflow_only"):
            _singleton(occ, pats, name, ep, seed, s, cat, anchor_info)
        for kind, mem in groups:
            insts = [m["inst"] for m in mem.values()]
            nds, eds = structure(ep, insts)
            code, seq = canonical(nds, eds)
            pid_ = pattern_id(code)
            pats.setdefault(pid_, (code, nds, eds, seq))
            bind = tuple(seq)
            k = (pid_, bind)
            anchors_in = sorted(r for r, m in mem.items() if m.get("is_anchor"))
            basis = sorted({m["basis"] for r, m in mem.items() if r != role})
            pairs = [(u, v, ev.pair(u, v)) for u, v in itertools.combinations(sorted(mem), 2)]
            el = [p for p in pairs if p[2]["class"] != "incompatible"]
            evd = [p for p in el if p[2]["class"] in ("admitted", "evaluated")]
            ad = [p for p in el if p[2]["class"] == "admitted"]
            fams = sorted({f for _, _, p in ad for f in p.get("families", [])})
            uc = unit_compat(ev, el)
            ids = {i["id"] for i in insts}
            wf = []
            for i in insts:
                t = ep.req_of.get(i["id"])
                if t and t not in ids:
                    wf.append({"member": i["id"], "reference": "MedicationAdministration.request", "target": t, "target_role": nodes[t]["role"]})
                for a in ep.reqd_by.get(i["id"], []):
                    if a not in ids:
                        wf.append({"member": i["id"], "reference": "MedicationAdministration.request (inbound)", "target": a, "target_role": nodes[a]["role"]})
            if k not in occ:
                occ[k] = {"config": name, "pattern_id": pid_, "patient_id": pid, "root_episode_id": root, "bindings": list(bind),
                          "category": "exploratory_empirical" if pol.get("exploratory") else "multi_role", "group_kind": kind,
                          "roles": sorted(mem), "n_roles": len(mem), "anchor_roles": anchors_in, "n_anchor_roles": len(anchors_in),
                          "extension_bases": basis, "admitted_families": fams, "pairs_eligible": len(el), "pairs_evaluated": len(evd), "pairs_admitted": len(ad),
                          "group_evidence_coverage": len(evd) / len(el) if el else None, "group_admitted_fraction_all_eligible": len(ad) / len(el) if el else None,
                          "group_admitted_fraction_evaluated": len(ad) / len(evd) if evd else None,
                          "encounters": sorted({i["enc"] for i in insts}), "connectors": sum(1 for _, _, t in nds if t == "connector"),
                          "seed_keys": [], "seed_roles": [], "seed_occurrence_ids": [], "group_kinds": [],
                          "alternative_bindings": {i["role"]: [c["id"] for c in ep.by_role[i["role"]] if c["enc"] == i["enc"] and c["id"] != i["id"]][:50] for i in insts},
                          "member_basis": {r: m["basis"] for r, m in mem.items()}, "member_source": {r: m.get("source") for r, m in mem.items()},
                          "n_condition_roles": sum(1 for r in mem if r.startswith("Condition|")),
                          "n_medication_roles": sum(1 for r in mem if r.startswith("Medication")),
                          **uc, "workflow_refs_outside_motif": len(wf), "workflow_refs_json": json.dumps(wf[:25])}
                if pol.get("workflow_only"):
                    occ[k]["category"] = "medication_workflow"
            o = occ[k]
            o["seed_keys"].append(base["seed_key"])
            o["seed_roles"].append(role)
            o["seed_occurrence_ids"].append([r["concept_instance_id"] for r in s["rows"]])
            o["group_kinds"].append(kind)
        # decisions: accepted steps with group compatibility at acceptance, final decision for every other candidate
        for i, e in enumerate(res["steps"], 1):
            dec.append(_dec(base, e, "accepted", i, ev))
        for r, e in sorted(res["final"].items()):
            dec.append(_dec(base, e, "rejected" if not e["admissible"] else "admissible_not_added", None, ev))
        if pol.get("exploratory") is not True and ev.kbta.get(role):
            for f, q, lift in ev.kbta[role]:
                dec.append({**base, "decision": "kbta_annotation", "candidate_role": f, "basis": "empirical_kbta_annotation (not structural)",
                            "reason": f"supported Stage 5 association q_bh={q:.4f} smoothed_lift={lift:.2f}; feature identity only"})
    return {"occ": occ, "pats": pats, "dec": dec, "seeds": seed_results, "seconds": round(time.time() - t0, 1), "ev": ev}


def _singleton(occ, pats, name, ep, seed, s, cat, anchor_info):
    nds = [(seed["node"], seed["role"], "clinical")]
    eds = []
    if ep is not None and seed.get("enc"):
        nds.append((f"Encounter/{seed['enc']}", "Encounter", "connector"))
        eds = [(seed["node"], seed["enc_path"], f"Encounter/{seed['enc']}")]
    code, seq = canonical(nds, eds)
    pid_ = pattern_id(code)
    pats.setdefault(pid_, (code, nds, eds, seq))
    k = (pid_, tuple(seq))
    if k not in occ:
        occ[k] = {"config": name, "pattern_id": pid_, "patient_id": s["key"][0], "root_episode_id": s["key"][1], "bindings": list(seq), "category": cat,
                  "group_kind": "singleton", "roles": [seed["role"]], "n_roles": 1, "anchor_roles": [seed["role"]], "n_anchor_roles": 1, "extension_bases": [],
                  "admitted_families": [], "pairs_eligible": 0, "pairs_evaluated": 0, "pairs_admitted": 0, "group_evidence_coverage": None,
                  "group_admitted_fraction_all_eligible": None, "group_admitted_fraction_evaluated": None, "encounters": [seed["enc"]] if seed.get("enc") else [],
                  "connectors": len(nds) - 1, "seed_keys": [], "seed_roles": [], "seed_occurrence_ids": [], "group_kinds": [], "alternative_bindings": {},
                  "member_basis": {seed["role"]: "seed"}, "member_source": {seed["role"]: None},
                  "n_condition_roles": int(seed["role"].startswith("Condition|")), "n_medication_roles": int(seed["role"].startswith("Medication")),
                  "units_eligible": 0, "units_evaluated": 0, "units_admitted": 0, "unresolved_equivalence_pairs": 0, "eff_admitted_fraction_evaluated": None,
                  "eff_evidence_coverage": None, "eff_admitted_fraction_all_eligible": None, "workflow_refs_outside_motif": 0, "workflow_refs_json": "[]"}
    o = occ[k]
    o["seed_keys"].append("|".join("" if x is None else str(x) for x in s["key"]))
    o["seed_roles"].append(seed["role"])
    o["seed_occurrence_ids"].append([r["concept_instance_id"] for r in s["rows"]])
    o["group_kinds"].append("singleton")


def _dec(base, e, decision, step, ev):
    gc = e["gc"]
    ev_ = e.get("evidence") or {}
    pairs = [{"member": u, "class": p["class"], "status": p["status"], "r_kg": p.get("r_kg"), "families": p.get("families"), "broader_context": p.get("broader_context")}
             for u, p in gc["pairs"]]
    return {**base, "decision": decision, "step": step, "candidate_role": e["role"], "candidate_instance": e["inst"]["id"] if e["inst"] else None,
            "basis": e["basis"], "relevance_source": e["source"], "reason": e["reason"],
            "path": " ; ".join(f"{s} -{p}-> {d}" for s, p, d in e["path"]) if e["path"] else None, "path_length": len(e["path"]) if e["path"] else None,
            "pairs_eligible": gc["eligible"], "pairs_evaluated": gc["evaluated"], "pairs_admitted": gc["admitted"], "pairs_unavailable": gc["unavailable"],
            "pairs_incompatible": gc["incompatible"], "admitted_fraction_evaluated": gc["admitted_fraction_evaluated"], "evidence_coverage": gc["evidence_coverage"],
            "admitted_fraction_all_eligible": gc["admitted_fraction_all_eligible"], "pair_detail_json": json.dumps(pairs, default=str),
            "units_eligible": gc["units_eligible"], "units_evaluated": gc["units_evaluated"], "units_admitted": gc["units_admitted"],
            "eff_evidence_coverage": gc["eff_evidence_coverage"], "eff_admitted_fraction_all_eligible": gc["eff_admitted_fraction_all_eligible"],
            "condition_group_json": json.dumps(e["condition_group"], default=str) if e.get("condition_group") else None,
            "evidence_json": json.dumps({k: v for k, v in ev_.items() if k != "reason"}, default=str) if ev_ else None}


# ------------------------------------------------------------------ cohort run, validation, outputs

def run_stage6(stage1: Path, stage2: Path, stage3: Path, stage4: Path, stage41: Path, stage5f: Path, out_dir: Path, cfg: dict, shas: dict, log=print,
               write: bool = True, policies: list[str] | None = None, budgets: dict | None = None, baseline: Path | None = None) -> dict:
    t0 = time.time()
    watched = sorted(p for d in (stage1, stage2, stage3, stage4, stage41, stage5f) for p in d.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    budgets = budgets or {k: v for k, v in cfg["budgets"].items() if k != "provenance"}
    g = load_graph(stage1, stage4, stage5f)
    eps, graph = build_episodes(g["inst"], g["enc"], g["refs"])
    cand = pl.read_parquet(stage5f / "anchor_candidates.parquet").filter(pl.col("eligible"))
    e5 = json.loads((stage5f / "evidence_config.json").read_text())["evidence_config"]
    ev = Evidence(pl.read_parquet(stage5f / "clinical_relevance_pairs.parquet"), pl.read_parquet(stage5f / "empirical_relevance.parquet"), cand,
                  e5["comparison_policy_v2"]["by_role"], e5["tau_E"]["value"], e5["connectivity_families"]["value"])
    pa = pl.read_parquet(stage5f / "patient_anchors.parquet")
    selected = set(cand.filter(pl.col("selected"))["anchor_key"])
    anchor_info = {r["anchor_key"]: r for r in cand.select("anchor_key", "label", "anchor_type", "evidence_tier", "rank_in_type", "rank_within_tier", "evidence_role").iter_rows(named=True)}
    seeds = seed_groups(pa, graph["nodes"])
    log(f"[{time.time() - t0:6.1f}s] graph: {len(graph['nodes']):,} eligible instances, {len(eps):,} root episodes, {len(seeds):,} seed groups from {pa.height:,} occurrences")
    names = policies or list(cfg["policies"])
    runs = {}
    for n in names:
        runs[n] = run_policy(n, cfg["policies"][n], budgets, eps, graph, ev, seeds, selected, anchor_info)
        log(f"[{time.time() - t0:6.1f}s] {n}: {len(runs[n]['occ']):,} occurrences, {len(runs[n]['pats']):,} patterns ({runs[n]['seconds']}s)")
    if not write:
        return {"runs": runs, "summary": {n: summarize(runs[n], pa) for n in names}}
    out_dir.mkdir(parents=True, exist_ok=True)
    from semgen2.motifs import audit
    tabs = tables(runs, anchor_info, graph, ev)
    final = next((n for n in names if cfg["policies"][n].get("final")), names[-1])
    tabs["review_sample"] = audit.review_sample(tabs["motifs"], tabs["motif_occurrences"], final)
    corr = None
    if baseline is not None:
        from semgen2.motifs import correction
        corr = correction.run_all(baseline, tabs, runs, eps, graph, g, ev, stage5f, anchor_info, pa, cfg)
        tabs["review_sample"] = corr.pop("review_sample")
        tabs.update(corr.pop("tables"))
    for k, df in tabs.items():
        df.write_parquet(out_dir / f"{k}.parquet")
    after = {str(p): _sha(p) for p in watched}
    rus = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    report = {"run": {"stage": STAGE6_VERSION, "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seconds": round(time.time() - t0, 1),
                      "peak_rss_mb": round(rus / (1024 * 1024 if rus > 10**8 else 1024), 1), "budgets": budgets, "config_sha256": shas,
                      "policy_seconds": {n: runs[n]["seconds"] for n in names}},
              "inputs": {"files": len(before), "unchanged": before == after, "sha256": before},
              "reconciliation": reconcile(pa, graph, eps, ev, cand),
              "graph": {"eligible_instances": len(graph["nodes"]), "root_episodes_with_instances": len(eps), "seed_groups": len(seeds),
                        "cross_episode_request_refs_excluded": len(graph["cross_episode_request_refs"])},
              "summary": {n: summarize(runs[n], pa) for n in names},
              "increment_6_1": {"audit": audit.audit_61(eps, graph, pa, stage5f, budgets), "examples": audit.examples_61(eps, pa, graph["nodes"], anchor_info)},
              "increment_6_2_decision_examples": {n: audit.decision_examples(tabs["motif_evidence"], n) for n in names if n != "A_context_only"},
              "increment_6_3_traces": audit.expansion_traces(tabs["motif_evidence"], tabs["motif_seeds"], final, anchor_info),
              "final_config": final}
    if corr is not None:
        report["stage6_1"] = corr
    report["checks"] = checks(runs, tabs, graph, eps, g, before, after, cfg) + (corr["checks"] if corr else [])
    report["all_checks_pass"] = all(c["pass"] for c in report["checks"])
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    (out_dir / "motif_config.json").write_text(json.dumps(cfg, indent=2))
    log(f"done in {report['run']['seconds']}s; checks {sum(c['pass'] for c in report['checks'])}/{len(report['checks'])}")
    return report


def tables(runs: dict, anchor_info: dict, graph: dict, ev: Evidence) -> dict:
    pats, pconf = {}, defaultdict(set)
    for n, r in runs.items():
        for pid, v in r["pats"].items():
            pats.setdefault(pid, v)
        for o in r["occ"].values():
            pconf[o["pattern_id"]].add(n)
    mrows, nrows, erows = [], [], []
    for pid, (code, nds, eds, seq) in sorted(pats.items()):
        labs, cedges = json.loads(code)
        clin = [l for l in labs if l != "Encounter"]
        mrows.append({"pattern_id": pid, "canonical_code": code, "n_nodes": len(labs), "n_clinical_roles": len(clin), "n_connectors": len(labs) - len(clin),
                      "n_edges": len(cedges), "clinical_roles": clin, "role_labels": [anchor_info.get(l, {}).get("label") for l in clin],
                      "structural_signature": ";".join(f"{labs[s].split('|')[0]}-{p}->{labs[d].split('|')[0]}" for s, p, d in cedges),
                      "configs": sorted(pconf[pid]), "stage": STAGE6_VERSION})
        for i, l in enumerate(labs):
            nrows.append({"pattern_id": pid, "node_index": i, "label": l, "node_kind": "connector" if l == "Encounter" else "clinical",
                          "resource_type": l.split("|")[0], "clinical_role": l.split("|")[1] if "|" in l else None,
                          "display": anchor_info.get(l, {}).get("label"), "clinical_information_weight": 0.0 if l == "Encounter" else 1.0,
                          "assertion_semantics": "not recorded (no Condition.verificationStatus in source)" if l.startswith("Condition") else None})
        for s, p, d in cedges:
            erows.append({"pattern_id": pid, "source_index": s, "predicate": p, "target_index": d, "source_label": labs[s], "target_label": labs[d]})
    orows, brows = [], []
    for n, r in runs.items():
        for o in r["occ"].values():
            oid = "O" + hashlib.sha256(f"{n}|{o['pattern_id']}|{'|'.join(o['bindings'])}".encode()).hexdigest()[:16]
            orows.append({"occurrence_id": oid, **{k: v for k, v in o.items() if k not in ("alternative_bindings", "member_basis", "member_source")},
                          "n_seed_discoveries": len(o["seed_keys"]), "alternative_bindings_json": json.dumps(o["alternative_bindings"]),
                          "member_basis_json": json.dumps(o["member_basis"]), "member_source_json": json.dumps(o["member_source"]),
                          "seed_occurrence_ids": [x for lst in o["seed_occurrence_ids"] for x in lst]})
            for i, b in enumerate(o["bindings"]):
                nd = graph["nodes"].get(b)
                brows.append({"occurrence_id": oid, "config": n, "node_index": i, "bound_node": b, "patient_id": o["patient_id"],
                              "resource_type": nd["rtype"] if nd else "Encounter", "resource_id": nd["rid"] if nd else b.split("/", 1)[1],
                              "role": nd["role"] if nd else "Encounter", "encounter_id": nd["enc"] if nd else b.split("/", 1)[1],
                              "root_episode_id": o["root_episode_id"], "event_time_utc": nd["time"] if nd else None, "status": nd["status"] if nd else None})
    dec = pl.DataFrame([d for r in runs.values() for d in r["dec"]], infer_schema_length=None)
    seeds = pl.DataFrame([s for r in runs.values() for s in r["seeds"]], infer_schema_length=None)
    occ = pl.DataFrame(orows, infer_schema_length=None)
    return {"motifs": pl.DataFrame(mrows, infer_schema_length=None), "motif_nodes": pl.DataFrame(nrows), "motif_edges": pl.DataFrame(erows),
            "motif_occurrences": occ, "motif_occurrence_bindings": pl.DataFrame(brows, infer_schema_length=None), "motif_evidence": dec, "motif_seeds": seeds}


def summarize(r: dict, pa: pl.DataFrame) -> dict:
    occ = list(r["occ"].values())
    multi = [o for o in occ if o["n_roles"] >= 2]
    pats_multi = {o["pattern_id"] for o in multi}
    cats = defaultdict(int)
    for s in r["seeds"]:
        cats[s["category"]] += 1
    pts = {o["patient_id"] for o in multi}
    kg_p = {o["patient_id"] for o in multi if "kg" in o["extension_bases"]}
    doc_p = {o["patient_id"] for o in multi if "documented_reference" in o["extension_bases"]}
    rej = defaultdict(int)
    for d in r["dec"]:
        if d["decision"] == "rejected":
            rej[(d.get("reason") or "").split(";")[0]] += 1
    dist = lambda xs: {"n": len(xs), "min": min(xs), "median": sorted(xs)[len(xs) // 2], "max": max(xs), "mean": round(sum(xs) / len(xs), 3)} if xs else None
    uniq = {o["pattern_id"]: o for o in multi}
    return {"seed_groups": len(r["seeds"]), "seed_categories": dict(sorted(cats.items())), "occurrences": len(occ), "multi_role_occurrences": len(multi),
            "singleton_occurrences": len(occ) - len(multi), "distinct_patterns": len(r["pats"]), "distinct_multi_role_patterns": len(pats_multi),
            "patients_with_expanded_motif": len(pts), "patients_with_kg_supported_motif": len(kg_p), "patients_with_documented_reference_motif": len(doc_p),
            "patients_without_expanded_motif": len(set(pa["patient_id"]) - pts),
            "roles_per_motif_occurrence": dist([o["n_roles"] for o in multi]), "roles_per_pattern": dist([o["n_roles"] for o in uniq.values()]),
            "connectors_per_motif_occurrence": dist([o["connectors"] for o in multi]),
            "multi_anchor_occurrences": sum(1 for o in multi if o["n_anchor_roles"] >= 2),
            "single_anchor_occurrences": sum(1 for o in multi if o["n_anchor_roles"] < 2),
            "group_kind": {k: sum(1 for o in multi if o["group_kind"] == k) for k in ("subpattern_2role", "greedy_maximal")},
            "extension_basis_occurrences": {b: sum(1 for o in multi if b in o["extension_bases"]) for b in ("kg", "documented_reference", "empirical", "context")},
            "admitted_family_occurrences": {f: sum(1 for o in multi if f in o["admitted_families"]) for f in ("therapeutic_indication", "off_label_use", "disease_manifestation")},
            "group_coverage": dist([round(o["group_evidence_coverage"], 3) for o in multi if o["group_evidence_coverage"] is not None]),
            "group_admitted_fraction_all_eligible": dist([round(o["group_admitted_fraction_all_eligible"], 3) for o in multi if o["group_admitted_fraction_all_eligible"] is not None]),
            "rejected_candidates_by_reason": dict(sorted(rej.items(), key=lambda x: -x[1])),
            "duplicate_discoveries": sum(len(o["seed_keys"]) - 1 for o in occ), "occurrences_found_from_several_seeds": sum(1 for o in occ if len(o["seed_keys"]) > 1),
            "overlapping_member_instances": _overlap(multi),
            "budget": {"truncated_seeds": sum(1 for s in r["seeds"] if s.get("truncated")), "stop_reasons": dict(sorted(defaultdict(int, {k: sum(1 for s in r["seeds"] if s["stop"] == k)
                       for k in {s["stop"] for s in r["seeds"]}}).items()))},
            "seconds": r["seconds"]}


def _overlap(multi):
    c = defaultdict(set)
    for o in multi:
        for b in o["bindings"]:
            if not b.startswith("Encounter/"):
                c[b].add(o["pattern_id"] + "|" + "|".join(o["bindings"]))
    return {"instances_in_several_occurrences": sum(1 for v in c.values() if len(v) > 1), "max_occurrences_per_instance": max((len(v) for v in c.values()), default=0)}


def reconcile(pa, graph, eps, ev, cand) -> dict:
    st = pa.group_by("occurrence_evidence_status").len().sort("occurrence_evidence_status")
    return {"selected_anchor_identities": int(cand.filter(pl.col("selected")).height), "selected_occurrences": pa.height,
            "occurrence_status": dict(st.iter_rows()), "patients": int(pa["patient_id"].n_unique()),
            "patients_with_supported_occurrence": int(pa.filter(pl.col("occurrence_evidence_status").str.starts_with("contextually"))["patient_id"].n_unique()),
            "qualifying_kg_pairs": sum(1 for v in ev.p.values() if v[1] is not None and v[1] >= ev.tau),
            "supported_empirical_concept_pairs": sum(1 for v in ev.e.values() if v[0] == "supported"),
            "occurrences_bound_to_recorded_instance": int(pa.filter(pl.col("concept_instance_id").is_in(list(graph["nodes"]))).height)}


def checks(runs, tabs, graph, eps, g, before, after, cfg) -> list[dict]:
    out = []

    def add(n, ok, d=None):
        out.append({"check": n, "pass": bool(ok), "detail": d})
    add("frozen_inputs_unchanged", before == after, f"{len(before)} files")
    refs = g["refs"]
    allowed = {tuple(x) for x in cfg["structural_edges"]["value"]}
    rset = set(zip(refs["source_type"] + "/" + refs["source_id"], refs["path"], refs["target_type"] + "/" + refs["target_id"]))
    nodes = graph["nodes"]
    bad_edge, bad_dir, bad_conn, bad_owner, bad_ep, kg_nodes = 0, 0, 0, 0, 0, 0
    for n, r in runs.items():
        for (pid_, bind), o in r["occ"].items():
            code, nds, eds, seq = r["pats"][pid_]
            labs, cedges = json.loads(code)
            b = list(bind)
            for s, p, d in cedges:
                src, dst = b[s], b[d]
                st, dt = src.split("/")[0], dst.split("/")[0]
                if (src, p, dst) not in rset or (st, p, dt) not in allowed:
                    bad_edge += 1
            # connectivity (undirected)
            adj = defaultdict(set)
            for s, _, d in cedges:
                adj[s].add(d)
                adj[d].add(s)
            seen, stack = {0}, [0]
            while stack:
                x = stack.pop()
                for y in adj[x] - seen:
                    seen.add(y)
                    stack.append(y)
            if len(seen) != len(b):
                bad_conn += 1
            for x in b:
                if x.startswith("Encounter/"):
                    continue
                nd = nodes.get(x)
                if nd is None:
                    kg_nodes += 1
                    continue
                if nd["patient"] != o["patient_id"]:
                    bad_owner += 1
                if o["root_episode_id"] is not None and nd["root"] != o["root_episode_id"]:
                    bad_ep += 1
    enc_root = dict(zip(g["enc"]["encounter_id"], g["enc"]["root_id"]))
    enc_pat = dict(zip(g["enc"]["encounter_id"], g["enc"]["patient_id"]))
    bad_enc = 0
    for n, r in runs.items():
        for (pid_, bind), o in r["occ"].items():
            for x in bind:
                if x.startswith("Encounter/"):
                    e = x.split("/", 1)[1]
                    if enc_pat.get(e) != o["patient_id"] or (o["root_episode_id"] and enc_root.get(e) != o["root_episode_id"]):
                        bad_enc += 1
    add("edges_are_recorded_allow_listed_references_in_original_direction", bad_edge == 0, bad_edge)
    add("multi_node_motifs_connected_ignoring_direction", bad_conn == 0, bad_conn)
    add("every_clinical_node_is_a_recorded_instance (no KG/KBTA node)", kg_nodes == 0, kg_nodes)
    add("resource_ownership_correct", bad_owner == 0, bad_owner)
    add("no_cross_episode_aggregation", bad_ep == 0 and bad_enc == 0, {"clinical": bad_ep, "encounters": bad_enc})
    add("no_patient_hub_edges", tabs["motif_edges"].filter(pl.col("predicate") == "subject").height == 0)
    occ = tabs["motif_occurrences"]
    add("bindings_injective", all(len(set(b)) == len(b) for b in occ["bindings"]))
    bad_canon = 0
    for r in runs.values():
        for pid_, (code, nds, eds, seq) in r["pats"].items():
            ren = {n: f"x{i}" for i, (n, _, _) in enumerate(reversed(nds))}
            c2, _ = canonical([(ren[n], l, t) for n, l, t in reversed(nds)], [(ren[a], p, ren[b]) for a, p, b in reversed(eds)])
            bad_canon += c2 != code or pattern_id(c2) != pid_
    add("canonical_code_invariant_to_node_order_and_ids (seed/resource-id independent)", bad_canon == 0, bad_canon)
    add("occurrences_found_from_several_seeds_deduplicated", occ.select(pl.struct("config", "pattern_id", "bindings").is_unique().all()).item())
    m = tabs["motifs"]
    add("canonical_codes_unique_per_pattern", m["canonical_code"].n_unique() == m.height)
    prim = occ.filter(pl.col("config").is_in(["B_single_anchor_kg", "C_multi_anchor_group", "D_multi_anchor_group_documented"]))
    add("no_empirical_only_member_in_primary_configs", prim.filter(pl.col("extension_bases").list.contains("empirical")).height == 0)
    add("exploratory_only_contains_empirical", occ.filter(pl.col("config") == "E_exploratory_empirical").select(pl.col("extension_bases").list.contains("empirical").all()).item() in (True, None))
    add("no_context_only_admission_outside_A", occ.filter(pl.col("config") != "A_context_only").filter(pl.col("extension_bases").list.contains("context")).height == 0)
    dec = tabs["motif_evidence"]
    acc = dec.filter((pl.col("decision") == "accepted") & pl.col("config").is_in(["B_single_anchor_kg", "C_multi_anchor_group", "D_multi_anchor_group_documented"]))
    add("accepted_kg_members_have_admitted_pair_with_anchor", acc.filter(pl.col("basis") == "kg")["pairs_admitted"].min() >= 1 if acc.filter(pl.col("basis") == "kg").height else True)
    add("coverage_null_iff_no_eligible_pair", dec.filter(pl.col("decision").is_in(["accepted", "rejected"])).select(
        (pl.col("evidence_coverage").is_null() == (pl.col("pairs_eligible") == 0)).all()).item())
    # request edges between bound MA and its recorded MR are always preserved (all configurations)
    miss_req = 0
    for n, r in runs.items():
        for (pid_, bind), o in r["occ"].items():
            labs, cedges = json.loads(r["pats"][pid_][0])
            b = list(bind)
            have = {(b[x], b[y]) for x, p_, y in cedges if p_ == "request"}
            ep = eps.get((o["patient_id"], o["root_episode_id"]))
            for x in b:
                t = ep.req_of.get(x) if ep else None
                if t in b and (x, t) not in have:
                    miss_req += 1
    add("recorded_request_edges_between_bound_members_preserved", miss_req == 0, miss_req)
    if "F_corrected_clinical" in runs:
        fo = list(runs["F_corrected_clinical"]["occ"].values())
        add("F: zero members admitted by documented reference, context or empirical evidence",
            all(set(o["member_basis"].values()) <= {"seed", "kg"} for o in fo))
        ev_ = runs["F_corrected_clinical"]["ev"]
        bad_mc = 0
        for o in fo:
            cs = [r_ for r_ in o["roles"] if r_.startswith("Condition|")]
            if len(cs) >= 2:
                seen, stack = {cs[0]}, [cs[0]]
                while stack:
                    x = stack.pop()
                    for y in cs:
                        if y not in seen and ev_.pair(x, y)["class"] == "admitted":
                            seen.add(y)
                            stack.append(y)
                bad_mc += len(seen) != len(cs)
        add("F: zero unsupported multi-condition extensions (condition roles connected by admitted condition-condition evidence)", bad_mc == 0, bad_mc)
        add("F: effective (evidence-unit) counts never exceed raw role-pair counts",
            all(o["units_admitted"] <= o["pairs_admitted"] and o["units_eligible"] <= o["pairs_eligible"] and o["units_evaluated"] <= o["pairs_evaluated"] for o in fo))
    if "F_workflow_supplement" in runs:
        add("F_workflow_supplement: only order-administration members, category medication_workflow",
            all(set(o["member_basis"].values()) <= {"seed", "documented_reference"} and o["category"] == "medication_workflow"
                for o in runs["F_workflow_supplement"]["occ"].values()))
    for n in ("B_single_anchor_kg", "C_multi_anchor_group"):
        if n in runs:
            sd = runs[n]["seeds"]
            sup = [x for x in sd if any(v.startswith("contextually_supported_kg") for v in x["stage5_statuses"])]
            uns = [x for x in sd if all(v.startswith("unresolved") for v in x["stage5_statuses"])]
            add(f"{n}: every Stage 5 KG-supported seed has a KG motif and no unresolved seed does (cross-stage agreement)",
                all(x["category"] == "multi_role" for x in sup) and not any(x["category"] == "multi_role" for x in uns), {"supported": len(sup), "unresolved": len(uns)})
    for n, r in runs.items():
        add(f"{n}: every seed group has an audit row", len(r["seeds"]) == len({s["seed_key"] for s in r["seeds"]}))
    return out
