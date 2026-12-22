"""Terminology reconciliation: what a recorded code is, and how it relates to an OptimusKG node.

Nothing here is patient evidence: a ``Resolution`` states which sources say what about a fact's code. Rules:

- **Record codes** are the raw FHIR codings (ICD-9-CM, ICD-10-CM, ICD-10-PCS, SNOMED CT). Coded-overlay codes (HDS
  readings) never replace them: an HDS SNOMED CT code is usable only when it shares a UMLS concept with a record code
  (relation ``equivalent``), and an HDS KG identifier (``stage1-id``) is a *proposal* that needs independent support.
- **Mapping relation** of a proposed node ``n`` (first that applies):

  =================  ==========================================================================================
  ``conflict``       the KG's own source-ontology xrefs name another node for a record code, and none name ``n``
  ``ambiguous``      the xrefs name ``n`` and other nodes; or UMLS relates the codes in both directions
  ``exact``          the xrefs of ``n`` name a record code (code identity asserted by ``n``'s source ontology)
  ``equivalent``     a record code and ``n`` share a UMLS concept (UMLS synonymy; never called exact)
  ``kg_broader``     UMLS: ``n``'s concept is a parent / broader concept of the record code (``PAR``/``RB`` only)
  ``kg_narrower``    UMLS: ``n``'s concept is a child / narrower concept (``CHD``/``RN`` only)
  ``related``        UMLS relates them with no direction (``RO``, ``RQ``, ``SY``, ...)
  ``uncorroborated`` nothing independent of the proposal
  =================  ==========================================================================================

  ``exact`` and ``equivalent`` are accepted (each labelled): only an identity identifies a recorded concept with a
  node. A ``kg_broader`` node is kept on the resolution as metadata (``kg_id``) but is not accepted: nothing known
  about a broader node is read as knowledge about the recorded concept. A KG xref alone or the HDS proposal alone
  is never enough. An ``exact`` acceptance whose record concept belongs to another disease node is refused
  (``conflict``: MONDO cross-references ICD "unspecified" codes from narrower diseases).
- **Independent disease resolution** (when the HDS reading does not resolve a disease): the record codes name exactly
  one UMLS concept, exactly one disease-typed KG node states it (``equivalent``; ``exact`` when a KG xref names the same
  node), and no KG xref of a record code names another disease node (else ``conflict``). Ambiguous record concepts are
  never combined: the recorded code stays the anchor. A ``kg_broader`` node is not accepted (see above).
- **HDS SNOMED CT codes** (``assess_codes``): the record's codes keep the identity of a Condition or Procedure; each
  code HDS added gets its relation to them and an eligibility for reasoning.

  ==================== ===================================================================== =============
  relation             evidence                                                              eligibility
  ==================== ===================================================================== =============
  equivalent           one unambiguous UMLS concept names the record code and the HDS code   reasoning
  equivalent_by_xref   the accepted disease node of the record cross-references the HDS code reasoning
  equivalent_by_term   the code's fully specified name is the record's own wording           reasoning
  broader              UMLS's SNOMED CT for the record concept is a descendant of the code   broader only
  narrower             ... is an ancestor of the code                                        exploratory
  unconfirmed          UMLS lists no SNOMED CT code for the record concept (no verification) exploratory
  conflicting          UMLS lists codes for the record concept, none hierarchically related  excluded
  status_mismatch      a history / status / external-cause record code read as a condition   excluded
  inactive             the code is not an active concept of the loaded release               excluded
  not_assessed         no UMLS index or SNOMED CT release                                    exploratory
  ==================== ===================================================================== =============

  Only ``reasoning`` codes are the Condition's SNOMED CT identity. A ``broader only`` code says the recorded disease
  is a kind of that concept (and of its ancestors) and nothing else: never equivalence, never its definitions. Two
  diagnoses are never the same because HDS gave them one code. Medication substances are resolved as before
  (``resolve_ingredients``).
- **Condition class** from the record's own codes: UMLS semantic types of the record codes (Semantic Network
  ``isa``) and SNOMED CT semantic tags (raw SNOMED codes, or ``equivalent`` HDS SNOMED codes); roots and tags are
  declared in ``resources/motif_policy.json``.
- **Disease typing** of a KG node: MONDO / Orphanet identity, a UMLS disorder type, an Open Targets therapeutic area
  that denotes a disease; negative: an OBA attribute node, a node that is not in the disease file, or UMLS types that
  are all non-disorder. Positive and negative evidence together is ``type_conflict``.
"""
from __future__ import annotations

