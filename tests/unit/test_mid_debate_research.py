"""Unit tests for war-room-gh200/formations/mid_debate_research.py.

Tests cover the pure logic helpers (should_research, extract_error_pattern,
build_research_query, ResearchBudget) and the async mid_debate_research
orchestrator with mocked Gemini.

No live network calls are made — all Gemini/litellm calls are patched.

Test coverage:
    TestResearchBudget
        - test_gemini_exhausted_false_below_limit
        - test_gemini_exhausted_true_at_limit
        - test_web_exhausted_false_below_limit
        - test_web_exhausted_true_at_limit
        - test_same_error_as_before_false_when_empty
        - test_same_error_as_before_true_after_record
        - test_same_error_as_before_false_different_pattern

    TestShouldResearch
        - test_skip_on_pass
        - test_skip_on_improving_score
        - test_trigger_on_fail_no_prev_score
        - test_trigger_on_fail_score_not_improving
        - test_skip_when_both_budgets_exhausted
        - test_trigger_when_only_web_exhausted
        - test_trigger_when_only_gemini_exhausted
        - test_skip_improving_by_small_margin_still_researches

    TestExtractErrorPattern
        - test_module_not_found
        - test_import_error
        - test_attribute_error
        - test_type_error
        - test_syntax_error
        - test_name_error
        - test_value_error
        - test_assertion_error
        - test_runtime_error
        - test_fail_test_line
        - test_fallback_first_100_chars
        - test_first_match_wins

    TestBuildResearchQuery
        - test_contains_task
        - test_contains_language
        - test_contains_error_snippet
        - test_contains_auditor_feedback
        - test_contains_files
        - test_truncates_long_test_output
        - test_empty_files_shows_none
        - test_max_files_count

    TestMidDebateResearch
        - test_returns_none_when_passing
        - test_returns_none_when_score_improving
        - test_returns_advisory_from_gemini
        - test_advisory_label_gemini
        - test_advisory_label_web_on_escalation
        - test_returns_none_when_budget_exhausted
        - test_escalates_to_web_on_same_error
        - test_gemini_exhausted_falls_back_to_web
        - test_returns_none_when_all_empty
        - test_budget_incremented_on_gemini_call
        - test_budget_incremented_on_web_call
        - test_no_advisory_on_improving_score
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from formations.mid_debate_research import (
    MAX_GEMINI_CALLS,
    MAX_WEB_CALLS,
    ResearchBudget,
    build_research_query,
    extract_error_pattern,
    mid_debate_research,
    should_research,
)


# ---------------------------------------------------------------------------
# ResearchBudget
# ---------------------------------------------------------------------------


class TestResearchBudget:
    def test_gemini_exhausted_false_below_limit(self):
        budget = ResearchBudget(gemini_calls=MAX_GEMINI_CALLS - 1)
        assert not budget.gemini_exhausted

    def test_gemini_exhausted_true_at_limit(self):
        budget = ResearchBudget(gemini_calls=MAX_GEMINI_CALLS)
        assert budget.gemini_exhausted

    def test_web_exhausted_false_below_limit(self):
        budget = ResearchBudget(web_calls=MAX_WEB_CALLS - 1)
        assert not budget.web_exhausted

    def test_web_exhausted_true_at_limit(self):
        budget = ResearchBudget(web_calls=MAX_WEB_CALLS)
        assert budget.web_exhausted

    def test_same_error_as_before_false_when_empty(self):
        budget = ResearchBudget()
        assert not budget.same_error_as_before("ModuleNotFoundError: No module named 'foo'")

    def test_same_error_as_before_true_after_record(self):
        budget = ResearchBudget()
        pattern = "ModuleNotFoundError: No module named 'foo'"
        budget.previous_error_patterns.append(pattern)
        assert budget.same_error_as_before(pattern)

    def test_same_error_as_before_false_different_pattern(self):
        budget = ResearchBudget()
        budget.previous_error_patterns.append("ModuleNotFoundError: No module named 'foo'")
        assert not budget.same_error_as_before("TypeError: expected str not int")


# ---------------------------------------------------------------------------
# should_research
# ---------------------------------------------------------------------------


class TestShouldResearch:
    def _fresh_budget(self) -> ResearchBudget:
        return ResearchBudget()

    def test_skip_on_pass(self):
        assert not should_research(
            score=0.9, prev_score=None, exit_code=0, budget=self._fresh_budget()
        )

    def test_pass_boundary_exact_075(self):
        """Score exactly 0.75 with exit_code=0 is a pass."""
        assert not should_research(
            score=0.75, prev_score=None, exit_code=0, budget=self._fresh_budget()
        )

    def test_trigger_when_exit_code_0_but_score_low(self):
        """Exit code 0 but score < 0.75 should still research."""
        assert should_research(
            score=0.5, prev_score=None, exit_code=0, budget=self._fresh_budget()
        )

    def test_skip_on_improving_score(self):
        """Score improved by more than 0.1 — progress being made."""
        assert not should_research(
            score=0.6, prev_score=0.4, exit_code=1, budget=self._fresh_budget()
        )

    def test_trigger_on_fail_no_prev_score(self):
        assert should_research(
            score=0.3, prev_score=None, exit_code=1, budget=self._fresh_budget()
        )

    def test_trigger_on_fail_score_not_improving(self):
        """Score unchanged — research should trigger."""
        assert should_research(
            score=0.3, prev_score=0.3, exit_code=1, budget=self._fresh_budget()
        )

    def test_skip_when_both_budgets_exhausted(self):
        budget = ResearchBudget(
            gemini_calls=MAX_GEMINI_CALLS, web_calls=MAX_WEB_CALLS
        )
        assert not should_research(
            score=0.1, prev_score=None, exit_code=1, budget=budget
        )

    def test_trigger_when_only_web_exhausted(self):
        """Gemini still available — research should proceed."""
        budget = ResearchBudget(gemini_calls=0, web_calls=MAX_WEB_CALLS)
        assert should_research(
            score=0.1, prev_score=None, exit_code=1, budget=budget
        )

    def test_trigger_when_only_gemini_exhausted(self):
        """Web still available — research should proceed."""
        budget = ResearchBudget(gemini_calls=MAX_GEMINI_CALLS, web_calls=0)
        assert should_research(
            score=0.1, prev_score=None, exit_code=1, budget=budget
        )

    def test_skip_improving_by_exactly_0_1_boundary(self):
        """score > prev_score + 0.1 triggers skip; exactly +0.1 does not."""
        # prev=0.3, score=0.4 → delta=0.1 exactly → not > 0.1 → should research
        assert should_research(
            score=0.4, prev_score=0.3, exit_code=1, budget=self._fresh_budget()
        )

    def test_skip_improving_by_more_than_0_1(self):
        # prev=0.3, score=0.41 → delta=0.11 → > 0.1 → skip
        assert not should_research(
            score=0.41, prev_score=0.3, exit_code=1, budget=self._fresh_budget()
        )


# ---------------------------------------------------------------------------
# extract_error_pattern
# ---------------------------------------------------------------------------


class TestExtractErrorPattern:
    def test_module_not_found(self):
        out = "Traceback:\nModuleNotFoundError: No module named 'requests'\n"
        pat = extract_error_pattern(out)
        assert "ModuleNotFoundError" in pat
        assert "requests" in pat

    def test_import_error(self):
        out = "ImportError: cannot import name 'Session' from 'requests'\n"
        pat = extract_error_pattern(out)
        assert "ImportError" in pat

    def test_attribute_error(self):
        out = "AttributeError: 'NoneType' object has no attribute 'get'\n"
        pat = extract_error_pattern(out)
        assert "AttributeError" in pat

    def test_type_error(self):
        out = "TypeError: unsupported operand type(s) for +\n"
        pat = extract_error_pattern(out)
        assert "TypeError" in pat

    def test_syntax_error(self):
        out = "SyntaxError: invalid syntax (line 42)\n"
        pat = extract_error_pattern(out)
        assert "SyntaxError" in pat

    def test_name_error(self):
        out = "NameError: name 'foo' is not defined\n"
        pat = extract_error_pattern(out)
        assert "NameError" in pat

    def test_value_error(self):
        out = "ValueError: invalid literal for int() with base 10: 'abc'\n"
        pat = extract_error_pattern(out)
        assert "ValueError" in pat

    def test_assertion_error(self):
        out = "AssertionError: expected 1 got 2\n"
        pat = extract_error_pattern(out)
        assert "AssertionError" in pat

    def test_runtime_error(self):
        out = "RuntimeError: CUDA out of memory\n"
        pat = extract_error_pattern(out)
        assert "RuntimeError" in pat

    def test_fail_test_line(self):
        out = "FAIL tests/test_api.py::test_create_user\n"
        pat = extract_error_pattern(out)
        assert "FAIL" in pat

    def test_fallback_first_100_chars(self):
        out = "completely custom error message that matches no pattern at all 12345"
        pat = extract_error_pattern(out)
        assert pat == out[:100]

    def test_first_match_wins(self):
        """ModuleNotFoundError appears before TypeError — first wins."""
        out = "ModuleNotFoundError: No module named 'foo'\nTypeError: bad type"
        pat = extract_error_pattern(out)
        assert "ModuleNotFoundError" in pat
        assert "TypeError" not in pat


# ---------------------------------------------------------------------------
# build_research_query
# ---------------------------------------------------------------------------


class TestBuildResearchQuery:
    def _make_query(self, **overrides) -> str:
        defaults = dict(
            task="Build a REST API with JWT authentication",
            error_pattern="ModuleNotFoundError: No module named 'jwt'",
            test_output="Traceback:\nModuleNotFoundError: No module named 'jwt'",
            auditor_feedback="Import failed. Missing jwt dependency.",
            language="python",
            existing_files=["app.py", "requirements.txt"],
        )
        defaults.update(overrides)
        return build_research_query(**defaults)

    def test_contains_task(self):
        q = self._make_query()
        assert "REST API" in q

    def test_contains_language(self):
        q = self._make_query(language="nodejs")
        assert "nodejs" in q

    def test_contains_error_snippet(self):
        q = self._make_query()
        assert "ModuleNotFoundError" in q

    def test_contains_auditor_feedback(self):
        q = self._make_query()
        assert "Missing jwt dependency" in q

    def test_contains_files(self):
        q = self._make_query(existing_files=["server.js", "package.json"])
        assert "server.js" in q

    def test_truncates_long_test_output(self):
        long_out = "x" * 3000
        q = self._make_query(test_output=long_out)
        # Only up to 800 chars of relevant_output (last 1500 chars of long_out)
        # are in the query — the query itself will be long but not contain 3000 x's
        assert len(q) < 5000

    def test_empty_files_shows_none(self):
        q = self._make_query(existing_files=[])
        assert "none" in q.lower()

    def test_max_files_count(self):
        """Only first 10 files are listed."""
        many_files = [f"file{i}.py" for i in range(20)]
        q = self._make_query(existing_files=many_files)
        # file10.py through file19.py should NOT appear
        assert "file10.py" not in q


# ---------------------------------------------------------------------------
# mid_debate_research (async, Gemini mocked)
# ---------------------------------------------------------------------------


class TestMidDebateResearch:
    """Full integration of mid_debate_research() with mocked Gemini."""

    def _defaults(self, **overrides):
        base = dict(
            task="Build a Flask REST API",
            test_output="ModuleNotFoundError: No module named 'flask'",
            auditor_feedback="Flask not installed",
            score=0.2,
            prev_score=None,
            exit_code=1,
            language="python",
            existing_files=["app.py"],
            budget=ResearchBudget(),
        )
        base.update(overrides)
        return base

    def test_returns_none_when_passing(self):
        result = asyncio.run(
            mid_debate_research(**self._defaults(score=0.9, exit_code=0))
        )
        assert result is None

    def test_returns_none_when_score_improving(self):
        result = asyncio.run(
            mid_debate_research(**self._defaults(score=0.7, prev_score=0.5))
        )
        assert result is None

    def test_returns_advisory_from_gemini(self):
        with patch(
            "formations.mid_debate_research.research_via_gemini",
            new=AsyncMock(return_value="import flask\nfrom flask import Flask"),
        ):
            result = asyncio.run(mid_debate_research(**self._defaults()))
        assert result is not None
        assert "RESEARCH ADVISORY" in result
        assert "import flask" in result

    def test_advisory_label_gemini(self):
        with patch(
            "formations.mid_debate_research.research_via_gemini",
            new=AsyncMock(return_value="pip install flask"),
        ):
            result = asyncio.run(mid_debate_research(**self._defaults()))
        assert result is not None
        assert "Gemini" in result

    def test_advisory_label_web_on_escalation(self):
        """Same error pattern → escalate to web research immediately."""
        pattern = "ModuleNotFoundError: No module named 'flask'"
        budget = ResearchBudget()
        # Record the same error as already researched
        budget.previous_error_patterns.append(pattern)

        with patch(
            "formations.mid_debate_research.research_via_web",
            new=AsyncMock(return_value="pip install flask"),
        ):
            result = asyncio.run(
                mid_debate_research(**self._defaults(budget=budget))
            )
        assert result is not None
        assert "web" in result

    def test_returns_none_when_budget_exhausted(self):
        budget = ResearchBudget(
            gemini_calls=MAX_GEMINI_CALLS,
            web_calls=MAX_WEB_CALLS,
        )
        result = asyncio.run(
            mid_debate_research(**self._defaults(budget=budget))
        )
        assert result is None

    def test_escalates_to_web_on_same_error(self):
        """Second occurrence of same error uses web, not Gemini."""
        budget = ResearchBudget()
        error_pattern = "ModuleNotFoundError: No module named 'flask'"
        budget.previous_error_patterns.append(error_pattern)

        web_mock = AsyncMock(return_value="Use: pip install flask")
        gemini_mock = AsyncMock(return_value="should not be called")

        with (
            patch("formations.mid_debate_research.research_via_web", new=web_mock),
            patch("formations.mid_debate_research.research_via_gemini", new=gemini_mock),
        ):
            result = asyncio.run(
                mid_debate_research(**self._defaults(budget=budget))
            )

        web_mock.assert_called_once()
        gemini_mock.assert_not_called()
        assert result is not None

    def test_gemini_exhausted_falls_back_to_web(self):
        """When Gemini budget is spent, fall back to web."""
        budget = ResearchBudget(gemini_calls=MAX_GEMINI_CALLS)

        web_mock = AsyncMock(return_value="web advisory text")
        with (
            patch("formations.mid_debate_research.research_via_web", new=web_mock),
            patch(
                "formations.mid_debate_research.research_via_gemini",
                new=AsyncMock(return_value="should not be called"),
            ),
        ):
            result = asyncio.run(
                mid_debate_research(**self._defaults(budget=budget))
            )

        web_mock.assert_called_once()
        assert result is not None
        assert "web advisory text" in result

    def test_returns_none_when_all_empty(self):
        """Both Gemini and web return empty — result is None."""
        with (
            patch(
                "formations.mid_debate_research.research_via_gemini",
                new=AsyncMock(return_value=""),
            ),
            patch(
                "formations.mid_debate_research.research_via_web",
                new=AsyncMock(return_value=""),
            ),
        ):
            result = asyncio.run(mid_debate_research(**self._defaults()))
        assert result is None

    def test_budget_incremented_on_gemini_call(self):
        budget = ResearchBudget()
        with patch(
            "formations.mid_debate_research.research_via_gemini",
            new=AsyncMock(return_value="advisory"),
        ):
            asyncio.run(mid_debate_research(**self._defaults(budget=budget)))
        assert budget.gemini_calls == 1

    def test_budget_incremented_on_web_call(self):
        budget = ResearchBudget(gemini_calls=MAX_GEMINI_CALLS)
        with patch(
            "formations.mid_debate_research.research_via_web",
            new=AsyncMock(return_value="web advisory"),
        ):
            asyncio.run(mid_debate_research(**self._defaults(budget=budget)))
        assert budget.web_calls == 1

    def test_no_advisory_on_improving_score(self):
        """Score improved by >0.1 — no research triggered."""
        result = asyncio.run(
            mid_debate_research(
                **self._defaults(score=0.55, prev_score=0.3, exit_code=1)
            )
        )
        assert result is None

    def test_error_pattern_recorded_on_gemini_call(self):
        """After a Gemini call, the error pattern is stored in budget."""
        budget = ResearchBudget()
        with patch(
            "formations.mid_debate_research.research_via_gemini",
            new=AsyncMock(return_value="pip install flask"),
        ):
            asyncio.run(mid_debate_research(**self._defaults(budget=budget)))
        # The pattern for "flask" should be recorded
        assert len(budget.previous_error_patterns) == 1

    def test_query_recorded_in_budget(self):
        """After research, the query preview is stored in previous_queries."""
        budget = ResearchBudget()
        with patch(
            "formations.mid_debate_research.research_via_gemini",
            new=AsyncMock(return_value="advisory"),
        ):
            asyncio.run(mid_debate_research(**self._defaults(budget=budget)))
        assert len(budget.previous_queries) == 1
