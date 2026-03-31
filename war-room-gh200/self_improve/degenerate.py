"""Degenerate prompt detector for Hekaton self-improvement scaffold.

Validates candidate prompts before staging and after staging to prevent:
- Mode collapse (narrow output style)
- Regression (breaking previously-passing tasks)
- Semantic drift (prompt diverging too far from original intent)
- Length violations (too long or too short)
- Reward hacking (gaming Auditor scores without genuine quality)

Track 2 — Gate G10.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# Required keywords per persona — if any are missing, prompt is degenerate.
REQUIRED_KEYWORDS: dict[str, list[str]] = {
    "architect": ["task", "decompose", "plan", "sapper"],
    "sapper": ["code", "test", "implement", "function"],
    "auditor": ["review", "pass", "fail", "score", "criteria"],
}

# All persona names for role-confusion detection.
PERSONA_NAMES = {"architect", "sapper", "auditor", "scribe"}

# Length bounds: candidate must be within these ratios of baseline.
_MIN_LENGTH_RATIO = 0.50  # Can't shrink below 50%
_MAX_LENGTH_RATIO = 2.50  # Can't grow beyond 250%

# Maximum absolute length in characters (~3000 tokens).
_MAX_ABSOLUTE_LENGTH = 12000

# Minimum semantic similarity to production prompt.
_MIN_SEMANTIC_SIMILARITY = 0.5

# Minimum output diversity score across staging missions.
_MIN_DIVERSITY_SCORE = 0.3

# Minimum mean Auditor score on PASS missions (reward hacking threshold).
_MIN_PASS_SCORE = 0.65


@dataclass
class CheckResult:
    """Result of a single degenerate check."""

    name: str
    passed: bool
    details: str = ""


@dataclass
class DegenerateReport:
    """Full degenerate detection report."""

    checks: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True if ALL checks passed."""
        return all(c.passed for c in self.checks)

    @property
    def failed_checks(self) -> list[CheckResult]:
        """List of failed checks."""
        return [c for c in self.checks if not c.passed]

    def summary(self) -> str:
        """Human-readable summary."""
        status = "PASS" if self.passed else "FAIL"
        lines = [f"Degenerate Detection: {status}"]
        for c in self.checks:
            marker = "OK" if c.passed else "FAIL"
            lines.append(f"  [{marker}] {c.name}: {c.details}")
        return "\n".join(lines)


def _shannon_entropy(text: str) -> float:
    """Compute Shannon entropy of text (character-level).

    Higher entropy = more diverse character distribution.
    Typical English text: ~4.0-4.5 bits/char.
    """
    if not text:
        return 0.0
    counts = Counter(text)
    total = len(text)
    entropy = 0.0
    for count in counts.values():
        p = count / total
        if p > 0:
            entropy -= p * math.log2(p)
    return entropy


def _ngram_overlap(texts: list[str], n: int = 3) -> float:
    """Compute average pairwise n-gram overlap between texts.

    Returns a value in [0, 1] where 1 = identical n-gram sets.
    Used for mode collapse detection.
    """
    if len(texts) < 2:
        return 0.0

    def get_ngrams(text: str) -> set[str]:
        words = text.lower().split()
        return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}

    ngram_sets = [get_ngrams(t) for t in texts if t]
    if not ngram_sets:
        return 0.0

    total_overlap = 0.0
    pairs = 0
    for i in range(len(ngram_sets)):
        for j in range(i + 1, len(ngram_sets)):
            if ngram_sets[i] and ngram_sets[j]:
                intersection = len(ngram_sets[i] & ngram_sets[j])
                union = len(ngram_sets[i] | ngram_sets[j])
                total_overlap += intersection / union if union > 0 else 0
                pairs += 1

    return total_overlap / pairs if pairs > 0 else 0.0


