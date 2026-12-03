"""
Knowledge graph construction and analysis for code dependencies.

This module builds a NetworkX graph from extracted relationships
and provides advanced analysis capabilities including:
- Blast radius calculation
- Dependency analysis
- Change impact assessment
"""

import json
from .graph_store_factory import create_graph_store
from typing import List, Dict, Optional, Set, Tuple
from dataclasses import dataclass

from .relationships import Relationship, RelationType, RelationshipGraph
from backend.parsing.entities import ParsedFile


# --- CONFIGURATION ---
INPUT_FILE = "repo_graph.json"

# Risk scoring weights
RISK_WEIGHTS = {
    'complexity': 0.25,      # Code complexity impact
    'centrality': 0.20,      # Graph centrality (how connected)
    'test_coverage': 0.20,   # Whether tests cover this
    'dependency_count': 0.15, # Number of dependencies
    'change_frequency': 0.10, # How often code changes
    'bus_factor': 0.10,      # Author concentration
}


def _load_risk_weights() -> None:
    """Optional override: SYNAPSE_RISK_WEIGHTS=path/to/weights.json (same keys, must sum to 1).
    Lets weights be fitted/validated offline instead of hand-picked in code."""
    import json as _json
    import os as _os
    path = _os.environ.get("SYNAPSE_RISK_WEIGHTS")
    if not path:
        return
    with open(path, "r", encoding="utf-8") as fh:
        override = _json.load(fh)
    unknown = set(override) - set(RISK_WEIGHTS)
    if unknown:
        raise ValueError(f"Unknown risk weight keys: {sorted(unknown)}")
    merged = {**RISK_WEIGHTS, **{k: float(v) for k, v in override.items()}}
    if abs(sum(merged.values()) - 1.0) > 1e-6:
        raise ValueError(f"Risk weights must sum to 1.0, got {sum(merged.values()):.4f}")
    RISK_WEIGHTS.update(merged)


_load_risk_weights()


@dataclass
class RiskFactors:
    """
    Detailed breakdown of risk factors for a code change.
    
    Each factor is normalized to 0.0 - 1.0 where higher = more risky.
    """
    complexity_risk: float = 0.0      # Based on cyclomatic/cognitive complexity
    centrality_risk: float = 0.0      # Based on graph centrality (hub = risky)
    test_coverage_risk: float = 0.5   # 0.0 = well tested, 1.0 = no tests
    dependency_risk: float = 0.0      # Based on # of things depending on this
    change_frequency_risk: float = 0.0  # Recently changed = unstable
    bus_factor_risk: float = 0.5      # Single expert = risky
    
    @property
    def weighted_total(self) -> float:
        """Calculate weighted total risk score."""
        total = (
            self.complexity_risk * RISK_WEIGHTS['complexity'] +
            self.centrality_risk * RISK_WEIGHTS['centrality'] +
            self.test_coverage_risk * RISK_WEIGHTS['test_coverage'] +
            self.dependency_risk * RISK_WEIGHTS['dependency_count'] +
            self.change_frequency_risk * RISK_WEIGHTS['change_frequency'] +
            self.bus_factor_risk * RISK_WEIGHTS['bus_factor']
        )
        return min(total, 1.0)
    
    def to_dict(self) -> Dict:
        return {
            "complexity_risk": round(self.complexity_risk, 3),
            "centrality_risk": round(self.centrality_risk, 3),
            "test_coverage_risk": round(self.test_coverage_risk, 3),
            "dependency_risk": round(self.dependency_risk, 3),
            "change_frequency_risk": round(self.change_frequency_risk, 3),
            "bus_factor_risk": round(self.bus_factor_risk, 3),
            "weighted_total": round(self.weighted_total, 3)
        }
    
    def get_top_risks(self, threshold: float = 0.5) -> List[str]:
        """Get list of risk factors above threshold."""
        risks = []
        if self.complexity_risk >= threshold:
            risks.append(f"High complexity ({self.complexity_risk:.0%})")
        if self.centrality_risk >= threshold:
            risks.append(f"High centrality - hub node ({self.centrality_risk:.0%})")
        if self.test_coverage_risk >= threshold:
            risks.append(f"Low test coverage ({self.test_coverage_risk:.0%})")
        if self.dependency_risk >= threshold:
            risks.append(f"Many dependencies ({self.dependency_risk:.0%})")
        if self.change_frequency_risk >= threshold:
            risks.append(f"Frequently changed ({self.change_frequency_risk:.0%})")
        if self.bus_factor_risk >= threshold:
            risks.append(f"Low bus factor ({self.bus_factor_risk:.0%})")
        return risks


