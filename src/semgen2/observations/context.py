"""Clinical context: the bundle's Encounters, their ``partOf`` hierarchy and each one's root episode.

An episode is the root reached by following ``Encounter.partOf`` inside the same bundle. Nothing is inferred: an
encounter whose parent is not in the bundle is its own root and is flagged; a cycle is flagged and gets no root.
"""
from __future__ import annotations

from dataclasses import dataclass

from semgen2.fhir.bundle import BundleIndex, ref_id


@dataclass(frozen=True)
class EncounterNode:
    encounter_id: str
    part_of_id: str | None
    part_of_status: str            # none | resolved | unresolved (parent not in bundle)
    root_id: str | None            # None only for a cycle
    depth: int | None              # 0 = root
    chain: tuple[str, ...]         # encounter -> ... -> root
    hierarchy_issue: str | None    # parent_unresolved | cycle | None
    identifier_system: str | None
    identifier_value: str | None
    klass: str | None
    status: str | None
    period_start: str | None
    period_end: str | None


def resolve_encounters(idx: BundleIndex) -> dict[str, EncounterNode]:
    raw: dict[str, dict] = {r["id"]: r for r in idx.by_type.get("Encounter", [])}
    parent: dict[str, tuple[str | None, str]] = {}
    for eid, r in raw.items():
        ref = (r.get("partOf") or {}).get("reference")
        if not ref:
            parent[eid] = (None, "none")
            continue
        key, target = idx.resolve(ref)
        if target is not None and target.get("resourceType") == "Encounter":
            parent[eid] = (target["id"], "resolved")
        else:
            parent[eid] = (ref_id(key), "unresolved")
    nodes: dict[str, EncounterNode] = {}
    for eid, r in raw.items():
        chain = [eid]
        issue = None
        cur = eid
        while True:
            pid, status = parent[cur]
            if status == "none":
                break
            if status == "unresolved":
                issue = issue or "parent_unresolved"
                break
            if pid in chain:
                issue = "cycle"
                break
            chain.append(pid)
            cur = pid
        ident = (r.get("identifier") or [{}])[0]
        klass = r.get("class")
        klass_code = klass.get("code") if isinstance(klass, dict) else None
        period = r.get("period") or {}
        pid, status = parent[eid]
        nodes[eid] = EncounterNode(
            encounter_id=eid, part_of_id=pid, part_of_status=status,
            root_id=None if issue == "cycle" else chain[-1],
            depth=None if issue == "cycle" else len(chain) - 1,
            chain=tuple(chain), hierarchy_issue=issue,
            identifier_system=ident.get("system"), identifier_value=ident.get("value"),
            klass=klass_code, status=r.get("status"),
            period_start=period.get("start"), period_end=period.get("end"))
    return nodes