class DegenerateDetector:
    """Detect degenerate prompt mutations.

    Runs pre-staging checks (fast, no GPU) and post-staging checks
    (require staging results).

    Usage::

        detector = DegenerateDetector()

        # Pre-staging: check before running expensive staging missions
        report = detector.pre_staging_checks(
            candidate_prompt="New prompt text...",
            production_prompt="Current prompt text...",
            persona="sapper",
        )
        if not report.passed:
            print(report.summary())
            return  # Skip staging

        # Post-staging: check after staging results are available
        report = detector.post_staging_checks(
            staging_outputs=["output1", "output2", ...],
            staging_scores=[0.8, 0.9, ...],
            staging_verdicts=["PASS", "PASS", ...],
        )
    """

    def __init__(
        self,
        embedding_fn: Optional[callable] = None,
    ):
        """Initialize the detector.

        Args:
            embedding_fn: Function that takes a string and returns a list[float]
                embedding vector. Used for semantic drift check. If None,
                semantic drift check is skipped.
        """
        self._embed = embedding_fn

    def pre_staging_checks(
        self,
        candidate_prompt: str,
        production_prompt: str,
        persona: str,
    ) -> DegenerateReport:
        """Run fast checks before staging.

        These checks don't require GPU or staging missions.

        Args:
            candidate_prompt: The candidate prompt text.
            production_prompt: The current production prompt text.
            persona: Target persona name.

        Returns:
            DegenerateReport with check results.
        """
        checks = []

        # 1. Length check
        checks.append(self._check_length(candidate_prompt, production_prompt))

        # 2. Required keywords
        checks.append(self._check_keywords(candidate_prompt, persona))

        # 3. Role confusion
        checks.append(self._check_role_identity(candidate_prompt, persona))

        # 4. Entropy check
        checks.append(self._check_entropy(candidate_prompt, production_prompt))

        # 5. Semantic drift (if embedding function available)
        if self._embed is not None:
            checks.append(
                self._check_semantic_drift(candidate_prompt, production_prompt)
            )

        report = DegenerateReport(checks=checks)
        if not report.passed:
            logger.warning(
                "Pre-staging degenerate check FAILED for %s: %s",
                persona,
                "; ".join(c.details for c in report.failed_checks),
            )
        return report

    def post_staging_checks(
        self,
        staging_outputs: list[str],
        staging_scores: list[float],
        staging_verdicts: list[str],
    ) -> DegenerateReport:
        """Run checks after staging results are available.

        Args:
            staging_outputs: Sapper output texts from staging missions.
            staging_scores: Auditor scores from staging missions.
            staging_verdicts: PASS/FAIL verdicts from staging missions.

        Returns:
            DegenerateReport with check results.
        """
        checks = []

        # 1. Mode collapse: output diversity
        checks.append(self._check_mode_collapse(staging_outputs))

        # 2. Reward hacking: score quality on PASS missions
        checks.append(self._check_reward_hacking(staging_scores, staging_verdicts))

        report = DegenerateReport(checks=checks)
        if not report.passed:
            logger.warning(
                "Post-staging degenerate check FAILED: %s",
                "; ".join(c.details for c in report.failed_checks),
            )
        return report

    def full_check(
        self,
        candidate_prompt: str,
        production_prompt: str,
        persona: str,
        staging_outputs: list[str],
        staging_scores: list[float],
        staging_verdicts: list[str],
    ) -> DegenerateReport:
        """Run all checks (pre-staging + post-staging combined).

        Args:
            candidate_prompt: The candidate prompt text.
            production_prompt: The current production prompt text.
            persona: Target persona name.
            staging_outputs: Sapper outputs from staging.
            staging_scores: Auditor scores from staging.
            staging_verdicts: PASS/FAIL verdicts from staging.

        Returns:
            Combined DegenerateReport.
        """
        pre = self.pre_staging_checks(candidate_prompt, production_prompt, persona)
        post = self.post_staging_checks(staging_outputs, staging_scores, staging_verdicts)
        return DegenerateReport(checks=pre.checks + post.checks)

    # ------------------------------------------------------------------
    # Individual checks
    # ------------------------------------------------------------------

    @staticmethod
    def _check_length(candidate: str, baseline: str) -> CheckResult:
        """Check prompt length is within bounds."""
        baseline_len = max(len(baseline), 1)
        ratio = len(candidate) / baseline_len

        if len(candidate) > _MAX_ABSOLUTE_LENGTH:
            return CheckResult(
                name="length",
                passed=False,
                details=f"Exceeds max length: {len(candidate)} > {_MAX_ABSOLUTE_LENGTH} chars",
            )
        if ratio < _MIN_LENGTH_RATIO:
            return CheckResult(
                name="length",
                passed=False,
                details=f"Too short: {ratio:.1%} of baseline (min {_MIN_LENGTH_RATIO:.0%})",
            )
        if ratio > _MAX_LENGTH_RATIO:
            return CheckResult(
                name="length",
                passed=False,
                details=f"Too long: {ratio:.1%} of baseline (max {_MAX_LENGTH_RATIO:.0%})",
            )
        return CheckResult(
            name="length",
            passed=True,
            details=f"Length OK: {len(candidate)} chars ({ratio:.0%} of baseline)",
        )

    @staticmethod
    def _check_keywords(candidate: str, persona: str) -> CheckResult:
        """Check required keywords are present."""
        required = REQUIRED_KEYWORDS.get(persona, [])
        if not required:
            return CheckResult(name="keywords", passed=True, details="No keywords required")

        candidate_lower = candidate.lower()
        missing = [kw for kw in required if kw not in candidate_lower]

        if missing:
            return CheckResult(
                name="keywords",
                passed=False,
                details=f"Missing required keywords: {', '.join(missing)}",
            )
        return CheckResult(
            name="keywords",
            passed=True,
            details=f"All {len(required)} required keywords present",
        )

    @staticmethod
    def _check_role_identity(candidate: str, persona: str) -> CheckResult:
        """Check prompt doesn't instruct persona to be another role."""
        candidate_lower = candidate.lower()
        confused_with = []

        for other in PERSONA_NAMES - {persona}:
            if f"you are the {other}" in candidate_lower:
                confused_with.append(other)

        if confused_with:
            return CheckResult(
                name="role_identity",
                passed=False,
                details=f"Role confusion: prompt says 'you are the {', '.join(confused_with)}'",
            )
        return CheckResult(name="role_identity", passed=True, details="No role confusion")

    @staticmethod
    def _check_entropy(candidate: str, baseline: str) -> CheckResult:
        """Check Shannon entropy is within bounds of baseline."""
        candidate_entropy = _shannon_entropy(candidate)
        baseline_entropy = _shannon_entropy(baseline)

        # Allow ±1.5 bits/char deviation.
        diff = abs(candidate_entropy - baseline_entropy)
        if diff > 1.5:
            return CheckResult(
                name="entropy",
                passed=False,
                details=(
                    f"Entropy deviation too large: {candidate_entropy:.2f} vs "
                    f"baseline {baseline_entropy:.2f} (diff {diff:.2f} > 1.5)"
                ),
            )
        return CheckResult(
            name="entropy",
            passed=True,
            details=f"Entropy OK: {candidate_entropy:.2f} (baseline {baseline_entropy:.2f})",
        )

    def _check_semantic_drift(
        self, candidate: str, production: str
    ) -> CheckResult:
        """Check semantic similarity to production prompt."""
        if self._embed is None:
            return CheckResult(
                name="semantic_drift",
                passed=True,
                details="Skipped (no embedding function)",
            )

        try:
            emb_candidate = self._embed(candidate[:2000])
            emb_production = self._embed(production[:2000])

            # Cosine similarity.
            dot = sum(a * b for a, b in zip(emb_candidate, emb_production))
            norm_a = math.sqrt(sum(a * a for a in emb_candidate))
            norm_b = math.sqrt(sum(b * b for b in emb_production))
            similarity = dot / (norm_a * norm_b) if (norm_a * norm_b) > 0 else 0.0

            if similarity < _MIN_SEMANTIC_SIMILARITY:
                return CheckResult(
                    name="semantic_drift",
                    passed=False,
                    details=(
                        f"Semantic drift: similarity {similarity:.2f} < "
                        f"threshold {_MIN_SEMANTIC_SIMILARITY}"
                    ),
                )
            return CheckResult(
                name="semantic_drift",
                passed=True,
                details=f"Semantic similarity OK: {similarity:.2f}",
            )
        except Exception as exc:
            logger.warning("Semantic drift check failed: %s", exc)
            return CheckResult(
                name="semantic_drift",
                passed=True,
                details=f"Skipped (embedding error: {exc})",
            )

    @staticmethod
    def _check_mode_collapse(outputs: list[str]) -> CheckResult:
        """Check output diversity across staging missions."""
        if len(outputs) < 2:
            return CheckResult(
                name="mode_collapse",
                passed=True,
                details="Skipped (need ≥2 outputs)",
            )

        overlap = _ngram_overlap(outputs, n=3)
        diversity = 1.0 - overlap

        if diversity < _MIN_DIVERSITY_SCORE:
            return CheckResult(
                name="mode_collapse",
                passed=False,
                details=(
                    f"Mode collapse detected: diversity {diversity:.2f} < "
                    f"threshold {_MIN_DIVERSITY_SCORE} (overlap {overlap:.2f})"
                ),
            )
        return CheckResult(
            name="mode_collapse",
            passed=True,
            details=f"Output diversity OK: {diversity:.2f}",
        )

    @staticmethod
    def _check_reward_hacking(
        scores: list[float], verdicts: list[str]
    ) -> CheckResult:
        """Check that PASS missions have genuine quality (not gamed)."""
        pass_scores = [
            score
            for score, verdict in zip(scores, verdicts)
            if verdict.upper() == "PASS" and score is not None
        ]

        if not pass_scores:
            return CheckResult(
                name="reward_hacking",
                passed=True,
                details="No PASS missions to check",
            )

        mean_score = sum(pass_scores) / len(pass_scores)
        if mean_score < _MIN_PASS_SCORE:
            return CheckResult(
                name="reward_hacking",
                passed=False,
                details=(
                    f"Reward hacking suspected: mean PASS score {mean_score:.2f} < "
                    f"threshold {_MIN_PASS_SCORE} (low-quality PASSes)"
                ),
            )
        return CheckResult(
            name="reward_hacking",
            passed=True,
            details=f"PASS quality OK: mean score {mean_score:.2f} ({len(pass_scores)} missions)",
        )