@dataclass
class ImpactAssessment:
    """
    Assessment of the impact of changing a code entity.
    
    Attributes:
        target: The entity being analyzed
        direct_callers: Functions that directly call this entity
        indirect_callers: Functions that indirectly depend on this entity
        affected_tests: Test functions that would be affected
        risk_score: Overall risk score (0.0 - 1.0)
        risk_factors: Detailed breakdown of risk factors
        affected_by_type: Breakdown of affected entities by relationship type
        recommendations: List of recommendations based on analysis
    """
    target: str
    direct_callers: List[str]
    indirect_callers: List[str]
    affected_tests: List[str]
    risk_score: float
    affected_by_type: Dict[str, List[str]]
    blast_radius: int  # Total count of affected entities
    risk_factors: RiskFactors = None
    recommendations: List[str] = None
    # Files that historically change in the same commits as the target's file (from git).
    # Each item: {"file", "confidence", "support", "in_call_graph"}. This answers "what else will
    # I probably have to edit", which call-graph callers answer poorly (see docs/eval/change_impact.md).
    likely_cochanges: List[Dict] = None
    # Validated bug-likelihood ranking (backend/graph/risk_model.py) and reviewer warnings.
    bug_likelihood: Optional[Dict] = None
    warnings: List[Dict] = None
    risk_basis: str = "bug_likelihood_size_percentile"

    def __post_init__(self):
        if self.risk_factors is None:
            self.risk_factors = RiskFactors()
        if self.recommendations is None:
            self.recommendations = []
        if self.likely_cochanges is None:
            self.likely_cochanges = []
        if self.warnings is None:
            self.warnings = []
    
    def to_dict(self) -> Dict:
        return {
            "target": self.target,
            "blast_radius": self.blast_radius,
            "risk_score": round(self.risk_score, 3),
            "risk_level": self._get_risk_level(),
            "risk_factors": self.risk_factors.to_dict() if self.risk_factors else {},
            "direct_callers": self.direct_callers,
            "indirect_callers": self.indirect_callers,
            "affected_tests": self.affected_tests,
            "affected_by_type": self.affected_by_type,
            "likely_cochanges": self.likely_cochanges,
            "bug_likelihood": self.bug_likelihood,
            "warnings": self.warnings,
            "risk_basis": self.risk_basis,
            "recommendations": self.recommendations,
            "top_risks": self.risk_factors.get_top_risks() if self.risk_factors else []
        }
    
    def _get_risk_level(self) -> str:
        """Get human-readable risk level."""
        if self.bug_likelihood:
            return self.bug_likelihood["level"]
        if self.risk_score < 0.2:
            return "LOW"
        elif self.risk_score < 0.5:
            return "MEDIUM"
        elif self.risk_score < 0.8:
            return "HIGH"
        else:
            return "CRITICAL"