import hashlib
import json
import re
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

from semgen.ingestion.fhir import AddedCoding, Fact
from semgen.knowledge.optimuskg import OptimusKG
from semgen.model import _Frozen
from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.snomed import Hierarchy
from semgen.terminology.umls import UmlsIndex

SAB = {"http://hl7.org/fhir/sid/icd-9-cm": "ICD9CM", "http://hl7.org/fhir/sid/icd-10-cm": "ICD10CM",
       "http://snomed.info/sct": "SNOMEDCT_US", "http://www.cms.gov/Medicare/Coding/ICD10": "ICD10PCS"}
SNOMED = "http://snomed.info/sct"
Eligibility = Literal["reasoning", "broader_only", "exploratory", "excluded"]
ELIGIBILITY: dict[str, Eligibility] = {"original": "reasoning", "equivalent": "reasoning", "equivalent_by_xref": "reasoning",
               "equivalent_by_term": "reasoning", "broader": "broader_only", "narrower": "exploratory",
               "unconfirmed": "exploratory", "not_assessed": "exploratory", "conflicting": "excluded",
               "status_mismatch": "excluded", "inactive": "excluded"}
HPO_SYSTEM = "http://purl.obolibrary.org/obo/hp.owl"
ACCEPTED = frozenset({"exact", "equivalent"})
Relation = Literal["exact", "equivalent", "kg_broader", "kg_narrower", "related", "ambiguous", "conflict",
                   "uncorroborated", "no_kg_proposal", "several_kg_proposals", "modification_of_base"]
ConditionClass = Literal["disease", "symptom", "finding", "situation", "other", "unclassified"]
DiseaseType = Literal["disease", "not_disease", "type_conflict", "type_unresolved"]


class MotifPolicy(_Frozen):
    """The declared policy file (``resources/motif_policy.json`` by default) and its sha256."""

    data: dict[str, Any]
    sha256: str

    @property
    def version(self) -> str:
        return str(self.data["version"])

    def section(self, name: str) -> dict[str, Any]:
        return self.data[name]


def load_policy(path: str | Path | None = None) -> MotifPolicy:
    raw = (Path(path).read_bytes() if path is not None
           else files("semgen").joinpath("resources", "motif_policy.json").read_bytes())
    return MotifPolicy(data=json.loads(raw), sha256=hashlib.sha256(raw).hexdigest())


class Resolution(_Frozen):
    fact_id: str
    target: Literal["disease", "phenotype", "drug"]
    code: str | None = None                # the coded concept resolved (finding / ingredient), when not the fact's
    kg_id: str | None = None
    relation: Relation
    accepted: bool
    base_code: str | None = None           # ingredient: the base substance whose evidence may be used (salt / ester)
    disease_type: DiseaseType | None = None
    evidence: tuple[str, ...] = ()
    reason: str = ""


class CodeAssessment(_Frozen):
    """One HDS-added SNOMED CT code of one fact, compared with the record's own codes."""

    code: str
    relation: str                          # see the module table
    eligibility: Eligibility
    evidence: tuple[str, ...] = ()
    rule: str | None = None                # the HDS mapping rule, verbatim
    stage1_ids: tuple[str, ...] = ()


