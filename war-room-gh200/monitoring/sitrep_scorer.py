#!/usr/bin/env python3
"""
SITREP Quality Scorer — heuristic scoring of War Room SITREPs.

Evaluates SITREP quality on 4 dimensions WITHOUT calling an LLM:
1. Grounding   — does the SITREP reference real symbols from the target payload?
2. Completeness — does it cover required sections (summary, findings, evidence)?
3. Specificity  — are claims specific (file paths, function names) vs generic?
4. Consistency  — does the Auditor's assessment match the findings?

Designed for Grace CPU cores 67-68 (LPDDR5X). No GPU needed.

Usage (library):
    from monitoring.sitrep_scorer import SitrepScorer
    scorer = SitrepScorer(target_symbols=["curl_easy_perform", "libssl"])
    score = scorer.score(sitrep_dict)
    print(f"Quality: {score.overall:.2f}")

Usage (standalone):
    python -m monitoring.sitrep_scorer --sitrep results/missions/WR-xxx/sitrep.json
"""

import argparse
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Weight constants — must sum to 1.0
# ---------------------------------------------------------------------------
_WEIGHT_GROUNDING = 0.35
_WEIGHT_COMPLETENESS = 0.25
_WEIGHT_SPECIFICITY = 0.25
_WEIGHT_CONSISTENCY = 0.15

# ---------------------------------------------------------------------------
# Regex patterns for specificity scoring
# ---------------------------------------------------------------------------

# High-specificity patterns
_RE_SNAKE_SYMBOL = re.compile(r'\b[a-z][a-z0-9]*(?:_[a-z0-9]+){2,}\b')  # word_word_word
_RE_CAMEL_SYMBOL = re.compile(r'\b[a-z][a-z0-9]*[A-Z][a-zA-Z0-9]{2,}\b')  # wordWord(min 3 caps tail)
_RE_FILE_PATH = re.compile(r'(?:^|[\s\'"`(,])(\./|/)[^\s\'"`),;]{3,}')
_RE_HEX_ADDR = re.compile(r'\b0x[0-9a-fA-F]{4,}\b')
_RE_CVE = re.compile(r'\bCVE-\d{4}-\d+\b', re.IGNORECASE)
_RE_LIB_VERSION = re.compile(r'\blib\w+\s+\d+\.\d+', re.IGNORECASE)

# Low-specificity (generic hedge) patterns
_RE_GENERIC_HEDGES = re.compile(
    r'\b(?:may be vulnerable|could potentially|might have|various|several|multiple'
    r'|some|certain|possibly|perhaps|generally|typically)\b',
    re.IGNORECASE,
)

# Symbol extraction: identifiers that look technical (3+ chars, underscore or camelCase)
_RE_TECH_TERM = re.compile(
    r'\b(?:[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+|[A-Z]{3,}|lib[a-zA-Z0-9.]+)\b'
)

# Payload section headers produced by extract.py format_summary()
_RE_SECTION_SYMBOLS = re.compile(
    r'^##\s+(?:Imported Symbols|Exported Symbols|Dynamic Symbols)',
    re.MULTILINE,
)
_RE_SECTION_LIBS = re.compile(
    r'^##\s+Shared Libraries',
    re.MULTILINE,
)
_RE_PAYLOAD_SYM_LINE = re.compile(r'^\s+(?:\[[^\]]+\]\s+\(\d+\):\s+)?([a-zA-Z_][a-zA-Z0-9_@.]+)')
_RE_PAYLOAD_LIB_LINE = re.compile(r'^\s+(lib[^\s]+\.so[^\s]*)')


# ---------------------------------------------------------------------------
# Data class
# ---------------------------------------------------------------------------

@dataclass
class SitrepScore:
    overall: float          # Weighted average (0.0–1.0)
    grounding: float        # 0.0–1.0
    completeness: float     # 0.0–1.0
    specificity: float      # 0.0–1.0
    consistency: float      # 0.0–1.0
    details: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Scorer
# ---------------------------------------------------------------------------