class CodeGraph:
    """
    Knowledge graph for code analysis.
    
    Uses a pluggable graph store backend (NetworkX local or Neptune AWS).
    """
    
    def __init__(self):
        self.store = create_graph_store()
        self.entity_metadata: Dict[str, Dict] = {}
        self.relationships: List[Relationship] = []
        # Betweenness depends only on graph structure, not on the queried node.
        # Computed once, reused by every blast-radius request, invalidated on mutation.
        self._centrality_cache: Optional[Dict[str, float]] = None
        self._centrality_max: float = 0.0
        self.bug_model = None        # BugLikelihoodModel, set by build_dependency_graph
        self.dispatch_aware = True   # follow constructors/overrides in blast radius (docs/eval/blast_mutation.md)
        self._class_index = None
        self.tests_indexed = False   # whether any test entities were parsed
    def add_entity(self, entity_id: str, metadata: Optional[Dict] = None):
        """Add a code entity node to the graph."""
        attrs = metadata or {}
        self.store.add_node(entity_id, **attrs)
        if metadata:
            self.entity_metadata[entity_id] = metadata
    
    def add_relationship(self, rel: Relationship):
        """Add a relationship edge to the graph."""
        self.relationships.append(rel)
        self._class_index = None
        self._centrality_cache = None
        
        # Add edge with relationship metadata
        self.store.add_edge(
            rel.source,
            rel.target,
            type=rel.rel_type.value,
            weight=rel.weight,
            line=rel.line,
            context=rel.context
        )
    
    def add_relationships(self, rels: List[Relationship]):
        """Add multiple relationships."""
        for rel in rels:
            self.add_relationship(rel)
    
    def get_callers(self, entity_id: str) -> List[str]:
        """Get all entities that call this entity (predecessors with CALLS edge)."""
        callers = []
        for pred in self.store.predecessors(entity_id):
            edge_data = self.store.get_edge_data(pred, entity_id)
            if edge_data and edge_data.get("type") == RelationType.CALLS.value:
                callers.append(pred)
        return callers
    
    def get_callees(self, entity_id: str) -> List[str]:
        """Get all entities that this entity calls."""
        callees = []
        for succ in self.store.successors(entity_id):
            edge_data = self.store.get_edge_data(entity_id, succ)
            if edge_data and edge_data.get("type") == RelationType.CALLS.value:
                callees.append(succ)
        return callees
    
    def get_dependencies(self, entity_id: str, rel_types: Optional[Set[RelationType]] = None) -> List[str]:
        """Get all entities this entity depends on."""
        if rel_types is None:
            rel_types = {RelationType.CALLS, RelationType.IMPORTS, 
                        RelationType.INHERITS, RelationType.USES_TYPE}
        
        deps = []
        for succ in self.store.successors(entity_id):
            edge_data = self.store.get_edge_data(entity_id, succ)
            if edge_data and edge_data.get("type") in {rt.value for rt in rel_types}:
                deps.append(succ)
        return deps
    
    def get_dependents(self, entity_id: str, rel_types: Optional[Set[RelationType]] = None) -> List[str]:
        """Get all entities that depend on this entity."""
        if rel_types is None:
            rel_types = {RelationType.CALLS, RelationType.IMPORTS, 
                        RelationType.INHERITS, RelationType.USES_TYPE}
        
        deps = []
        for pred in self.store.predecessors(entity_id):
            edge_data = self.store.get_edge_data(pred, entity_id)
            if edge_data and edge_data.get("type") in {rt.value for rt in rel_types}:
                deps.append(pred)
        return deps
    
    def calculate_blast_radius(self, target: str, complexity_data: Optional[Dict] = None,
                                git_risk_analyzer=None) -> ImpactAssessment:
        """
        Calculate the full blast radius of changing an entity.
        
        Args:
            target: Entity ID to analyze
            complexity_data: Optional dict mapping entity_id -> complexity metrics
            git_risk_analyzer: Optional GitRiskAnalyzer for real git-backed risk metrics
            
        Returns:
            ImpactAssessment with full impact analysis including enhanced risk factors
        """
        if not self.store.has_node(target):
            return ImpactAssessment(
                target=target,
                direct_callers=[],
                indirect_callers=[],
                affected_tests=[],
                risk_score=0.0,
                affected_by_type={},
                blast_radius=0
            )
        
        # Get direct callers
        direct_callers = self.get_callers(target)
        
        # Get all transitive dependencies (who would be affected)
        all_affected = set()
        self._collect_upstream(target, all_affected)
        all_affected.discard(target)  # Remove self
        
        # Separate indirect callers
        direct_set = set(direct_callers)
        indirect_callers = [a for a in all_affected if a not in direct_set]
        
        # Identify affected tests
        affected_tests = [a for a in all_affected if self._is_test_entity(a)]
        
        # Categorize by relationship type
        affected_by_type = self._categorize_affected(target, all_affected)
        
        # Calculate enhanced risk factors
        risk_factors = self._calculate_enhanced_risk_factors(
            target=target,
            direct_callers=direct_callers,
            indirect_callers=indirect_callers,
            affected_tests=affected_tests,
            complexity_data=complexity_data,
            git_risk_analyzer=git_risk_analyzer
        )
        
        # Risk = validated bug-likelihood ranking (size percentile). The old weighted 6-factor total
        # is only used when no size data is available, and is labelled as such.
        bug = self.bug_model.assess(target) if self.bug_model is not None else None
        if bug is not None:
            risk_score, risk_basis = bug["percentile"], "bug_likelihood_size_percentile"
        else:
            risk_score, risk_basis = risk_factors.weighted_total, "legacy_weighted_factors_unvalidated"
        
        # Generate recommendations
        recommendations = self._generate_recommendations(risk_factors, affected_tests)

        # History-based coupling: files that usually change together with this one
        likely_cochanges = []
        file_path = self.entity_metadata.get(target, {}).get("file", "")
        graph_files = {str(self.entity_metadata.get(a, {}).get("file", "")).replace("\\", "/")
                       for a in all_affected}
        if git_risk_analyzer is not None and file_path and hasattr(git_risk_analyzer, "cochanged_with"):
            for f, conf, support in git_risk_analyzer.cochanged_with(file_path, top=10):
                likely_cochanges.append({
                    "file": f, "confidence": round(conf, 3), "support": support,
                    "in_call_graph": any(g.endswith("/" + f) or g == f for g in graph_files),
                })
        # The matching test file (test_<module>.py) goes first: measured +0.018 recall@5 over
        # co-change alone on 712 commits (docs/eval/change_impact.md, variant v3).
        if file_path:
            stem = file_path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0].lstrip("_")
            known = {str(m.get("file", "")).replace("\\", "/") for m in self.entity_metadata.values()}
            matches = sorted(k for k in known if k.rsplit("/", 1)[-1] == f"test_{stem}.py")
            listed = {c["file"] for c in likely_cochanges}
            for k in matches[:1]:
                if not any(k.endswith("/" + f) or k == f for f in listed):
                    likely_cochanges.insert(0, {"file": k, "confidence": None, "support": 0,
                                                "in_call_graph": k in graph_files,
                                                "reason": "matching test file name"})
        
        authors = None
        if git_risk_analyzer is not None and file_path and hasattr(git_risk_analyzer, "_find_metrics"):
            m = git_risk_analyzer._find_metrics(file_path)
            authors = m.unique_authors if m else None
        from backend.graph.risk_model import change_warnings
        warnings = change_warnings(
            dependents=len(all_affected - set(affected_tests)),
            tests_reaching=len(affected_tests),
            tests_indexed=self.tests_indexed,
            authors=authors,
            likely_cochanges=likely_cochanges,
            centrality=risk_factors.centrality_risk,
        )
        recommendations = [w["message"] for w in warnings] or recommendations

        return ImpactAssessment(
            target=target,
            direct_callers=direct_callers,
            indirect_callers=indirect_callers,
            affected_tests=affected_tests,
            risk_score=risk_score,
            affected_by_type=affected_by_type,
            blast_radius=len(all_affected),
            risk_factors=risk_factors,
            recommendations=recommendations,
            likely_cochanges=likely_cochanges,
            bug_likelihood=bug,
            warnings=warnings,
            risk_basis=risk_basis,
        )
    
    def _calculate_enhanced_risk_factors(
        self,
        target: str,
        direct_callers: List[str],
        indirect_callers: List[str],
        affected_tests: List[str],
        complexity_data: Optional[Dict] = None,
        git_risk_analyzer=None
    ) -> RiskFactors:
        """
        Calculate comprehensive risk factors for an entity.
        
        Uses graph analysis, complexity metrics, git history, and coverage data
        to produce a detailed risk breakdown.
        
        Args:
            git_risk_analyzer: Optional GitRiskAnalyzer for real git-backed
                              change frequency and bus factor metrics.
        """
        # 1. Complexity Risk
        complexity_risk = 0.0
        if complexity_data and target in complexity_data:
            metrics = complexity_data[target]
            cyclomatic = metrics.get('cyclomatic', 0)
            cognitive = metrics.get('cognitive', 0)
            # Normalize: 10+ cyclomatic = high risk
            complexity_risk = min((cyclomatic + cognitive / 2) / 15, 1.0)
        else:
            # Default: check entity metadata for stored complexity
            metadata = self.entity_metadata.get(target, {})
            if 'complexity' in metadata:
                complexity_risk = min(metadata['complexity'] / 15, 1.0)
        
        # 2. Centrality Risk (how connected is this node)
        centrality_risk = self._calculate_centrality_risk(target)
        
        # 3. Test Coverage Risk
        test_coverage_risk = 1.0  # Assume no coverage
        if affected_tests:
            # More tests = less risk
            test_coverage_risk = max(0.0, 1.0 - len(affected_tests) * 0.3)
        
        # 4. Dependency Risk (many dependents = high risk)
        total_dependents = len(direct_callers) + len(indirect_callers)
        dependency_risk = min(total_dependents / 10, 1.0)
        
        # 5. Change Frequency Risk (git-backed or fallback to degree proxy)
        file_path = self.entity_metadata.get(target, {}).get("file", "")
        if git_risk_analyzer and file_path:
            change_frequency_risk = git_risk_analyzer.get_change_frequency_risk(file_path)
        else:
            # Fallback: use graph degree as proxy
            in_deg = self.store.in_degree(target) if self.store.has_node(target) else 0
            out_deg = self.store.out_degree(target) if self.store.has_node(target) else 0
            change_frequency_risk = min((in_deg + out_deg) / 20, 1.0)
        
        # 6. Bus Factor Risk (git-backed or fallback to default)
        if git_risk_analyzer and file_path:
            bus_factor_risk = git_risk_analyzer.get_bus_factor_risk(file_path)
        else:
            bus_factor_risk = 0.5
        
        return RiskFactors(
            complexity_risk=complexity_risk,
            centrality_risk=centrality_risk,
            test_coverage_risk=test_coverage_risk,
            dependency_risk=dependency_risk,
            change_frequency_risk=change_frequency_risk,
            bus_factor_risk=bus_factor_risk
        )
    
    def _is_test_entity(self, entity_id: str) -> bool:
        f = str(self.entity_metadata.get(entity_id, {}).get("file", "")).replace("\\", "/")
        base = f.rsplit("/", 1)[-1]
        return base.startswith("test_") or base.endswith("_test.py") or "/tests/" in f or "/test/" in f

    # Above this many nodes exact Brandes (O(V*E)) is too slow; sample k source nodes instead.
    CENTRALITY_EXACT_LIMIT = 1000
    CENTRALITY_SAMPLE_K = 300

    def _get_centrality(self) -> Tuple[Dict[str, float], float]:
        """Return (betweenness map, max value), computed at most once per graph state."""
        if self._centrality_cache is None:
            if self.store.number_of_nodes() > self.CENTRALITY_EXACT_LIMIT:
                self._centrality_cache = self.store.betweenness_centrality(k=self.CENTRALITY_SAMPLE_K)
            else:
                self._centrality_cache = self.store.betweenness_centrality()
            vals = self._centrality_cache.values()
            self._centrality_max = max(vals) if vals else 0.0
        return self._centrality_cache, self._centrality_max

    def _calculate_centrality_risk(self, target: str) -> float:
        """
        Calculate centrality-based risk using graph algorithms.
        
        Uses betweenness centrality to identify critical path nodes.
        """
        try:
            if self.store.number_of_nodes() < 3:
                return 0.0
            
            # Calculate betweenness centrality for the target
            centrality, max_centrality = self._get_centrality()
            target_centrality = centrality.get(target, 0.0)
            
            # Normalize against max centrality in graph
            if max_centrality > 0:
                normalized = target_centrality / max_centrality
            else:
                normalized = 0.0
            
            return min(normalized, 1.0)
        except Exception:
            # Fallback to simple degree-based calculation
            if self.store.has_node(target):
                degree = self.store.in_degree(target) + self.store.out_degree(target)
                return min(degree / 20, 1.0)
            return 0.0
    
    def _generate_recommendations(
        self,
        risk_factors: RiskFactors,
        affected_tests: List[str]
    ) -> List[str]:
        """Generate actionable recommendations based on risk factors."""
        recommendations = []
        
        if risk_factors.complexity_risk >= 0.7:
            recommendations.append("Consider refactoring to reduce complexity before changes")
        
        if risk_factors.test_coverage_risk >= 0.7:
            if not affected_tests:
                recommendations.append("Add unit tests before modifying this code")
            else:
                recommendations.append("Consider adding more test coverage")
        
        if risk_factors.centrality_risk >= 0.6:
            recommendations.append("This is a critical path node - changes will have wide impact")
        
        if risk_factors.dependency_risk >= 0.6:
            recommendations.append("Many modules depend on this - coordinate with affected teams")
        
        if risk_factors.bus_factor_risk >= 0.7:
            recommendations.append("Consider pair programming or code review with another developer")
        
        if not recommendations:
            recommendations.append("Risk level acceptable for standard development workflow")
        
        return recommendations
    
    def _collect_upstream(self, entity_id: str, collected: Set[str], dispatch: Optional[bool] = None):
        """Collect all transitive callers (iterative, so no Python recursion limit).

        dispatch=True also follows the two ways code is reached that plain call edges miss:
          * constructors: whoever instantiates class C (edge to C) runs C.__init__
          * overrides: a call to Base.m can run Sub.m at runtime, so callers of the overridden
            base method are affected when Sub.m breaks (class-hierarchy analysis)
        """
        if dispatch is None:
            dispatch = self.dispatch_aware
        stack = [entity_id]
        while stack:
            node = stack.pop()
            nexts = list(self.store.predecessors(node))
            if dispatch:
                nexts.extend(self._dispatch_sources(node))
            for pred in nexts:
                if pred not in collected:
                    collected.add(pred)
                    stack.append(pred)

    def _build_class_index(self):
        if self._class_index is not None:
            return
        classes = {}   # (file, class name) -> class uid
        for uid, m in self.entity_metadata.items():
            if m.get("type") == "class":
                classes[(m.get("file"), m.get("name"))] = uid
        methods, class_of = {}, {}
        for uid, m in self.entity_metadata.items():
            if m.get("type") == "function" and m.get("parent_class"):
                cu = classes.get((m.get("file"), m.get("parent_class")))
                if cu:
                    methods[(cu, m.get("name"))] = uid
                    class_of[uid] = cu
        bases = {}
        for rel in self.relationships:
            if rel.rel_type == RelationType.INHERITS and rel.source in self.entity_metadata:
                bases.setdefault(rel.source, []).append(rel.target)
        self._class_index = (methods, class_of, bases)

    def _dispatch_sources(self, node: str) -> List[str]:
        """Extra upstream nodes for `node` via constructors and overridden base methods."""
        self._build_class_index()
        methods, class_of, bases = self._class_index
        cu = class_of.get(node)
        if cu is None:
            return []
        name = self.entity_metadata.get(node, {}).get("name")
        out = []
        if name in ("__init__", "__new__", "__post_init__", "__call__"):
            out.append(cu)
        seen, queue = set(), list(bases.get(cu, []))
        while queue:
            b = queue.pop()
            if b in seen:
                continue
            seen.add(b)
            bm = methods.get((b, name))
            if bm:
                out.append(bm)
            queue.extend(bases.get(b, []))
        return out
    
    def _categorize_affected(self, target: str, affected: Set[str]) -> Dict[str, List[str]]:
        """Categorize affected entities by relationship type (set-based: O(edges), not O(n^2))."""
        buckets = {"callers": set(), "inheritors": set(), "type_users": set()}
        key = {RelationType.CALLS.value: "callers",
               RelationType.INHERITS.value: "inheritors",
               RelationType.USES_TYPE.value: "type_users"}
        for entity in affected:
            for succ in self.store.successors(entity):
                if succ == target or succ in affected:
                    edge_data = self.store.get_edge_data(entity, succ)
                    if edge_data and edge_data.get("type") in key:
                        buckets[key[edge_data["type"]]].add(entity)
        return {k: sorted(v) for k, v in buckets.items()}
    
    def get_inheritance_tree(self, class_id: str) -> Dict:
        """Get the inheritance tree for a class."""
        tree = {"class": class_id, "bases": [], "subclasses": []}
        
        # Get bases
        for succ in self.store.successors(class_id):
            edge_data = self.store.get_edge_data(class_id, succ)
            if edge_data and edge_data.get("type") == RelationType.INHERITS.value:
                tree["bases"].append(succ)
        
        # Get subclasses
        for pred in self.store.predecessors(class_id):
            edge_data = self.store.get_edge_data(pred, class_id)
            if edge_data and edge_data.get("type") == RelationType.INHERITS.value:
                tree["subclasses"].append(pred)
        
        return tree
    
    def find_cycles(self) -> List[List[str]]:
        """Find all cycles in the dependency graph."""
        try:
            return self.store.find_cycles()
        except:
            return []
    
    def get_statistics(self) -> Dict:
        """Get graph statistics."""
        stats = {
            "nodes": self.store.number_of_nodes(),
            "edges": self.store.number_of_edges(),
            "density": self.store.density(),
        }
        
        # Count edge types from tracked relationships
        edge_types = {}
        for rel in self.relationships:
            rel_type = rel.rel_type.value
            edge_types[rel_type] = edge_types.get(rel_type, 0) + 1
        stats["edge_types"] = edge_types
        
        return stats