def _term(text: str | None) -> str:
    """A name compared exactly: lower case, punctuation and the SNOMED CT semantic tag aside."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", re.sub(r"\s*\([a-z/ ]+\)\s*$", "", (text or "").lower())).split())


class ClassifiedCondition(_Frozen):
    fact_id: str
    condition_class: ConditionClass
    evidence: tuple[str, ...] = ()


class Terminology:
    """Reconciliation over one OptimusKG release, one UMLS index and (optionally) one SNOMED CT release."""

    def __init__(self, policy: MotifPolicy, kg: OptimusKG | None, umls: UmlsIndex | None,
                 hierarchy: Hierarchy | None = None, concept_model: ConceptModel | None = None) -> None:
        self.policy, self.kg, self.umls, self.h, self.cm = policy, kg, umls, hierarchy, concept_model
        self._modifications: dict[str, set[str]] | None = None   # base substance -> its modifications
        self._base: dict[str, tuple[str | None, str | None, str]] = {}
        self._assessed: dict[tuple, tuple[CodeAssessment, ...]] = {}     # a fact's codings -> assessment of its HDS codes
        cc = policy.section("condition_classes")
        self._disease_roots = frozenset(cc["disease_tui_roots"])
        self._symptom, self._finding = frozenset(cc["symptom_tuis"]), frozenset(cc["finding_tuis"])
        self._tags = {"disease": set(cc["disease_tags"]), "finding": set(cc["finding_tags"]),
                      "situation": set(cc["situation_tags"])}

    # --- labels ------------------------------------------------------------------------------------------------
    def name(self, concept: str | None) -> str | None:
        """A readable name for a KG id or a SNOMED CT code (the KG node name, else the FSN), or None."""
        if not concept:
            return None
        node = self.kg.node(concept) if self.kg is not None else None
        if node is not None and node.name:
            return node.name
        return self.h.fsn(concept) if self.h is not None else None

    def fact_label(self, f: Fact) -> str:
        """A readable label for a recorded fact: the record's own display or text, else the name of its code."""
        for c in f.raw_codings:
            if c.display:
                return c.display
        if f.text:
            return f.text
        for c in f.raw_codings:
            if (n := self.name(c.code)) is not None:
                return n
        return next((f"{c.system.rsplit('/', 1)[-1]}|{c.code}" for c in f.raw_codings), f.fact_id)

    # --- record codes ------------------------------------------------------------------------------------------
    @staticmethod
    def record_codes(f: Fact) -> tuple[tuple[str, str], ...]:
        return tuple(sorted({(SAB[c.system], c.code) for c in f.raw_codings if c.system in SAB}))

    def cuis(self, codes: tuple[tuple[str, str], ...]) -> frozenset[str]:
        """Every concept the codes' preferred atoms name (for semantic types; never combined into one concept)."""
        if self.umls is None:
            return frozenset()
        return frozenset(c for sab, code in codes for c in self.umls.cuis(sab, code))

    def concept(self, codes: tuple[tuple[str, str], ...]) -> str | None:
        """The one UMLS concept the record codes name, or None when they name none or more than one (ambiguous:
        the relations of alternative candidate concepts are never combined)."""
        cuis = self.cuis(codes)
        return next(iter(cuis)) if len(cuis) == 1 else None

    def assess_codes(self, f: Fact) -> tuple[CodeAssessment, ...]:
        """Every SNOMED CT code HDS added to a Condition or Procedure, with its relation to the record's own codes."""
        key = (f.fact_id, f.raw_codings, f.added)
        if key not in self._assessed:
            recorded = {c.code for c in f.raw_codings if c.system == SNOMED}
            out = {}
            for a in f.added:
                if a.system == SNOMED and a.code not in out:
                    relation, evidence = ("original", ()) if a.code in recorded else self._relate(f, a.code)
                    out[a.code] = CodeAssessment(code=a.code, relation=relation, eligibility=ELIGIBILITY[relation],
                                                 evidence=evidence, rule=a.rule, stage1_ids=a.stage1_ids)
            self._assessed[key] = tuple(v for _, v in sorted(out.items()))
        return self._assessed[key]

    def status_record(self, f: Fact) -> str | None:
        """The record's history / status / external-cause code, if it has one."""
        return self._status_record(f)

    def _status_record(self, f: Fact) -> str | None:
        """The record's history / status / external-cause code, if it has one (the classification's own chapters)."""
        prefixes = self.policy.section("hds_mapping")["status_code_prefixes"]
        return next((f"{sab} {code}" for sab, code in self.record_codes(f)
                     if code[:1] in prefixes.get(sab, ())), None)

    def _relate(self, f: Fact, code: str) -> tuple[str, tuple[str, ...]]:
        h = self.h
        if self.umls is None or h is None:
            return "not_assessed", ()
        if not h.is_active(code):
            return "inactive", (f"{code} is not an active concept of the loaded SNOMED CT release",)
        record = self.record_codes(f)
        one = self.concept(record)
        if one is not None and self.concept((("SNOMEDCT_US", code),)) == one:
            return "equivalent", (f"umls_concept:{one}",)
        tag = h.semantic_tag(code)
        if (status := self._status_record(f)) and tag not in self.policy.section("hds_mapping")["status_tags"]:
            return "status_mismatch", (f"record code {status} states a history or status; {code} is a {tag}",)
        if self.kg is not None and f.kind == "condition":
            res = self.resolve_condition(f, "disease")
            if res.accepted and res.kg_id and res.relation in ("exact", "equivalent") and \
                    res.kg_id in self.kg.nodes_by_xref("SNOMEDCT_US", code):
                return "equivalent_by_xref", (f"{res.kg_id} ({res.relation} for the record) cross-references {code}",)
        wording = {_term(c.display) for c in f.raw_codings if c.display} - {""}
        if _term(h.fsn(code)) in wording:
            return "equivalent_by_term", (f"the fully specified name of {code} is the record's wording",)
        listed = sorted({s for c in self.cuis(record) for s in self.umls.snomed_codes(c) if h.is_active(s)})
        if not listed:
            return "unconfirmed", ("UMLS lists no SNOMED CT code for the record concept",)
        if code in listed:
            return "unconfirmed", (f"UMLS lists {code} for one of several concepts of the record codes",)
        if any(code in h.ancestors(s) for s in listed):
            return "broader", tuple(f"umls_snomed:{s}" for s in listed[:3])
        if any(s in h.ancestors(code) for s in listed):
            return "narrower", tuple(f"umls_snomed:{s}" for s in listed[:3])
        return "conflicting", tuple(f"umls_snomed:{s}" for s in listed[:3])

    def snomed_codes(self, f: Fact) -> tuple[tuple[str, str], ...]:
        """(SNOMED CT code, relation to the record) that stand for the fact in reasoning: the record's own SNOMED CT
        codes (``exact``) and the HDS codes verified equivalent to the record (``equivalent``)."""
        out = {(c.code, "exact") for c in f.raw_codings if c.system == SNOMED}
        own = {c for c, _ in out}
        out |= {(a.code, "equivalent") for a in self.assess_codes(f) if a.eligibility == "reasoning" and a.code not in own}
        return tuple(sorted(out))

    def broader_codes(self, f: Fact) -> tuple[str, ...]:
        """HDS codes verified to be broader than the record's diagnosis: the diagnosis is a kind of them."""
        return tuple(a.code for a in self.assess_codes(f) if a.eligibility == "broader_only")

    def classify(self, f: Fact) -> ClassifiedCondition:
        codes = self.record_codes(f)
        tuis = sorted({t for c in self.cuis(codes) for t in (self.umls.tuis(c) if self.umls else ())})
        tags = sorted({t for code, _ in self.snomed_codes(f) if self.h is not None
                       for t in [self.h.semantic_tag(code)] if t})
        ev = tuple([f"tui:{t}" for t in tuis] + [f"tag:{t}" for t in tags])
        is_dis = any(self.umls is not None and self.umls.tui_ancestors_or_self(t) & self._disease_roots for t in tuis)
        if is_dis or set(tags) & self._tags["disease"]:
            cls: ConditionClass = "disease"
        elif set(tuis) & self._symptom:
            cls = "symptom"
        elif set(tags) & self._tags["finding"] or (set(tuis) & self._finding and not tags):
            cls = "finding"
        elif set(tags) & self._tags["situation"]:
            cls = "situation"
        else:
            cls = "other" if (tuis or tags) else "unclassified"
        return ClassifiedCondition(fact_id=f.fact_id, condition_class=cls, evidence=ev)

    # --- mapping relation ----------------------------------------------------------------------------------------
    def _node_cuis(self, n: str) -> frozenset[str]:
        assert self.kg is not None
        node = self.kg.node(n)
        out = set(node.umls_cuis) if node else set()
        if self.umls is not None and n.startswith("HP_"):
            out |= self.umls.cuis("HPO", n.replace("_", ":"))
        return frozenset(out)

    def _relation(self, n: str, codes: tuple[tuple[str, str], ...], kind: str) -> tuple[Relation, list[str]]:
        assert self.kg is not None
        ev: list[str] = []
        xref: set[str] = set()
        for sab, code in codes:
            if sab in ("SNOMEDCT_US", "ICD9CM", "ICD10CM"):
                hit = self.kg.nodes_by_xref(sab, code)
                # only nodes of the compared kind can contradict a mapping: a phenotype node that shares a disease
                # code is not a competing disease (and vice versa)
                xref |= {x for x in hit if (hn := self.kg.node(x)) is not None and kind in hn.kinds}
                ev += [f"kg_xref:{sab}:{code}->{h}" for h in sorted(hit)]
        if xref and n not in xref:
            return "conflict", ev
        if n in xref:
            return ("ambiguous" if xref - {n} else "exact"), ev
        if self.umls is None:
            return "uncorroborated", [*ev, "umls:unavailable"]
        one = self.concept(codes)
        if one is None:
            return ("ambiguous" if self.cuis(codes) else "uncorroborated"), [
                *ev, f"umls_record_concepts:{','.join(sorted(self.cuis(codes))) or 'none'}"]
        rec, node = {one}, self._node_cuis(n)
        if same := sorted(rec & node):
            return "equivalent", [*ev, *(f"umls_same_cui:{c}" for c in same)]
        rels = {r for a in rec for b in node for r in self.umls.relations(a, b)}
        ev += [f"umls_rel:{r}" for r in sorted(rels)]
        up, down = bool(rels & {"PAR", "RB"}), bool(rels & {"CHD", "RN"})
        if up and down:
            return "ambiguous", ev
        if up:
            return "kg_broader", ev
        if down:
            return "kg_narrower", ev
        return ("related" if rels else "uncorroborated"), ev

    def disease_type(self, n: str) -> tuple[DiseaseType, tuple[str, ...]]:
        assert self.kg is not None
        node = self.kg.node(n)
        dt = self.policy.section("disease_typing")
        if node is None or "disease" not in node.kinds:
            return "not_disease", ("not_in_disease_nodes",)
        if n.startswith(tuple(dt["negative_id_prefixes"])):
            return "not_disease", (f"id_prefix:{n.split('_')[0]}",)
        pos = [f"id_prefix:{n.split('_')[0]}"] if n.startswith(tuple(dt["positive_id_prefixes"])) else []
        pos += [f"xref:{x}" for x in node.xrefs if x.startswith(tuple(dt["positive_xref_prefixes"]))][:1]
        areas = sorted(set(node.therapeutic_areas) - set(dt["non_disease_therapeutic_areas"]))
        pos += [f"therapeutic_area:{a}" for a in areas[:1]]
        neg: list[str] = []
        if self.umls is not None:
            tuis = {t for c in node.umls_cuis for t in self.umls.tuis(c)}
            dis = {t for t in tuis if self.umls.tui_ancestors_or_self(t) & self._disease_roots}
            if dis:
                pos.append(f"umls_disorder_tui:{sorted(dis)[0]}")
            elif tuis:
                neg.append(f"umls_non_disorder_tuis:{','.join(sorted(tuis))}")
        if pos and neg:
            return "type_conflict", tuple(pos + neg)
        if pos:
            return "disease", tuple(pos)
        return ("not_disease", tuple(neg)) if neg else ("type_unresolved", ())

    def _proposals(self, added: tuple[AddedCoding, ...], kind: str) -> list[str]:
        assert self.kg is not None
        return sorted({i for a in added for i in a.stage1_ids
                       if (node := self.kg.node(i)) is not None and kind in node.kinds})

    def resolve_condition(self, f: Fact, target: Literal["disease", "phenotype"]) -> Resolution:
        """The KG ``target`` node a Condition resolves to, with its relation and whether it is accepted.

        The HDS reading (``stage1-id``) is assessed first. A disease it does not resolve (no proposal, or a proposal
        not accepted) is resolved independently of it (``_independent_disease``); the HDS outcome is kept as
        evidence. Nothing is accepted on a KG cross-reference alone."""
        base: dict[str, Any] = {"fact_id": f.fact_id, "target": target}
        if self.kg is None:
            return Resolution(**base, relation="no_kg_proposal", accepted=False, reason="no knowledge graph")
        props = self._proposals(f.added, target)
        if not props:
            hds = Resolution(**base, relation="no_kg_proposal", accepted=False, reason=f"no HDS {target} node")
        elif len(props) > 1:
            hds = Resolution(**base, relation="several_kg_proposals", accepted=False, evidence=tuple(props),
                             reason="the HDS reading names several nodes")
        else:
            n = props[0]
            rel, ev = self._relation(n, self.record_codes(f), target)
            ev = [f"hds_stage1:{n}", *ev]
            dtype, tev = self.disease_type(n) if target == "disease" else (None, ())
            ok = rel in ACCEPTED and (target != "disease" or dtype == "disease")
            reason = ("" if ok else f"mapping {rel}" if rel not in ACCEPTED else f"disease type {dtype}")
            hds = Resolution(**base, kg_id=n, relation=rel, accepted=ok, disease_type=dtype,
                             evidence=tuple(ev + list(tev)), reason=reason)
        if target != "disease":
            return hds
        if hds.accepted:
            if (refused := self._contradicted(f, hds)) is None:
                return hds
            return self._independent_disease(f, refused) or refused
        return self._independent_disease(f, hds) or hds

    def _contradicted(self, f: Fact, r: Resolution) -> Resolution | None:
        """An accepted ``exact`` disease (the proposal named by a KG cross-reference of the record code) whose record
        concept is stated by another disease node and not by this one: the cross-reference is broader or related, not
        an identity (MONDO cross-references ICD "unspecified" codes from narrower diseases). Refused as ``conflict``."""
        assert self.kg is not None
        if r.relation != "exact" or r.kg_id is None or self.umls is None:
            return None
        one = self.concept(self.record_codes(f))
        if one is None or one in self._node_cuis(r.kg_id):
            return None
        others = sorted(n for n in self.kg.nodes_by_cui(one) if n != r.kg_id and self.disease_type(n)[0] == "disease")
        if not others:
            return None
        return r.model_copy(update={"relation": "conflict", "accepted": False,
                                    "evidence": (*r.evidence, f"umls_record_concept:{one}",
                                                 *(f"umls_concept_of:{n}" for n in others)),
                                    "reason": "the record's concept belongs to another disease node; the "
                                              "cross-reference is not an identity"})

    def _independent_disease(self, f: Fact, hds: Resolution) -> Resolution | None:
        """A disease node from the record's own codes, independent of the HDS proposal, or None.

        Requires (1) the record codes name exactly one UMLS concept through their preferred atoms (ambiguous CUIs are
        never combined), (2) exactly one OptimusKG node typed ``disease`` states that concept (UMLS synonymy,
        ``equivalent``), and (3) no contradiction. A disease node the KG's own cross-references name for a record code
        that is a **descendant** of the candidate (``DIS-DIS PARENT``) is a narrower association (MONDO files rare
        forms under the general ICD code), not a contradiction; any other node is. When a cross-reference names the
        candidate too, the relation is ``exact``. A cross-reference alone never resolves a disease.

        When the record codes name several concepts (an ICD code and the record's own SNOMED CT code are filed under
        different concepts), the record's own SNOMED CT codes are read alone (``_snomed_concept``): they must name
        exactly one concept, held by exactly one disease node, with the same contradiction check. The relation is
        ``kg_broader`` when UMLS states the node's concept broader (``PAR`` / ``RB``) than any other record concept,
        so the more specific diagnosis keeps its own identity under the node."""
        assert self.kg is not None
        if self.umls is None:
            return None
        codes = self.record_codes(f)
        one = self.concept(codes)
        via_snomed: tuple[str, ...] = ()
        if one is None:
            if (found := self._snomed_concept(f, codes)) is None:
                return None
            one, via_snomed = found
        cands = sorted(n for n in self.kg.nodes_by_cui(one) if self.disease_type(n)[0] == "disease")
        if len(cands) != 1:
            return None
        n = cands[0]
        xref = sorted({x for sab, code in codes if sab in ("SNOMEDCT_US", "ICD9CM", "ICD10CM")
                       for x in self.kg.nodes_by_xref(sab, code) if self.disease_type(x)[0] == "disease"})
        hds_ev = (f"hds:{hds.relation}" + (f":{hds.kg_id}" if hds.kg_id else ""),)
        narrower = [x for x in xref if x != n and n in self.kg.disease_ancestors(x)]
        if contradicting := [x for x in xref if x != n and x not in narrower]:
            return Resolution(fact_id=f.fact_id, target="disease", kg_id=n, relation="conflict", accepted=False,
                              disease_type="disease", evidence=(f"umls_same_cui:{one}->{n}",
                                                                *(f"kg_xref->{x}" for x in contradicting), *hds_ev),
                              reason="independent resolution contradicted by KG cross-references")
        _, tev = self.disease_type(n)
        relation: Relation = "exact" if n in xref else "equivalent"
        via: tuple[str, ...] = ()
        if via_snomed:
            others = sorted(self.cuis(codes) - {one})
            up = sorted(c for c in others if self.umls.relations(c, one) & {"PAR", "RB"})
            relation = "kg_broader" if up else relation
            via = (*(f"record_snomed:{c}" for c in via_snomed), *(f"other_record_concept:{c}" for c in others),
                   *(f"umls_rel:PAR/RB:{c}->{one}" for c in up))
        return Resolution(fact_id=f.fact_id, target="disease", kg_id=n, relation=relation,
                          accepted=relation in ACCEPTED, disease_type="disease",
                          reason="" if relation in ACCEPTED else f"mapping {relation}",
                          evidence=("independent_of_hds", f"umls_same_cui:{one}", *via,
                                    *(f"kg_xref->{x}" for x in xref if x == n),
                                    *(f"kg_xref_narrower->{x}" for x in narrower), *hds_ev, *tev))

    def _snomed_concept(self, f: Fact, codes: tuple[tuple[str, str], ...]) -> tuple[str, tuple[str, ...]] | None:
        """The one UMLS concept the record's own SNOMED CT codes name (active codes only), or None. Only codings the
        record itself states are read; an HDS-added code is never used here."""
        assert self.umls is not None
        own = sorted(c for sab, c in codes if sab == "SNOMEDCT_US" and (self.h is None or self.h.is_active(c)))
        cuis = {cui for c in own for cui in self.umls.cuis("SNOMEDCT_US", c)}
        return (next(iter(cuis)), tuple(own)) if own and len(cuis) == 1 else None

    def resolve_finding(self, f: Fact) -> Resolution:
        """The KG phenotype node of a derived finding (an HDS reading of an Observation)."""
        a = f.added[0]
        base: dict[str, Any] = {"fact_id": f.fact_id, "target": "phenotype", "code": f"{a.system}|{a.code}"}
        if self.kg is None:
            return Resolution(**base, relation="no_kg_proposal", accepted=False, reason="no knowledge graph")
        if a.system == HPO_SYSTEM:
            n = a.code.replace(":", "_")
            node = self.kg.node(n)
            if node is None or "phenotype" not in node.kinds:
                return Resolution(**base, relation="no_kg_proposal", accepted=False, reason="HPO term not in the KG")
            return Resolution(**base, kg_id=n, relation="exact", accepted=True,
                              evidence=("finding_code_is_kg_id",), reason="")
        if a.system != SNOMED:
            return Resolution(**base, relation="no_kg_proposal", accepted=False, reason=f"finding vocabulary {a.system}")
        props = self._proposals((a,), "phenotype")
        if len(props) != 1:
            return Resolution(**base, relation="no_kg_proposal" if not props else "several_kg_proposals",
                              accepted=False, reason="no single HDS phenotype node")
        rel, ev = self._relation(props[0], (("SNOMEDCT_US", a.code),), "phenotype")
        return Resolution(**base, kg_id=props[0], relation=rel, accepted=rel in ACCEPTED,
                          evidence=(f"hds_stage1:{props[0]}", *ev), reason="" if rel in ACCEPTED else f"mapping {rel}")

    def resolve_ingredients(self, f: Fact) -> tuple[Resolution, ...]:
        """One resolution per ingredient the coded overlay names for a medication (a mixture has several). An
        ingredient is accepted when its HDS SNOMED CT substance and its HDS KG drug node share a UMLS concept through
        the node's DrugBank identifier."""
        out = []
        for a in f.added:
            if a.system != SNOMED:
                continue
            base: dict[str, Any] = {"fact_id": f.fact_id, "target": "drug", "code": a.code}
            if self.kg is None or self.umls is None:
                out.append(Resolution(**base, relation="no_kg_proposal", accepted=False,
                                      reason="no knowledge graph or UMLS index"))
                continue
            props = self._proposals((a,), "drug")
            sub = self.cuis((("SNOMEDCT_US", a.code),))
            ok = [n for n in props if sub & {c for db in self.kg.node(n).drugbank_ids  # type: ignore[union-attr]
                                             for c in self.umls.cuis("DRUGBANK", db)}]
            if len(ok) == 1:
                out.append(Resolution(**base, kg_id=ok[0], relation="equivalent", accepted=True,
                                      evidence=(f"hds_stage1:{ok[0]}", "umls_same_cui:drugbank_substance")))
                continue
            b_code, b_node, why = self.modification_base(a.code)
            if b_node is not None:
                out.append(Resolution(**base, kg_id=b_node, relation="modification_of_base", accepted=True,
                                      base_code=b_code, evidence=(f"snomed_is_modification_of:{b_code}",
                                                                  "umls_same_cui:drugbank_base_substance", why)))
            else:
                out.append(Resolution(**base, kg_id=props[0] if len(props) == 1 else None,
                                      relation="uncorroborated" if props else "no_kg_proposal", accepted=False,
                                      evidence=tuple(f"hds_stage1:{n}" for n in props),
                                      base_code=b_code, reason="ingredient not corroborated by DrugBank identity"
                                      if props else "no HDS drug node"))
        return tuple(out)

    def _drug_nodes(self, substance: str) -> frozenset[str]:
        """KG drug nodes whose DrugBank identifier names the substance's UMLS concept."""
        assert self.kg is not None and self.umls is not None
        return frozenset(n for c in self.cuis((("SNOMEDCT_US", substance),)) for db in self.umls.drugbank_codes(c)
                         for n in self.kg.drugs_by_drugbank(db))

    def modification_base(self, substance: str) -> tuple[str | None, str | None, str]:
        """(base substance whose evidence may be used, its KG drug node, why) for a salt / ester / other modification
        (SNOMED CT ``Is modification of``). The original substance is kept; this is not equivalence.

        Scope: the base is used only when SNOMED states exactly one base and the knowledge graph does not distinguish
        forms of it, i.e. no *other* modification of that base has its own drug node with its own disease rows. When it
        does, the form matters and the base-level statements are not transferred."""
        if substance not in self._base:
            self._base[substance] = self._modification_base(substance)
        return self._base[substance]

    def _modification_base(self, substance: str) -> tuple[str | None, str | None, str]:
        if self.cm is None or self.kg is None or self.umls is None:
            return None, None, "modification_unavailable"
        attr = self.policy.section("ingredient_modification")["attribute"]
        bases = sorted(self.cm.values(substance, attr))
        if len(bases) != 1:
            return None, None, "no_single_base" if bases else "not_a_modification"
        b = bases[0]
        if self._modifications is None:
            self._modifications = {}
            for c, attrs in self.cm.attributes.items():
                for t, v, _ in attrs:
                    if t == attr:
                        self._modifications.setdefault(v, set()).add(c)
        base_nodes = self._drug_nodes(b)
        distinct = sorted(s for s in self._modifications.get(b, ()) if s != substance
                          and any(n not in base_nodes and self.kg.has_drug_disease_rows(n) for n in self._drug_nodes(s)))
        if distinct:
            return None, None, f"graph_distinguishes_forms_of_base:{distinct[0]}"
        node = next(iter(base_nodes)) if len(base_nodes) == 1 else None
        return b, node, "no_other_form_distinguished"