class SitrepScorer:
    """Heuristic SITREP quality scorer. No LLM required."""

    def __init__(
        self,
        target_symbols: list[str] | None = None,
        target_libs: list[str] | None = None,
        database_url: Optional[str] = None,
        version: str = "1.0",
    ) -> None:
        """
        Args:
            target_symbols: Known-good symbols from the target payload (for grounding).
            target_libs:     Known shared libraries from the target.
            database_url:    PostgreSQL URL for storing scores (psycopg2 DSN or URI).
            version:         Scorer version string written to sitrep_scores.scorer_version.
        """
        self.target_symbols: list[str] = [s.lower() for s in (target_symbols or [])]
        self.target_libs: list[str] = [l.lower() for l in (target_libs or [])]
        self.database_url = database_url
        self.version = version

        # Pre-build lookup sets for O(1) membership tests
        self._symbol_set: set[str] = set(self.target_symbols)
        self._lib_set: set[str] = set(self.target_libs)

        self._conn = None  # lazy psycopg2 connection

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def score(
        self,
        sitrep: dict,
        payload_text: Optional[str] = None,
    ) -> SitrepScore:
        """Score a SITREP dict on 4 dimensions.

        Args:
            sitrep:       Structured SITREP dict (as produced by SitrepPipeline.compile_sitrep).
            payload_text: Optional raw payload summary text (from extract.py format_summary)
                          used to extend symbol context for grounding.

        Returns:
            SitrepScore with per-dimension breakdown and details dict.
        """
        if not isinstance(sitrep, dict):
            logger.warning("sitrep_scorer: received non-dict input, returning zero scores")
            return SitrepScore(
                overall=0.0, grounding=0.0, completeness=0.0,
                specificity=0.0, consistency=0.0,
                details={"error": "input_not_dict"},
            )

        grounding_score, grounding_details = self._score_grounding(sitrep, payload_text)
        completeness_score, completeness_details = self._score_completeness(sitrep)
        specificity_score, specificity_details = self._score_specificity(sitrep)
        consistency_score, consistency_details = self._score_consistency(sitrep)

        overall = (
            _WEIGHT_GROUNDING    * grounding_score
            + _WEIGHT_COMPLETENESS * completeness_score
            + _WEIGHT_SPECIFICITY  * specificity_score
            + _WEIGHT_CONSISTENCY  * consistency_score
        )
        overall = max(0.0, min(1.0, overall))

        return SitrepScore(
            overall=round(overall, 4),
            grounding=round(grounding_score, 4),
            completeness=round(completeness_score, 4),
            specificity=round(specificity_score, 4),
            consistency=round(consistency_score, 4),
            details={
                "grounding": grounding_details,
                "completeness": completeness_details,
                "specificity": specificity_details,
                "consistency": consistency_details,
            },
        )

    def store_score(self, mission_id: str, score: SitrepScore) -> None:
        """Insert score into the sitrep_scores table.

        Args:
            mission_id: Mission UUID (FK to missions.mission_id).
            score:       SitrepScore result from .score().
        """
        try:
            import psycopg2  # type: ignore

            if self._conn is None or self._conn.closed:
                self._conn = psycopg2.connect(self.database_url)
                self._conn.autocommit = True

            with self._conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sitrep_scores
                        (mission_id, overall_score, grounding_score, completeness_score,
                         specificity_score, consistency_score, scorer_version)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        mission_id,
                        score.overall,
                        score.grounding,
                        score.completeness,
                        score.specificity,
                        score.consistency,
                        self.version,
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            logger.error("sitrep_scorer: failed to store score for %s: %s", mission_id, exc)

    def load_target_context(self, payload_path: str) -> None:
        """Load symbol and library context from a payload.txt file.

        Parses the text summary produced by extract.py format_summary() and
        populates self.target_symbols / self.target_libs.

        Args:
            payload_path: Path to the payload summary text file.
        """
        try:
            text = Path(payload_path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.error("sitrep_scorer: cannot read payload file %s: %s", payload_path, exc)
            return

        symbols: list[str] = []
        libs: list[str] = []

        # Track which section we're currently in
        current_section: Optional[str] = None

        for line in text.splitlines():
            stripped = line.strip()

            # Detect section headers
            if stripped.startswith("## "):
                header = stripped[3:]
                if any(kw in header for kw in ("Imported Symbols", "Exported Symbols", "Dynamic Symbols")):
                    current_section = "symbols"
                elif "Shared Libraries" in header:
                    current_section = "libs"
                else:
                    current_section = None
                continue

            if not stripped or stripped.startswith("#"):
                if stripped.startswith("# "):
                    current_section = None  # Top-level section resets
                continue

            if current_section == "symbols":
                # Lines look like:
                #   [curl] (42): curl_easy_perform, curl_easy_init, ...
                # or plain symbol lines:
                #   curl_easy_perform
                #   ... and N more
                if stripped.startswith("..."):
                    continue
                # Extract comma-separated symbols after "]: " if grouped
                if "]" in stripped and ":" in stripped:
                    after_colon = stripped.split(":", 1)[1]
                    for sym in after_colon.split(","):
                        sym = sym.strip()
                        if sym:
                            symbols.append(sym.lower())
                else:
                    sym = stripped.split()[0] if stripped.split() else ""
                    if sym and re.match(r'^[a-zA-Z_][a-zA-Z0-9_@.]*$', sym):
                        symbols.append(sym.lower())

            elif current_section == "libs":
                # Lines look like:
                #   libssl.so.3
                #   libcurl.so.4
                if stripped.startswith("..."):
                    continue
                lib = stripped.split()[0] if stripped.split() else ""
                if lib:
                    libs.append(lib.lower())

        self.target_symbols = list(dict.fromkeys(self.target_symbols + symbols))
        self.target_libs = list(dict.fromkeys(self.target_libs + libs))
        self._symbol_set = set(self.target_symbols)
        self._lib_set = set(self.target_libs)

        logger.info(
            "sitrep_scorer: loaded %d symbols, %d libs from %s",
            len(symbols), len(libs), payload_path,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_sitrep_text(sitrep: dict) -> str:
        """Collect all prose text from a SITREP into a single string."""
        parts: list[str] = []

        # Top-level text fields
        for key in ("executive_summary", "target"):
            val = sitrep.get(key)
            if val and isinstance(val, str):
                parts.append(val)

        # findings list — each item has a 'content' field (from SitrepPipeline)
        for finding in sitrep.get("findings", []) or []:
            if isinstance(finding, dict):
                content = finding.get("content") or finding.get("description") or ""
                if content:
                    parts.append(content)
            elif isinstance(finding, str):
                parts.append(finding)

        # auditor_assessment
        assessment = sitrep.get("auditor_assessment")
        if isinstance(assessment, dict):
            content = assessment.get("content") or ""
            if content:
                parts.append(content)
        elif isinstance(assessment, str):
            parts.append(assessment)

        return " ".join(parts)

    def _score_grounding(
        self,
        sitrep: dict,
        payload_text: Optional[str] = None,
    ) -> tuple[float, dict]:
        """Check whether the SITREP references real symbols from the target.

        Returns:
            (score, details_dict)
        """
        text = self._extract_sitrep_text(sitrep)

        # If payload_text supplied, augment our symbol/lib sets on-the-fly
        # (without mutating instance state — build a local extended set)
        extended_symbols = set(self._symbol_set)
        extended_libs = set(self._lib_set)

        if payload_text:
            # Quick extraction: grab all identifier-like tokens from the payload
            for tok in _RE_TECH_TERM.findall(payload_text):
                extended_symbols.add(tok.lower())
            for lib in _RE_PAYLOAD_LIB_LINE.findall(payload_text):
                extended_libs.add(lib.lower())

        if not extended_symbols and not extended_libs:
            # No reference context — can't evaluate grounding, give partial credit
            return 0.5, {
                "note": "no_target_context",
                "matched": [],
                "hallucinated": [],
                "total_claims": 0,
            }

        # Extract all technical terms claimed in the SITREP
        claimed_terms = set(
            tok.lower() for tok in _RE_TECH_TERM.findall(text)
            if len(tok) >= 4
        )

        matched: list[str] = []
        hallucinated: list[str] = []

        for term in claimed_terms:
            if term in extended_symbols or term in extended_libs:
                matched.append(term)
            else:
                # Only count as hallucination if it looks like a specific symbol
                # (has underscore or is a known-looking lib reference)
                if "_" in term or term.startswith("lib"):
                    hallucinated.append(term)

        total_claims = len(claimed_terms) or 1
        base_score = len(matched) / total_claims

        # Hallucination penalty: each hallucinated term reduces score slightly
        # Cap penalty at 0.4 so a single stray term doesn't zero out everything
        hallucination_ratio = len(hallucinated) / max(len(claimed_terms), 1)
        penalty = min(0.4, hallucination_ratio * 0.5)

        score = max(0.0, min(1.0, base_score - penalty))

        return score, {
            "matched": sorted(matched)[:20],
            "hallucinated": sorted(hallucinated)[:20],
            "total_claims": len(claimed_terms),
            "base_score": round(base_score, 4),
            "penalty": round(penalty, 4),
        }

    def _score_completeness(self, sitrep: dict) -> tuple[float, dict]:
        """Check that the SITREP covers all required structural fields.

        Returns:
            (score, details_dict)
        """
        present: list[str] = []
        missing: list[str] = []

        def _check(key: str, label: str, weight: float, predicate=None) -> float:
            val = sitrep.get(key)
            if val is None:
                missing.append(label)
                return 0.0
            if predicate is not None:
                ok = predicate(val)
            else:
                ok = bool(val)
            if ok:
                present.append(label)
                return weight
            missing.append(label)
            return 0.0

        accumulated = 0.0
        accumulated += _check("executive_summary", "executive_summary", 0.15)
        accumulated += _check("findings", "findings_list", 0.20, lambda v: isinstance(v, list) and len(v) > 0)
        accumulated += _check(
            "findings", "findings_with_confidence", 0.15,
            lambda v: isinstance(v, list) and any(
                (isinstance(f, dict) and (f.get("confidence", 0) or 0) > 0)
                for f in v
            ),
        )
        accumulated += _check(
            "auditor_assessment", "auditor_assessment", 0.20,
            lambda v: bool(v) and (isinstance(v, (dict, str))),
        )
        accumulated += _check("metadata", "metadata", 0.10, lambda v: isinstance(v, dict) and len(v) > 0)
        accumulated += _check("target", "target_name", 0.10, lambda v: isinstance(v, str) and len(v) > 0)
        accumulated += _check(
            "verdict", "verdict", 0.10,
            lambda v: isinstance(v, str) and v.upper() in ("PASS", "FAIL"),
        )

        score = max(0.0, min(1.0, accumulated))
        return score, {"present": present, "missing": missing}

    def _score_specificity(self, sitrep: dict) -> tuple[float, dict]:
        """Measure whether claims are specific rather than generic hedges.

        Returns:
            (score, details_dict)
        """
        text = self._extract_sitrep_text(sitrep)

        if not text.strip():
            return 0.0, {"specific_terms": 0, "generic_terms": 0, "examples": []}

        specific_count = 0
        examples: list[str] = []

        def _count_and_sample(pattern: re.Pattern, label: str) -> int:
            matches = pattern.findall(text)
            count = len(matches)
            if count and len(examples) < 8:
                sample = str(matches[0]).strip()[:80]
                examples.append(f"{label}: {sample}")
            return count

        specific_count += _count_and_sample(_RE_SNAKE_SYMBOL, "snake_symbol")
        specific_count += _count_and_sample(_RE_CAMEL_SYMBOL, "camel_symbol")
        specific_count += _count_and_sample(_RE_FILE_PATH, "file_path")
        specific_count += _count_and_sample(_RE_HEX_ADDR, "hex_addr")
        specific_count += _count_and_sample(_RE_CVE, "cve")
        specific_count += _count_and_sample(_RE_LIB_VERSION, "lib_version")

        generic_terms = _RE_GENERIC_HEDGES.findall(text)
        generic_count = len(generic_terms)

        total = specific_count + generic_count
        if total == 0:
            # Some text but no identifiable patterns — mildly penalise
            score = 0.3
        else:
            score = specific_count / total

        return max(0.0, min(1.0, score)), {
            "specific_terms": specific_count,
            "generic_terms": generic_count,
            "examples": examples,
        }

    def _score_consistency(self, sitrep: dict) -> tuple[float, dict]:
        """Check whether the Auditor verdict aligns with the evidence.

        Returns:
            (score, details_dict)
        """
        accumulated = 0.0
        verdict_score_match = False
        findings_align = False
        round_count_ok = False

        verdict = (sitrep.get("verdict") or "").upper()
        auditor_score = None

        assessment = sitrep.get("auditor_assessment")
        if isinstance(assessment, dict):
            auditor_score = assessment.get("score")

        # Fall back to top-level score field
        if auditor_score is None:
            auditor_score = sitrep.get("score")

        # Convert to float safely
        try:
            auditor_score = float(auditor_score) if auditor_score is not None else None
        except (TypeError, ValueError):
            auditor_score = None

        # --- Criterion 1: verdict matches numeric score (0.5 weight) ---
        if verdict and auditor_score is not None:
            if verdict == "PASS" and auditor_score >= 0.75:
                verdict_score_match = True
                accumulated += 0.5
            elif verdict == "FAIL" and auditor_score < 0.75:
                verdict_score_match = True
                accumulated += 0.5
            # else: mismatch — no credit

        # --- Criterion 2: PASS verdict requires at least one finding (0.3 weight) ---
        findings = sitrep.get("findings") or []
        findings_count = len(findings) if isinstance(findings, list) else 0

        if verdict == "PASS" and findings_count >= 1:
            findings_align = True
            accumulated += 0.3
        elif verdict == "FAIL":
            # FAIL is consistent regardless of finding count
            findings_align = True
            accumulated += 0.3
        elif verdict == "" or verdict is None:
            # No verdict: partial credit
            accumulated += 0.1

        # --- Criterion 3: round count is reasonable (0.2 weight) ---
        rounds = sitrep.get("rounds_count") or sitrep.get("transcript_rounds") or 0
        try:
            rounds = int(rounds)
        except (TypeError, ValueError):
            rounds = 0

        if 1 <= rounds <= 5:
            round_count_ok = True
            accumulated += 0.2
        elif rounds > 5:
            # More rounds than max — partial credit (debate ran long but completed)
            round_count_ok = False
            accumulated += 0.05

        score = max(0.0, min(1.0, accumulated))

        return score, {
            "verdict": verdict,
            "auditor_score": auditor_score,
            "verdict_score_match": verdict_score_match,
            "findings_align": findings_align,
            "round_count_ok": round_count_ok,
            "findings_count": findings_count,
            "rounds": rounds,
        }


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Score a War Room SITREP JSON file on 4 quality dimensions.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m monitoring.sitrep_scorer --sitrep results/missions/WR-001/sitrep.json
  python -m monitoring.sitrep_scorer --sitrep sitrep.json --payload payload.txt --json
  python -m monitoring.sitrep_scorer --sitrep sitrep.json --db-url postgresql://hekaton@localhost:5470/hekaton
        """,
    )
    parser.add_argument("--sitrep", required=True, help="Path to SITREP JSON file")
    parser.add_argument("--payload", help="Path to target payload.txt for grounding context")
    parser.add_argument("--db-url", help="PostgreSQL URL for storing scores")
    parser.add_argument("--json", action="store_true", help="Output result as JSON")
    parser.add_argument("--mission-id", help="Mission ID for DB storage (read from SITREP if omitted)")
    return parser


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    parser = _build_parser()
    args = parser.parse_args()

    sitrep_path = Path(args.sitrep)
    if not sitrep_path.exists():
        parser.error(f"SITREP file not found: {sitrep_path}")

    try:
        sitrep = json.loads(sitrep_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        parser.error(f"Cannot read SITREP: {exc}")

    scorer = SitrepScorer(database_url=args.db_url)

    if args.payload:
        scorer.load_target_context(args.payload)

    result = scorer.score(sitrep)

    if args.json:
        output = {
            "overall": result.overall,
            "grounding": result.grounding,
            "completeness": result.completeness,
            "specificity": result.specificity,
            "consistency": result.consistency,
            "details": result.details,
        }
        print(json.dumps(output, indent=2))
    else:
        print(f"SITREP Quality Score: {result.overall:.2f}")
        print(f"  Grounding:    {result.grounding:.2f}")
        print(f"  Completeness: {result.completeness:.2f}")
        print(f"  Specificity:  {result.specificity:.2f}")
        print(f"  Consistency:  {result.consistency:.2f}")

    if args.db_url:
        mission_id = args.mission_id or sitrep.get("mission_id")
        if mission_id:
            scorer.store_score(mission_id, result)
            logger.info("Score stored for mission %s", mission_id)
        else:
            logger.warning("--mission-id not supplied and SITREP has no mission_id; score not stored")


if __name__ == "__main__":
    main()
