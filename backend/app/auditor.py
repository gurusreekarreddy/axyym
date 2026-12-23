"""Epistemic gates: preregistration, BH-FDR, causal verb gate, confounder OLS, entailment, NULL_RESULT_CONFIRMED."""

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple


def hash_test_spec(spec: Dict[str, Any]) -> str:
    """Cryptographic hash of the test specification for preregistration lock."""
    return hashlib.sha256(
        json.dumps(spec, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def lock_preregistration(hypothesis_output: Dict[str, Any]) -> str:
    """Lock the test specification as CONFIRMATORY. Returns the spec hash."""
    test_spec = hypothesis_output.get("test_spec", {})
    return hash_test_spec(test_spec)


def tier_downgrade_if_changed(
    new_spec_hash: str,
    locked_hash: str,
) -> str:
    """If a retry changes the test spec, stamp EXPLORATORY."""
    if new_spec_hash != locked_hash:
        return "EXPLORATORY"
    return "CONFIRMATORY"


def compute_bh_fdr(p_values: List[float]) -> List[float]:
    """Benjamini-Hochberg adjusted p-values across all m tests."""
    m = len(p_values)
    if m == 0:
        return []

    ranked = sorted(enumerate(p_values), key=lambda x: x[1])
    adjusted = [0.0] * m

    for rank, (idx, p) in enumerate(ranked, start=1):
        adjusted[idx] = min(1.0, p * m / rank)

    # Enforce monotonicity (step-up procedure)
    for i in range(m - 2, -1, -1):
        adjusted[i] = min(adjusted[i], adjusted[i + 1])

    return adjusted


def compute_bonferroni(p_values: List[float]) -> List[float]:
    """Bonferroni adjusted p-values: p * m, capped at 1.0."""
    m = len(p_values)
    return [min(1.0, p * m) for p in p_values]


CAUSAL_VERBS = [
    "causes", "proves", "drives", "triggers",
    "determines", "leads to", "results in",
]
NEGATION_WINDOW = 3  # tokens before verb to check for negation


def check_causal_verb(sentence: str, epistemic_tier: str) -> Optional[str]:
    """Test-to-Verb causal gate.

    Returns violation reason or None.
    Tier 1 & 2 (associational) cannot use causal verbs.
    """
    if epistemic_tier not in ("tier_1_assoc", "tier_2_adj_assoc"):
        return None

    sentence_lower = sentence.lower()
    words = sentence_lower.split()

    for i, word in enumerate(words):
        # Strip punctuation for matching
        clean_word = word.strip(".,!?;:()\"'")
        if clean_word in CAUSAL_VERBS:
            # Check negation window before the verb
            start = max(0, i - NEGATION_WINDOW)
            window = words[start:i]
            negations = {"not", "no", "never", "none", "neither", "nor", "cannot", "can't"}
            if any(w.strip(".,!?;:()\"'") in negations for w in window):
                continue  # Negated — allowed
            return (
                f"Causal verb '{clean_word}' used with "
                f"{epistemic_tier} evidence"
            )

    return None


def check_confounder_sensitivity(
    base_model: Dict[str, Any],
    controlled_model: Dict[str, Any],
) -> bool:
    """Collapse Rule: p2 > 0.05 OR sign flip OR effect shrink > 50%."""
    p1 = base_model.get("p_value")
    p2 = controlled_model.get("p_value")
    b1 = base_model.get("coefficient")
    b2 = controlled_model.get("coefficient")

    if p2 is not None and p2 > 0.05:
        return True

    if b1 is not None and b2 is not None:
        if b1 * b2 < 0:  # sign flip
            return True
        if abs(b2) < 0.5 * abs(b1):  # effect shrink > 50%
            return True

    return False


_DIRECTION_PAIRS = [
    ("increase", "decrease"), ("increases", "decreases"),
    ("improve", "worsen"), ("improves", "worsens"),
    ("enhance", "suppress"), ("higher", "lower"),
    ("positive", "negative"), ("benefit", "harm"),
]
_NEGATION_PHRASES = (
    "no effect", "no significant", "not significant", "no evidence",
    "failed to", "does not", "did not", "cannot", "inconsistent with",
    "no association", "no relationship",
)


def verify_entailment(
    claim: str,
    verbatim_abstract: str,
) -> str:
    """Three-way entailment: ENTAILED | CONTRADICTED | CITATION_OVERREACH.

    ENTAILED: high lexical overlap with the abstract.
    CONTRADICTED: topical overlap PLUS an explicit contradiction cue —
    an antonym direction pair (claim says increase, abstract says
    decrease) or a negation phrase (``no effect``, ``not significant``…).
    Low/no overlap alone is NOT a contradiction; it is CITATION_OVERREACH
    (the paper is unrelated or does not support this specific claim).
    """
    claim_lower = claim.lower()
    abstract_lower = verbatim_abstract.lower()

    claim_words = set(w.strip(".,!?;:") for w in claim_lower.split() if len(w) > 3)
    abstract_words = set(w.strip(".,!?;:") for w in abstract_lower.split() if len(w) > 3)

    overlap = claim_words & abstract_words
    overlap_ratio = len(overlap) / max(len(claim_words), 1)

    antonym_flip = any(
        (a in claim_lower and b in abstract_lower)
        or (b in claim_lower and a in abstract_lower)
        for a, b in _DIRECTION_PAIRS
    )
    negated = any(phrase in abstract_lower for phrase in _NEGATION_PHRASES)

    # Explicit contradiction cues trump overlap at any topical relevance.
    if overlap_ratio >= 0.15 and (antonym_flip or negated):
        return "CONTRADICTED"
    if overlap_ratio >= 0.5:
        return "ENTAILED"
    if overlap_ratio < 0.15:
        return "UNVERIFIED"
    return "CITATION_OVERREACH"


def null_result_terminal(
    methodology_valid: bool,
    effect_significant: bool,
) -> bool:
    """If methodology is valid but no significant effect -> NULL_RESULT_CONFIRMED."""
    return methodology_valid and not effect_significant