class _CallIndex:
    """
    Scoped call resolver over flat entity dicts (what the API has in memory).

    Priority, highest confidence first:
      1. self./cls. calls  -> method of the same class (then its bases)   1.0 / 0.9
      2. bare name         -> same file                                    1.0
      3. qualified a.b()   -> candidates named b whose file/class matches
                              the qualifier `a`                            0.9
      4. any name          -> the ONLY entity with that name in the repo   0.7
    More than one remaining candidate => ambiguous => no edge (a missing edge
    is better than a false one for impact analysis).
    """

    def __init__(self, data: List[Dict]):
        self.by_name: Dict[str, List[Dict]] = {}
        self.classes: Dict[str, Dict] = {}
        for e in data:
            n = e.get("name")
            if n:
                self.by_name.setdefault(n, []).append(e)
            if e.get("type") == "class" and n:
                self.classes[n] = e

    @staticmethod
    def _uid(e: Dict) -> str:
        return e.get("unique_id") or e.get("name")

    @staticmethod
    def _stem(path: str) -> str:
        base = (path or "").replace("\\", "/").rsplit("/", 1)[-1]
        return base.rsplit(".", 1)[0]

    def _pick(self, cands: List[Dict]):
        return (self._uid(cands[0]), 0.7, "unique") if len(cands) == 1 else (None, 0.0, "ambiguous")

    def resolve(self, call_str: str, caller: Dict):
        name_part = call_str.split("(")[0].strip()
        if not name_part:
            return None, 0.0, "unresolved"
        parts = name_part.split(".")
        func = parts[-1]
        cands = self.by_name.get(func, [])
        if not cands:
            return None, 0.0, "unresolved"
        file_ = caller.get("file")

        # 1. self.method() / cls.method()
        if len(parts) == 2 and parts[0] in ("self", "cls"):
            cls_name = caller.get("parent_class")
            seen, queue = set(), [cls_name] if cls_name else []
            while queue:
                c = queue.pop(0)
                if not c or c in seen:
                    continue
                seen.add(c)
                for e in cands:
                    if e.get("parent_class") == c and (c != cls_name or e.get("file") == file_):
                        return self._uid(e), (1.0 if c == cls_name else 0.9), "method"
                queue.extend((self.classes.get(c) or {}).get("bases", []) or [])
            return self._pick(cands) if len(cands) == 1 else (None, 0.0, "ambiguous")

        # 2. bare call: same file first
        if len(parts) == 1:
            same = [e for e in cands if e.get("file") == file_]
            if len(same) == 1:
                return self._uid(same[0]), 1.0, "direct"
            if len(same) > 1:
                return None, 0.0, "ambiguous"
            if func in self.classes:
                return self._uid(self.classes[func]), 0.9, "instantiation"
            return self._pick(cands)

        # 3. qualified call: match qualifier to module stem or class name
        qual = parts[-2]
        matched = [e for e in cands
                   if self._stem(e.get("file", "")) == qual or e.get("parent_class") == qual]
        if len(matched) == 1:
            return self._uid(matched[0]), 0.9, "qualified"
        if len(matched) > 1:
            return None, 0.0, "ambiguous"
        # qualifier is a variable/unknown object: only accept a unique repo-wide name
        return self._pick(cands)



import itertools as _itertools
_GRAPH_VERSIONS = _itertools.count(1)


def build_dependency_graph(data: List[Dict], resolver: Optional[str] = None) -> CodeGraph:
    """
    Build a CodeGraph from parsed entity data.
    
    Args:
        data: List of entity dictionaries (from repo_graph.json)
        resolver: call-resolution strategy. "typed" (default: type/import-aware for Python,
            scoped name matching for other languages), "typed-strict" (no unique-name fallback),
            "scoped", or "legacy"
            (original behaviour: first entity with a matching name). Kept selectable
            so call-graph accuracy can be compared before/after.
            Env override: SYNAPSE_CALL_RESOLVER.
        
    Returns:
        Populated CodeGraph
    """
    graph = CodeGraph()
    graph.version = next(_GRAPH_VERSIONS)  # lets API caches detect a reloaded graph
    from backend.graph.risk_model import BugLikelihoodModel
    graph.bug_model = BugLikelihoodModel(data)
    
    # Add all entities as nodes
    for entity in data:
        entity_id = entity.get("unique_id") or entity.get("name")
        graph.add_entity(entity_id, metadata={
            "type": entity.get("type"),
            "file": entity.get("file"),
            "name": entity.get("name"),
            "range": entity.get("range"),
            "parent_class": entity.get("parent_class"),
        })
    
    # Build a lookup for entities
    entities_by_name = {}
    for entity in data:
        name = entity.get("name")
        if name:
            if name not in entities_by_name:
                entities_by_name[name] = []
            entities_by_name[name].append(entity)
    
    print("[*] Building Links...")
    
    # Add call relationships (scoped resolution; ambiguous calls are dropped, not guessed)
    import os as _os
    resolver = (resolver or _os.environ.get("SYNAPSE_CALL_RESOLVER") or "typed").lower()
    if resolver == "legacy":
        _legacy = lambda call_str, _caller: (  # noqa: E731
            (lambda t: (t, 1.0, "legacy") if t else (None, 0.0, "unresolved"))(_resolve_call(call_str, entities_by_name)))
        resolve = _legacy
    elif resolver in ("scoped", "typed", "typed-strict"):
        resolve = _CallIndex(data).resolve
    else:
        raise ValueError(f"Unknown call resolver: {resolver}")
    stats = {"resolver": resolver, "resolved": 0, "ambiguous_dropped": 0, "unresolved": 0}
    typed_py = resolver.startswith("typed")
    typed_files = set()
    if typed_py:
        # Python: type/import-aware pass over the source (backend/graph/python_resolver.py)
        from backend.graph.python_resolver import resolve_python_calls
        py_edges, py_stats, typed_files = resolve_python_calls(data, fallback=(resolver == "typed"))
        seen_edges = set()
        for src, dst, conf, kind in py_edges:
            if (src, dst) in seen_edges:
                continue
            seen_edges.add((src, dst))
            graph.add_relationship(Relationship(source=src, target=dst, rel_type=RelationType.CALLS,
                                                weight=conf, context=kind))
        stats["python"] = py_stats
        stats["python_files_typed"] = len(typed_files)
        stats["resolved"] += len(seen_edges)
    for entity in data:
        if entity.get("type") != "function":
            continue
        if typed_py and str(entity.get("file", "")).endswith(".py"):
            import os as _os2
            if _os2.path.normcase(_os2.path.abspath(entity.get("file", ""))) in typed_files:
                continue  # already handled by the typed pass
            # source not readable (e.g. deleted upload): fall back to name-based resolution

        caller_id = entity.get("unique_id") or entity.get("name")
        for call_str in entity.get("calls", []):
            target_id, confidence, kind = resolve(call_str, entity)
            if target_id:
                graph.add_relationship(Relationship(
                    source=caller_id,
                    target=target_id,
                    rel_type=RelationType.CALLS,
                    weight=confidence,
                    context=call_str
                ))
                stats["resolved"] += 1
            elif kind == "ambiguous":
                stats["ambiguous_dropped"] += 1
            else:
                stats["unresolved"] += 1
    graph.resolution_stats = stats
    graph.tests_indexed = any(graph._is_test_entity(e.get("unique_id") or e.get("name")) for e in data)
    print(f"[*] Call resolution: {stats}")
    
    # Add inheritance relationships for classes
    for entity in data:
        if entity.get("type") != "class":
            continue
            
        class_id = entity.get("unique_id") or entity.get("name")
        bases = entity.get("bases", [])
        
        for base in bases:
            # Try to find base class
            base_entities = entities_by_name.get(base, [])
            if base_entities:
                base_id = base_entities[0].get("unique_id") or base
            else:
                base_id = base
            
            rel = Relationship(
                source=class_id,
                target=base_id,
                rel_type=RelationType.INHERITS
            )
            graph.add_relationship(rel)
            # (per-edge print removed: thousands of console writes slowed large builds)
    
    return graph


def _resolve_call(call_str: str, entities_by_name: Dict[str, List]) -> Optional[str]:
    """Simple call resolution for backward compatibility."""
    # Extract function name from call
    parts = call_str.split(".")
    func_name = parts[-1].split("(")[0]
    
    # Direct match
    candidates = entities_by_name.get(func_name, [])
    if candidates:
        return candidates[0].get("unique_id") or func_name
    
    # Check if full call matches any entity
    for name, entities in entities_by_name.items():
        if call_str.endswith(name) or name == call_str:
            return entities[0].get("unique_id") or name
    
    return None


def calculate_blast_radius(G: CodeGraph, target_function: str) -> ImpactAssessment:
    """
    Calculate blast radius for a function.
    
    Args:
        G: CodeGraph instance
        target_function: Function ID to analyze
        
    Returns:
        ImpactAssessment with full analysis
    """
    print(f"\n[*] Calculating Blast Radius for: '{target_function}'")
    
    assessment = G.calculate_blast_radius(target_function)
    
    if assessment.blast_radius == 0:
        print("[OK] Safe! No other functions depend on this.")
    else:
        print(f"[!] WARNING: Changing this affects {assessment.blast_radius} functions!")
        print(f"    Direct callers: {len(assessment.direct_callers)}")
        print(f"    Indirect callers: {len(assessment.indirect_callers)}")
        print(f"    Risk score: {assessment.risk_score:.2f}")
        
        if assessment.direct_callers:
            print("\n    Direct callers:")
            for caller in assessment.direct_callers[:5]:
                print(f"      - {caller}")
            if len(assessment.direct_callers) > 5:
                print(f"      ... and {len(assessment.direct_callers) - 5} more")
    
    return assessment


# --- MAIN EXECUTION ---
if __name__ == "__main__":
    # 1. Load Data
    with open(INPUT_FILE, "r") as f:
        data = json.load(f)
    
    # 2. Build Graph
    print("[*] Building dependency graph...")
    graph = build_dependency_graph(data)
    
    stats = graph.get_statistics()
    print(f"\n[INFO] Graph Stats: {stats['nodes']} nodes, {stats['edges']} edges")
    print(f"[INFO] Edge types: {stats['edge_types']}")
    
    # 3. Simulate a User Query
    target = "process_data"
    
    # Try to find the entity
    found = None
    for entity in data:
        if entity.get("name") == target:
            found = entity.get("unique_id") or target
            break
    
    if found:
        assessment = calculate_blast_radius(graph, found)
    else:
        print(f"[ERROR] Function '{target}' not found in graph.")
