"""FormationRunner — generalized debate orchestrator driven by topology.

Replaces the hardcoded actor wiring in adversarial_loop_gh200.py with a
topology-driven runner that can execute any formation (war-room, red-blue,
parallel-review, pipeline, custom).

Each actor is spawned as an asyncio coroutine with ZMQ PUSH/PULL sockets
derived from the TopologyGraph. The runner handles:
  - Entry actors (one-shot directive generation)
  - Loop actors (multi-round debate with termination conditions)
  - Fan-out/fan-in (parallel broadcast and merge)
  - API-only actors (post-debate processing, no ZMQ)
  - Termination (PASS, MAX_ROUNDS, timeout)

Track 3 — Gate G12.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    import zmq
    import zmq.asyncio
except ImportError:
    zmq = None  # type: ignore[assignment]

from .actor import ActorFactory, ActorMessage, ActorSpec, InferenceBackend
from .on_demand import (
    ConsultResult,
    should_consult_worker,
    should_consult_reasoner,
    should_consult_executor,
    consult_worker,
    consult_reasoner,
    consult_executor,
)
from .intel_swarm import gather_intelligence
from .mid_debate_research import ResearchBudget, mid_debate_research
from .research_actor import RESEARCH_ROLES, run_research_actor
from .review_gate import ReviewVerdict, run_review_gate
from .sapper_context import build_sapper_context
from .speculative_sapper import sapper_2_available, speculative_sapper
from .topology import EdgeType, NodeType, TopologyGraph

# Prompt engine helpers — imported lazily inside FormationRunner._resolve_prompts
# to avoid the circular import chain:
#   config_loader → formations (topology) → runner → config_loader
_prompt_engine_loaded = False
_auto_detect_tier = None
_load_role_prompt = None


def _load_prompt_engine():
    """Lazy-load prompt engine functions on first use."""
    global _prompt_engine_loaded, _auto_detect_tier, _load_role_prompt
    if _prompt_engine_loaded:
        return
    try:
        from ..zmq_broker.config_loader import auto_detect_tier, load_role_prompt
    except ImportError:
        from config_loader import auto_detect_tier, load_role_prompt  # type: ignore[no-redef]
    _auto_detect_tier = auto_detect_tier
    _load_role_prompt = load_role_prompt
    _prompt_engine_loaded = True

logger = logging.getLogger(__name__)

# Minimum number of review-gate roles required for meaningful consensus
_REVIEW_GATE_MIN_REVIEWERS = 3
_REVIEW_GATE_ROLES = frozenset(
    {"auditor_2", "executor", "worker", "reasoner", "researcher", "command"}
)


def _review_gate_available(on_demand_ctx: dict) -> bool:
    """Return True when enough support agents exist for a meaningful review gate.

    Requires at least _REVIEW_GATE_MIN_REVIEWERS of the six designated review
    roles to be present in ``on_demand_ctx["persona_ports"]`` or
    ``on_demand_ctx["prompts"]``.  The prompts check allows test/mock
    scenarios to activate the gate without real vLLM ports.
    """
    ports   = on_demand_ctx.get("persona_ports", {})
    prompts = on_demand_ctx.get("prompts", {})
    available = sum(
        1 for r in _REVIEW_GATE_ROLES
        if r in ports or r in prompts
    )
    return available >= _REVIEW_GATE_MIN_REVIEWERS


# ---------------------------------------------------------------------------
# Result dataclass (Sitrep-compatible)
# ---------------------------------------------------------------------------


@dataclass
class FormationResult:
    """Result of running a formation — maps to the existing Sitrep interface."""

    task: str
    mission_id: str = ""
    final_verdict: str = "PENDING"
    rounds_taken: int = 0
    total_ms: float = 0.0
    debate_ms: float = 0.0
    final_score: float = 0.0
    events: list[dict] = field(default_factory=list)
    approved_artifact: str = ""
    raw_transcript: str = ""
    post_processing: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Serialize to dictionary — satisfies the DebateOutcome protocol."""
        # post_processing may be a dict (normal) or a str (legacy/empty-string callers)
        pp: dict = self.post_processing if isinstance(self.post_processing, dict) else {}
        return {
            "task": self.task,
            "mission_id": self.mission_id,
            "final_verdict": self.final_verdict,
            "rounds_taken": self.rounds_taken,
            "total_ms": self.total_ms,
            "debate_ms": self.debate_ms,
            "final_score": self.final_score,
            "events": self.events,
            "approved_artifact": self.approved_artifact,
            "raw_transcript": self.raw_transcript,
            "scribe_summary": pp.get("summary", ""),
            "scribe_findings": pp.get("findings", []),
        }

    def to_sitrep_dict(self) -> dict:
        """Backward-compatible alias for to_dict().

        Deprecated: use to_dict() for new code.
        """
        return self.to_dict()


# ---------------------------------------------------------------------------
# Verdict protocol — extracted from debate messages
# ---------------------------------------------------------------------------


def _extract_verdict(msg: ActorMessage) -> tuple[str, float]:
    """Extract verdict and score from an actor message.

    Returns (verdict_str, score) where verdict_str is "PASS", "FAIL", etc.
    """
    verdict = msg.metadata.get("verdict", "")
    score = msg.metadata.get("score", 0.0)
    if not verdict:
        content_upper = msg.content.upper()
        if "PASS" in content_upper:
            verdict = "PASS"
        elif "FAIL" in content_upper:
            verdict = "FAIL"
    return verdict, float(score)


# ---------------------------------------------------------------------------
# Generic actor coroutines
# ---------------------------------------------------------------------------


async def _run_entry_actor(
    ctx: Any,
    spec: ActorSpec,
    backend: InferenceBackend,
    task: str,
    events: list[dict],
    round_timeout: int,
) -> None:
    """Entry actor: generate initial directive and send to downstream actors.

    One-shot — generates a single message from the task, pushes it to
    all connected addresses, then exits.
    """
    sockets: list = []
    try:
        for addr in spec.connect_addresses:
            sock = ctx.socket(zmq.PUSH)
            sock.setsockopt(zmq.LINGER, 200)
            sock.connect(addr)
            sockets.append(sock)

        await asyncio.sleep(0.05)  # Let binds settle (0.01 too short under GH200 load)

        try:
            response = await asyncio.wait_for(
                backend.generate(spec.name, spec.system_prompt, f"Directive: {task}"),
                timeout=round_timeout,
            )
        except asyncio.TimeoutError:
            logger.error("[%s] LLM timeout (%ds)", spec.name, round_timeout)
            return
        except Exception as e:
            logger.error("[%s] LLM error: %s", spec.name, e)
            return

        msg = ActorMessage(
            sender=spec.name,
            content=response,
            round_num=1,
            message_type="directive",
        )

        for sock in sockets:
            await sock.send_string(msg.to_json())

        events.append({
            "ts": time.perf_counter(),
            "actor": spec.name,
            "kind": "directive",
            "payload": {"preview": response[:200], "round": 1},
        })
        logger.info("[%s] Directive sent (%d chars)", spec.name, len(response))

    finally:
        for sock in sockets:
            sock.close()


async def _run_loop_producer(
    ctx: Any,
    spec: ActorSpec,
    backend: InferenceBackend,
    task: str,
    events: list[dict],
    result_queue: asyncio.Queue,
    debate_done: asyncio.Event,
    max_rounds: int,
    round_timeout: int,
    self_bootstrap: bool = False,
    on_demand_ctx: Optional[dict] = None,
) -> None:
    """Loop producer actor (e.g., Sapper in war-room).

    Receives messages on inbox, generates responses via LLM, sends to
    downstream actors, then waits for feedback from loop source. Loops
    until PASS or max_rounds.

    Args:
        self_bootstrap: When True the actor is the entry point of its topology
            (no upstream actor will send it a directive).  Instead of waiting
            on the inbox it seeds its own conversation from the raw task string.
            This is required for secondary-lane topologies of the form
            ``sapper_2->auditor_2->sapper_2(loop)`` where sapper_2 is both the
            first node and the loop target.
        on_demand_ctx: Optional dict carrying context for on-demand consultant
            agents.  When present must contain:
            ``persona_ports`` (dict[str, int]),
            ``prompts`` (dict[str, str]),
            ``existing_files`` (list[str]).
            Support agents (Worker, Reasoner, Executor) are called via HTTP
            through the backend when their trigger conditions are met.
    """
    inbox = ctx.socket(zmq.PULL)
    inbox.setsockopt(zmq.LINGER, 200)
    inbox.bind(spec.bind_address)

    outbox_sockets: list = []
    # Connect to forward successors (not loop targets)
    for addr in spec.connect_addresses:
        sock = ctx.socket(zmq.PUSH)
        sock.setsockopt(zmq.LINGER, 200)
        sock.connect(addr)
        outbox_sockets.append(sock)

    try:
        if self_bootstrap:
            # No upstream actor — use the task string directly as the directive.
            conversation = [task]
            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "self_bootstrap",
                "payload": {"preview": task[:100]},
            })
            logger.info("[%s] Self-bootstrap from task (no upstream actor)", spec.name)
        else:
            # Wait for initial directive
            raw = await asyncio.wait_for(
                inbox.recv_string(), timeout=round_timeout + 5
            )
            incoming = ActorMessage.from_json(raw)
            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "recv_directive",
                "payload": {"preview": incoming.content[:100]},
            })
            conversation = [incoming.content]
        round_n = 1
        score_history: list[float] = []
        artifact = ""
        research_budget = ResearchBudget()
        _prev_score: Optional[float] = None

        # ── Point A: Worker pre-analysis (round 1 only) ───────────────────
        # Before the first Sapper call, ask Worker to analyse dependencies when
        # the task description suggests cross-module complexity.  The advisory
        # is injected into the task so the Sapper sees it from the start.
        if on_demand_ctx and should_consult_worker(task, round_n=1):
            _od_ports   = on_demand_ctx.get("persona_ports", {})
            _od_prompts = on_demand_ctx.get("prompts", {})
            _od_files   = on_demand_ctx.get("existing_files", [])
            _worker_prompt = _od_prompts.get("worker", "You are a Worker agent.")
            try:
                _worker_result = await consult_worker(
                    backend, task, _od_files, _od_ports, _worker_prompt
                )
                if _worker_result.advisory:
                    task = f"{task}\n\n{_worker_result.advisory}"
                    conversation = [task]  # rebuild seed from augmented task
                    events.append({
                        "ts": time.perf_counter(),
                        "actor": spec.name,
                        "kind": "on_demand_worker",
                        "payload": {
                            "triggered_by": _worker_result.triggered_by,
                            "advisory_len": len(_worker_result.advisory),
                        },
                    })
                    logger.info(
                        "[%s] Worker pre-analysis injected (%d chars)",
                        spec.name, len(_worker_result.advisory),
                    )
            except Exception as _od_exc:
                logger.warning("[%s] Worker consultation failed: %s", spec.name, _od_exc)

        # ── Point C: Pre-build intelligence swarm (round 1 only) ─────────────
        # After the Worker pre-analysis, dispatch 5 support agents in parallel
        # to build a comprehensive INTELLIGENCE BRIEF for the Sapper's first
        # attempt.  The brief is injected into the task string so the Sapper
        # sees it immediately in round 1.  Gracefully degraded: if all agents
        # are unavailable the task string is left unchanged.
        _skip_intel = os.environ.get("HEKATON_SKIP_INTEL_SWARM", "")
        if on_demand_ctx and not _skip_intel:
            _intel_ports   = on_demand_ctx.get("persona_ports", {})
            _intel_prompts = on_demand_ctx.get("prompts", {})
            _intel_files   = on_demand_ctx.get("existing_files", [])
            _intel_plan    = on_demand_ctx.get("task_plan", "")
            _intel_cmap    = on_demand_ctx.get("code_map", {})
            _intel_lang    = on_demand_ctx.get("language", "python")
            try:
                _intel_brief = await gather_intelligence(
                    backend=backend,
                    task=task,
                    language=_intel_lang,
                    existing_files=_intel_files,
                    code_map=_intel_cmap,
                    task_plan=_intel_plan,
                    persona_ports=_intel_ports,
                    prompts=_intel_prompts,
                )
                if _intel_brief:
                    task = f"{task}\n\n{_intel_brief}"
                    conversation = [task]  # rebuild seed from augmented task
                    events.append({
                        "ts": time.perf_counter(),
                        "actor": spec.name,
                        "kind": "intel_swarm",
                        "payload": {
                            "brief_len": len(_intel_brief),
                        },
                    })
                    logger.info(
                        "[%s] Intel swarm brief injected (%d chars)",
                        spec.name, len(_intel_brief),
                    )
            except Exception as _intel_exc:
                logger.warning("[%s] Intel swarm failed: %s", spec.name, _intel_exc)

        while round_n <= max_rounds:
            user_msg = "\n\n".join(conversation)
            if round_n > 1:
                user_msg += "\n\nProduce your revised submission now."

            # ── Speculative dual-Sapper (round 2+ with Sapper_2 available) ──
            # On the first FAIL and beyond, race two Sappers in parallel:
            #   Primary Sapper (14B) — follows Auditor's feedback literally
            #   Sapper_2 (7B)        — gets Reasoner's alternative emphasis
            # Zero extra wall time since both run via asyncio.gather.
            # Round 1 always uses the single-Sapper path (no failure context yet).
            _skip_spec = os.environ.get("HEKATON_SKIP_SPECULATIVE", "")
            if round_n >= 2 and not _skip_spec and sapper_2_available(on_demand_ctx):
                _od_prompts = on_demand_ctx.get("prompts", {}) if on_demand_ctx else {}
                _secondary_prompt = _od_prompts.get("sapper_2", spec.system_prompt)
                try:
                    _spec_parsed, response = await speculative_sapper(
                        backend=backend,
                        task=task,
                        conversation=conversation,
                        primary_persona=spec.name,
                        primary_system_prompt=spec.system_prompt,
                        secondary_persona="sapper_2",
                        secondary_system_prompt=_secondary_prompt,
                        round_n=round_n,
                        round_timeout=round_timeout,
                        events=events,
                    )
                except Exception as _spec_exc:
                    # speculative_sapper failure is non-fatal — fall through to
                    # single-Sapper below after logging.
                    logger.warning(
                        "[%s] speculative_sapper failed round %d, "
                        "falling back to single-Sapper: %s",
                        spec.name, round_n, _spec_exc,
                    )
                    response = None  # type: ignore[assignment]

                if not response:
                    # Fallback: single-Sapper generate (handles None and empty string)
                    try:
                        response = await asyncio.wait_for(
                            backend.generate(spec.name, spec.system_prompt, user_msg),
                            timeout=round_timeout,
                        )
                    except asyncio.TimeoutError:
                        logger.error("[%s] LLM timeout round %d", spec.name, round_n)
                        await result_queue.put(("LLM_TIMEOUT", round_n, "", 0.0))
                        return
                    except Exception as e:
                        logger.error("[%s] LLM error round %d: %s", spec.name, round_n, e)
                        await result_queue.put(("LLM_ERROR", round_n, "", 0.0))
                        return
            else:
                # Round 1 or no Sapper_2 — standard single-Sapper path
                try:
                    response = await asyncio.wait_for(
                        backend.generate(spec.name, spec.system_prompt, user_msg),
                        timeout=round_timeout,
                    )
                except asyncio.TimeoutError:
                    logger.error("[%s] LLM timeout round %d", spec.name, round_n)
                    await result_queue.put(("LLM_TIMEOUT", round_n, "", 0.0))
                    return
                except Exception as e:
                    logger.error("[%s] LLM error round %d: %s", spec.name, round_n, e)
                    await result_queue.put(("LLM_ERROR", round_n, "", 0.0))
                    return

            artifact = response[:4000]

            out_msg = ActorMessage(
                sender=spec.name,
                content=response,
                round_num=round_n,
                message_type="submission",
            )

            for sock in outbox_sockets:
                await sock.send_string(out_msg.to_json())

            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "submission",
                "payload": {"preview": response[:80], "round": round_n},
            })
            logger.info("[%s] Submission round %d (%d chars)",
                        spec.name, round_n, len(response))

            # Wait for feedback (from loop source, e.g., Auditor)
            try:
                raw_fb = await asyncio.wait_for(
                    inbox.recv_string(), timeout=round_timeout + 5
                )
            except asyncio.TimeoutError:
                logger.error("[%s] ZMQ timeout waiting for feedback round %d",
                             spec.name, round_n)
                await result_queue.put(("ZMQ_TIMEOUT", round_n, artifact, 0.0))
                return

            feedback = ActorMessage.from_json(raw_fb)
            verdict, score = _extract_verdict(feedback)

            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "recv_verdict",
                "payload": {
                    "verdict": verdict,
                    "score": score,
                    "round": round_n,
                },
            })

            if verdict == "PASS":
                # ── Post-PASS review gate ─────────────────────────────────
                # When support agents are available, run a 6-model parallel
                # review before accepting the PASS.  This catches integration
                # errors, dependency issues, and pattern violations that the
                # single Auditor misses.
                _skip_review = os.environ.get("HEKATON_SKIP_REVIEW_GATE", "")
                if on_demand_ctx and not _skip_review and _review_gate_available(on_demand_ctx):
                    _od_ports    = on_demand_ctx.get("persona_ports", {})
                    _od_prompts  = on_demand_ctx.get("prompts", {})
                    _project_ctx = on_demand_ctx.get("project_context", "")
                    _code_map    = on_demand_ctx.get("code_map", {})
                    try:
                        _review = await run_review_gate(
                            backend=backend,
                            code_files=[artifact],
                            task=task,
                            project_context=_project_ctx,
                            code_map=_code_map,
                            persona_ports=_od_ports,
                            prompts=_od_prompts,
                        )
                        events.append({
                            "ts": time.perf_counter(),
                            "actor": spec.name,
                            "kind": "review_gate",
                            "payload": {
                                "action": _review.action,
                                "approve_weight": _review.approve_weight,
                                "total_weight": _review.total_weight,
                                "flags": len(_review.flags),
                                "round": round_n,
                            },
                        })
                        logger.info(
                            "[%s] Review gate: %s (approve_weight=%d/%d, flags=%d)",
                            spec.name,
                            _review.action,
                            _review.approve_weight,
                            _review.total_weight,
                            len(_review.flags),
                        )
                        if _review.action == "REQUEST_CHANGES":
                            # Feed flags back as a revision round — not counted
                            # as a regular debate round, but Sapper must fix.
                            flag_text = "\n".join(
                                f"- [{f.reviewer}] {f.issue}" for f in _review.flags
                            )
                            fail_feedback = (
                                "POST-TASK REVIEW FLAGS (fix these before commit):\n"
                                f"{flag_text}"
                            )
                            conversation = build_sapper_context(
                                goal=conversation[0],
                                conversation=conversation,
                                round_n=round_n,
                            )
                            conversation.append(fail_feedback)
                            round_n += 1
                            continue  # back to Sapper for one more revision
                        elif _review.action == "BLOCK":
                            logger.warning(
                                "[%s] Review gate BLOCKED submission — recording as FAIL",
                                spec.name,
                            )
                            await result_queue.put(("FAIL", round_n, artifact, score))
                            return
                        # action == "APPROVE": fall through to normal PASS
                    except Exception as _rg_exc:
                        logger.warning(
                            "[%s] Review gate failed, accepting Auditor PASS: %s",
                            spec.name, _rg_exc,
                        )
                # Post-task learning (overlapping with next task prep)
                try:
                    from .learn import post_task_learn
                    _mission_id = on_demand_ctx.get("mission_id", "") if on_demand_ctx else ""
                    _language = on_demand_ctx.get("language", "python") if on_demand_ctx else "python"
                    _mem_store = on_demand_ctx.get("memory_store") if on_demand_ctx else None
                    _ep_writer = on_demand_ctx.get("episode_writer") if on_demand_ctx else None
                    learn_summary = await post_task_learn(
                        events=events,
                        task=task,
                        language=_language,
                        mission_id=_mission_id,
                        memory_store=_mem_store,
                        episode_writer=_ep_writer,
                    )
                    if learn_summary["patterns_found"] > 0:
                        events.append({
                            "ts": time.perf_counter(),
                            "actor": spec.name,
                            "kind": "learning",
                            "payload": learn_summary,
                        })
                except Exception as exc:
                    logger.debug("Post-task learning failed: %s", exc)
                await result_queue.put(("PASS", round_n, artifact, score))
                return

            # Early termination checks
            score_history.append(score)
            if round_n >= 3 and score == 0.0:
                logger.info("[%s] Early termination: zero score at round %d",
                            spec.name, round_n)
                await result_queue.put(("FAIL", round_n, artifact, score))
                return
            if (len(score_history) >= 3 and
                    all(abs(score_history[-i] - score_history[-i - 1]) < 0.05
                        for i in range(1, 3))):
                logger.info("[%s] Early termination: stalled at round %d",
                            spec.name, round_n)
                await result_queue.put(("FAIL", round_n, artifact, score))
                return

            # ── Point B: Reasoner + Executor consultation after FAIL ──────
            # Before Sapper retries, ask support agents to augment the feedback
            # when they can provide additional diagnostic value.
            auditor_feedback_text = feedback.metadata.get("trace", feedback.content[:500])
            if on_demand_ctx:
                _od_ports   = on_demand_ctx.get("persona_ports", {})
                _od_prompts = on_demand_ctx.get("prompts", {})
                # Reasoner: logic / algorithm design errors
                if should_consult_reasoner(auditor_feedback_text, score):
                    _reasoner_prompt = _od_prompts.get("reasoner", "You are a Reasoner agent.")
                    try:
                        _reasoner_result = await consult_reasoner(
                            backend,
                            task=conversation[0],
                            auditor_feedback=auditor_feedback_text,
                            existing_code=artifact,
                            persona_ports=_od_ports,
                            system_prompt=_reasoner_prompt,
                        )
                        if _reasoner_result.advisory:
                            auditor_feedback_text = (
                                f"{auditor_feedback_text}\n\n{_reasoner_result.advisory}"
                            )
                            events.append({
                                "ts": time.perf_counter(),
                                "actor": spec.name,
                                "kind": "on_demand_reasoner",
                                "payload": {
                                    "triggered_by": _reasoner_result.triggered_by,
                                    "advisory_len": len(_reasoner_result.advisory),
                                },
                            })
                            logger.info(
                                "[%s] Reasoner advisory injected round %d (%d chars)",
                                spec.name, round_n, len(_reasoner_result.advisory),
                            )
                    except Exception as _od_exc:
                        logger.warning(
                            "[%s] Reasoner consultation failed: %s", spec.name, _od_exc
                        )
                # Executor: unclear test/runtime failures
                _exit_code   = feedback.metadata.get("exit_code", -1)
                _test_output = feedback.metadata.get("test_output", "")
                _test_cmd    = feedback.metadata.get("test_command", "")
                _files_dict  = feedback.metadata.get("files", {})
                if should_consult_executor(_exit_code, _test_output):
                    _executor_prompt = _od_prompts.get("executor", "You are an Executor agent.")
                    try:
                        _executor_result = await consult_executor(
                            backend,
                            test_output=_test_output,
                            test_command=_test_cmd,
                            files=_files_dict,
                            persona_ports=_od_ports,
                            system_prompt=_executor_prompt,
                        )
                        if _executor_result.advisory:
                            auditor_feedback_text = (
                                f"{auditor_feedback_text}\n\n{_executor_result.advisory}"
                            )
                            events.append({
                                "ts": time.perf_counter(),
                                "actor": spec.name,
                                "kind": "on_demand_executor",
                                "payload": {
                                    "triggered_by": _executor_result.triggered_by,
                                    "advisory_len": len(_executor_result.advisory),
                                },
                            })
                            logger.info(
                                "[%s] Executor advisory injected round %d (%d chars)",
                                spec.name, round_n, len(_executor_result.advisory),
                            )
                    except Exception as _od_exc:
                        logger.warning(
                            "[%s] Executor consultation failed: %s", spec.name, _od_exc
                        )

            # ── Mid-debate research (Gemini Flash primary, web fallback) ──
            # Triggered on every FAIL round unless score is improving.
            # Injects a RESEARCH ADVISORY into Sapper's next-round context.
            _test_output_for_research = feedback.metadata.get("test_output", "")
            _exit_code_for_research = feedback.metadata.get("exit_code", -1)
            _language_for_research = feedback.metadata.get("language", "python")
            _files_for_research = list(
                feedback.metadata.get("files", {}).keys()
            )
            try:
                _research_advisory = await mid_debate_research(
                    task=task,
                    test_output=_test_output_for_research,
                    auditor_feedback=auditor_feedback_text,
                    score=score,
                    prev_score=_prev_score,
                    exit_code=_exit_code_for_research,
                    language=_language_for_research,
                    existing_files=_files_for_research,
                    budget=research_budget,
                )
                if _research_advisory:
                    auditor_feedback_text = (
                        f"{auditor_feedback_text}\n\n{_research_advisory}"
                    )
                    events.append({
                        "ts": time.perf_counter(),
                        "actor": spec.name,
                        "kind": "mid_debate_research",
                        "payload": {
                            "round": round_n,
                            "advisory_len": len(_research_advisory),
                            "gemini_calls": research_budget.gemini_calls,
                            "web_calls": research_budget.web_calls,
                        },
                    })
                    logger.info(
                        "[%s] Mid-debate research advisory injected round %d (%d chars)",
                        spec.name, round_n, len(_research_advisory),
                    )
            except Exception as _mdr_exc:
                logger.warning(
                    "[%s] Mid-debate research failed: %s", spec.name, _mdr_exc
                )
            _prev_score = score

            # Structured summary window — preserve error context from old rounds
            conversation = build_sapper_context(
                goal=conversation[0],
                conversation=conversation,
                round_n=round_n,
            )

            feedback_text = (
                f"Reviewer FAIL (round {round_n}): "
                f"{auditor_feedback_text}"
            )
            conversation.append(feedback_text)
            round_n += 1

        await result_queue.put(("MAX_ROUNDS", max_rounds, artifact, 0.0))

    except asyncio.TimeoutError:
        logger.error("[%s] ZMQ timeout waiting for initial directive", spec.name)
        await result_queue.put(("ZMQ_TIMEOUT", 0, "", 0.0))
    finally:
        debate_done.set()
        inbox.close()
        for sock in outbox_sockets:
            sock.close()


async def _run_loop_reviewer(
    ctx: Any,
    spec: ActorSpec,
    backend: InferenceBackend,
    task: str,
    events: list[dict],
    debate_done: asyncio.Event,
    pass_threshold: float,
    round_timeout: int,
) -> None:
    """Loop reviewer actor (e.g., Auditor in war-room).

    Receives submissions, evaluates via LLM, sends PASS/FAIL verdict
    back to the loop target (producer). Runs until PASS or debate_done.
    """
    inbox = ctx.socket(zmq.PULL)
    inbox.setsockopt(zmq.LINGER, 200)
    inbox.bind(spec.bind_address)

    # The reviewer's outbox connects back to the loop target (producer's inbox)
    outbox_sockets: list = []
    for addr in spec.connect_addresses:
        sock = ctx.socket(zmq.PUSH)
        sock.setsockopt(zmq.LINGER, 200)
        sock.connect(addr)
        outbox_sockets.append(sock)

    try:
        while True:
            # Wait for submission or debate_done
            try:
                recv_task = asyncio.ensure_future(inbox.recv_string())
                done_task = asyncio.ensure_future(debate_done.wait())
                finished, pending = await asyncio.wait(
                    [recv_task, done_task],
                    timeout=round_timeout + 10,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if done_task in finished or not finished:
                    if not finished:
                        logger.warning("[%s] ZMQ timeout waiting for submission",
                                       spec.name)
                    return
                raw = recv_task.result()
            except asyncio.TimeoutError:
                logger.warning("[%s] ZMQ timeout", spec.name)
                return

            submission = ActorMessage.from_json(raw)
            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "recv_submission",
                "payload": {
                    "round": submission.round_num,
                    "preview": submission.content[:80],
                },
            })

            user_msg = (
                f"Task: {task}\n\n"
                f"Submission (round {submission.round_num}):\n"
                f"{submission.content}"
            )

            try:
                response = await asyncio.wait_for(
                    backend.generate(spec.name, spec.system_prompt, user_msg),
                    timeout=round_timeout,
                )
            except asyncio.TimeoutError:
                logger.error("[%s] LLM timeout round %d",
                             spec.name, submission.round_num)
                # Send FAIL so producer doesn't hang
                fail_msg = ActorMessage(
                    sender=spec.name,
                    content="REVIEWER_TIMEOUT",
                    round_num=submission.round_num,
                    message_type="verdict",
                    metadata={"verdict": "FAIL", "score": 0.0,
                              "trace": "LLM timeout"},
                )
                for sock in outbox_sockets:
                    await sock.send_string(fail_msg.to_json())
                continue
            except Exception as e:
                logger.error("[%s] LLM error: %s", spec.name, e)
                fail_msg = ActorMessage(
                    sender=spec.name,
                    content=f"REVIEWER_ERROR: {e}",
                    round_num=submission.round_num,
                    message_type="verdict",
                    metadata={"verdict": "FAIL", "score": 0.0,
                              "trace": str(e)[:200]},
                )
                for sock in outbox_sockets:
                    await sock.send_string(fail_msg.to_json())
                continue

            # Extract verdict from LLM response
            score = 0.0
            verdict_str = "FAIL"
            content_upper = response.upper()
            if "PASS" in content_upper:
                # Simple score extraction: look for a number after SCORE
                import re
                score_match = re.search(r"SCORE[:\s]*([0-9]*\.?[0-9]+)", content_upper)
                score = float(score_match.group(1)) if score_match else 0.8
                if score >= pass_threshold:
                    verdict_str = "PASS"

            verdict_msg = ActorMessage(
                sender=spec.name,
                content=response,
                round_num=submission.round_num,
                message_type="verdict",
                metadata={
                    "verdict": verdict_str,
                    "score": score,
                    "trace": response[:200],
                },
            )

            for sock in outbox_sockets:
                await sock.send_string(verdict_msg.to_json())

            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "verdict",
                "payload": {
                    "verdict": verdict_str,
                    "score": score,
                    "round": submission.round_num,
                    "preview": response[:80],
                },
            })
            logger.info("[%s] Verdict round %d: %s (%.2f)",
                        spec.name, submission.round_num, verdict_str, score)

            if verdict_str == "PASS":
                return

    finally:
        inbox.close()
        for sock in outbox_sockets:
            sock.close()


async def _run_forward_actor(
    ctx: Any,
    spec: ActorSpec,
    backend: InferenceBackend,
    task: str,
    events: list[dict],
    result_queue: Optional[asyncio.Queue],
    round_timeout: int,
    is_fanin: bool = False,
    fanin_count: int = 1,
) -> None:
    """Forward-only actor: receive → process → send (no loops).

    Used in pipeline and parallel-review topologies. If terminal (no
    outbox connections), puts result into the queue.
    """
    inbox = ctx.socket(zmq.PULL)
    inbox.setsockopt(zmq.LINGER, 200)
    inbox.bind(spec.bind_address)

    outbox_sockets: list = []
    for addr in spec.connect_addresses:
        sock = ctx.socket(zmq.PUSH)
        sock.setsockopt(zmq.LINGER, 200)
        sock.connect(addr)
        outbox_sockets.append(sock)

    try:
        # Collect incoming messages (multiple for fan-in)
        messages: list[ActorMessage] = []
        receive_count = fanin_count if is_fanin else 1

        for _ in range(receive_count):
            try:
                raw = await asyncio.wait_for(
                    inbox.recv_string(), timeout=round_timeout + 10
                )
                messages.append(ActorMessage.from_json(raw))
            except asyncio.TimeoutError:
                logger.warning("[%s] ZMQ timeout waiting for input", spec.name)
                break

        if not messages:
            logger.error("[%s] No messages received", spec.name)
            if result_queue:
                await result_queue.put(("ZMQ_TIMEOUT", 0, "", 0.0))
            return

        events.append({
            "ts": time.perf_counter(),
            "actor": spec.name,
            "kind": "recv_messages",
            "payload": {
                "count": len(messages),
                "senders": [m.sender for m in messages],
            },
        })

        # Combine messages for LLM context
        if len(messages) == 1:
            user_msg = f"Task: {task}\n\nInput from {messages[0].sender}:\n{messages[0].content}"
        else:
            parts = [f"Task: {task}\n"]
            for m in messages:
                parts.append(f"--- Input from {m.sender} ---\n{m.content}")
            user_msg = "\n\n".join(parts)

        try:
            response = await asyncio.wait_for(
                backend.generate(spec.name, spec.system_prompt, user_msg),
                timeout=round_timeout,
            )
        except asyncio.TimeoutError:
            logger.error("[%s] LLM timeout", spec.name)
            if result_queue:
                await result_queue.put(("LLM_TIMEOUT", 0, "", 0.0))
            return
        except Exception as e:
            logger.error("[%s] LLM error: %s", spec.name, e)
            if result_queue:
                await result_queue.put(("LLM_ERROR", 0, "", 0.0))
            return

        out_msg = ActorMessage(
            sender=spec.name,
            content=response,
            round_num=messages[0].round_num,
            message_type="response",
        )

        if outbox_sockets:
            # Forward to downstream
            for sock in outbox_sockets:
                await sock.send_string(out_msg.to_json())
        elif result_queue:
            # Terminal actor — put result in queue
            await result_queue.put(("PASS", 1, response[:4000], 1.0))

        events.append({
            "ts": time.perf_counter(),
            "actor": spec.name,
            "kind": "response",
            "payload": {"preview": response[:80]},
        })
        logger.info("[%s] Response sent (%d chars)", spec.name, len(response))

    finally:
        inbox.close()
        for sock in outbox_sockets:
            sock.close()


async def _run_api_actor(
    spec: ActorSpec,
    backend: InferenceBackend,
    task: str,
    debate_result: dict,
    round_timeout: int,
) -> dict:
    """API-only actor (e.g., Scribe): called post-debate, no ZMQ.

    Returns a dict of post-processing results.
    """
    user_msg = (
        f"Mission ID: {debate_result.get('mission_id', '')}\n"
        f"Task: {task}\n"
        f"Rounds: {debate_result.get('rounds', 0)}\n"
        f"Final verdict: {debate_result.get('verdict', 'UNKNOWN')}\n"
        f"Final score: {debate_result.get('score', 0.0)}\n\n"
        f"--- TRANSCRIPT ---\n{debate_result.get('transcript', '')}\n"
        f"--- END TRANSCRIPT ---\n\n"
        f"--- ARTIFACT ---\n{debate_result.get('artifact', '(none)')}\n"
        f"--- END ARTIFACT ---\n\n"
        f"Produce the output now."
    )

    try:
        response = await asyncio.wait_for(
            backend.generate(spec.name, spec.system_prompt, user_msg),
            timeout=round_timeout,
        )
    except asyncio.TimeoutError:
        logger.error("[%s] API timeout", spec.name)
        return {"error": "timeout"}
    except Exception as e:
        logger.error("[%s] API error: %s", spec.name, e)
        return {"error": str(e)}

    # Try to parse as JSON (Scribe format)
    try:
        text = response.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
        parsed = json.loads(text)
        return {
            "summary": parsed.get("compressed_transcript", text[:2000]),
            "findings": parsed.get("findings", []),
            "raw": response,
        }
    except (json.JSONDecodeError, KeyError):
        return {"summary": response[:2000], "findings": [], "raw": response}


# ---------------------------------------------------------------------------
# Result selection — dual-lane / consensus
# ---------------------------------------------------------------------------


def _select_best_result(
    results: list[tuple],
    consensus_enabled: bool = False,
    consensus_mode: str = "majority",
) -> tuple:
    """Select the winning result from one or more lane results.

    Selection rules (applied in order):
    1. If consensus is enabled and multiple results are available, apply
       the consensus policy (unanimous | majority) and return a synthesised
       outcome.
    2. Otherwise return the first PASS result found (whichever lane was
       fastest).
    3. If no PASS, return the result with the highest score.
    4. If all results are empty, return a QUEUE_TIMEOUT sentinel.

    Args:
        results: List of (outcome, rounds, artifact, score) tuples from
            one or more debate lanes.
        consensus_enabled: Whether to apply consensus voting.
        consensus_mode: ``"unanimous"`` — all must PASS;
            ``"majority"`` — more than half must PASS.

    Returns:
        Single (outcome, rounds, artifact, score) tuple.
    """
    if not results:
        return ("QUEUE_TIMEOUT", 0, "", 0.0)

    if consensus_enabled and len(results) >= 2:
        verdicts = [r[0] for r in results]
        pass_count = verdicts.count("PASS")
        if consensus_mode == "unanimous":
            final_verdict = "PASS" if pass_count == len(verdicts) else "FAIL"
        else:  # majority
            final_verdict = "PASS" if pass_count > len(verdicts) // 2 else "FAIL"

        # Use the best-scoring result as the representative outcome
        best = max(results, key=lambda r: r[3])
        return (final_verdict, best[1], best[2], best[3])

    # No consensus: first PASS wins
    for r in results:
        if r[0] == "PASS":
            return r

    # No PASS: highest scoring FAIL
    return max(results, key=lambda r: r[3])


# ---------------------------------------------------------------------------
# FormationRunner
# ---------------------------------------------------------------------------


class FormationRunner:
    """Generalized debate orchestrator driven by topology graph.

    Replaces the hardcoded War Room debate wiring with topology-driven
    actor spawning. Backwards-compatible: the war-room topology produces
    the same debate flow as ``run_debate()`` in adversarial_loop_gh200.py.

    Usage::

        runner = FormationRunner(
            formation=formation_config,
            backend=vllm_backend,
            mission_id="mission-001",
        )
        result = await runner.run("Build a REST API with tests")
    """

    # Track active mission_ids to prevent IPC socket collisions
    _active_missions: set[str] = set()

    def __init__(
        self,
        formation: Any,  # FormationConfig
        backend: InferenceBackend,
        mission_id: str,
        ipc_dir: str = "/tmp/hekaton",
        prompts: Optional[dict[str, str]] = None,
        project_root: Optional[Path] = None,
    ):
        self.formation = formation
        self.backend = backend
        self.mission_id = mission_id
        self.ipc_dir = ipc_dir
        self.project_root = project_root

        if not formation.topology:
            raise ValueError("Formation has no parsed topology")

        self._topology: TopologyGraph = formation.topology
        self._factory = ActorFactory(
            topology=self._topology,
            persona_slots=formation.persona_slots,
            mission_id=mission_id,
            ipc_dir=ipc_dir,
        )

        # Secondary topology factory (optional parallel lane)
        self._secondary_topology: Optional[TopologyGraph] = getattr(
            formation, "secondary_topology", None
        )
        self._secondary_factory: Optional[ActorFactory] = None
        if self._secondary_topology:
            self._secondary_factory = ActorFactory(
                topology=self._secondary_topology,
                persona_slots=formation.persona_slots,
                mission_id=mission_id,
                ipc_dir=ipc_dir,
            )

        # Resolve prompts from the tiered prompt engine, filling in any gaps
        # from the caller-supplied prompts dict.
        self.prompts = self._resolve_prompts(prompts or {})

    def _resolve_prompts(self, caller_prompts: dict[str, str]) -> dict[str, str]:
        """Resolve system prompts for all persona slots in the formation.

        For each slot not already in ``caller_prompts``, attempts to load
        the tiered prompt from config/prompts/{role}/{tier}.md. Falls back
        through the resolution chain in load_role_prompt().

        The slot's ``prompt_tier`` field is used when set; otherwise the
        tier is auto-detected from the persona config's model ID.

        Args:
            caller_prompts: Prompts already provided by the caller — these
                take precedence over any auto-resolved prompts.

        Returns:
            Merged dict of actor_name -> system_prompt.
        """
        _load_prompt_engine()

        resolved: dict[str, str] = dict(caller_prompts)

        for slot_name, slot in self.formation.persona_slots.items():
            if slot_name in resolved:
                continue  # Caller override takes precedence

            role = slot.role or slot_name.rstrip("_0123456789").rstrip("_")

            # Determine tier: explicit > auto-detect from persona YAML model ID
            # Use getattr with default "" for backwards compat with legacy slot objects
            tier = getattr(slot, "prompt_tier", "")
            config_path_str = getattr(slot, "config", "")
            if not tier and config_path_str:
                # Load persona YAML to get model ID for auto-detection
                try:
                    config_path = (
                        self.project_root / config_path_str
                        if self.project_root
                        else Path(config_path_str)
                    )
                    if not config_path.is_absolute() and self.project_root:
                        config_path = self.project_root / config_path_str
                    if config_path.exists():
                        import yaml as _yaml
                        with open(config_path) as f:
                            persona_data = _yaml.safe_load(f) or {}
                        model_id = persona_data.get("model", {}).get("primary", "")
                        if model_id and _auto_detect_tier:
                            tier = _auto_detect_tier(model_id)
                except Exception as exc:
                    logger.debug(
                        "Could not auto-detect tier for slot %r: %s", slot_name, exc
                    )

            prompt = _load_role_prompt(role, tier, project_root=self.project_root) if _load_role_prompt else ""
            if prompt:
                resolved[slot_name] = prompt
                logger.debug(
                    "Resolved prompt for slot=%r role=%r tier=%r (%d chars)",
                    slot_name, role, tier, len(prompt),
                )
            else:
                logger.debug(
                    "No prompt found for slot=%r role=%r tier=%r", slot_name, role, tier
                )

        return resolved

    def _has_review_gate(self) -> bool:
        """Check if enough support agents are available for the review gate.

        Delegates to the module-level ``_review_gate_available`` helper using
        the on-demand context built during :meth:`run`.  Returns False when the
        context has not been initialised yet (pre-run).

        Note: This method is provided as a convenience for callers that hold a
        FormationRunner reference.  The hot-path inside ``_run_loop_producer``
        calls ``_review_gate_available`` directly to avoid coupling the free
        function to the class.
        """
        ctx = getattr(self, "_on_demand_ctx", None)
        if not ctx:
            return False
        return _review_gate_available(ctx)

    def _build_lane_coros(
        self,
        specs: dict,
        spawn_order: list[str],
        topology: TopologyGraph,
        ctx: Any,
        task: str,
        events: list[dict],
        result_queue: asyncio.Queue,
        debate_done: asyncio.Event,
        max_rounds: int,
        round_timeout: int,
        pass_threshold: float,
        on_demand_ctx: Optional[dict] = None,
    ) -> list:
        """Build coroutines for one lane (primary or secondary).

        Each actor is classified by its role in the topology and wired
        to the appropriate coroutine function.

        Args:
            specs: ActorSpec dict built from the topology's ActorFactory.
            spawn_order: Topological spawn order for this lane's topology.
            topology: The TopologyGraph driving this lane.
            ctx: ZMQ asyncio context.
            task: Mission task string.
            events: Shared events list (appended thread-safely by all actors).
            result_queue: Queue to push (outcome, rounds, artifact, score).
            debate_done: Event set when this lane's producer finishes.
            max_rounds: Maximum debate rounds.
            round_timeout: Per-round timeout in seconds.
            pass_threshold: Score threshold for PASS verdict.
            on_demand_ctx: Optional context dict for on-demand support agents.
                Passed through to loop-producer actors only.

        Returns:
            List of coroutines ready for asyncio.gather.
        """
        coros: list = []

        loop_targets = {
            e.target for e in topology.edges
            if e.edge_type == EdgeType.LOOP
        }
        loop_sources = {
            e.source for e in topology.edges
            if e.edge_type == EdgeType.LOOP
        }
        fanin_targets: dict[str, int] = {}
        for e in topology.edges:
            if e.edge_type == EdgeType.FANIN:
                fanin_targets[e.target] = fanin_targets.get(e.target, 0) + 1

        for name in spawn_order:
            spec = specs[name]

            if spec.node_type == NodeType.API:
                continue  # API actors run post-debate

            if spec.is_entry and name not in loop_targets:
                coros.append(_run_entry_actor(
                    ctx, spec, self.backend, task, events, round_timeout,
                ))

            elif spec.is_entry and name in loop_targets and name not in loop_sources:
                # Entry-point loop producer: this actor is BOTH the first node in its
                # topology AND the loop target (e.g. sapper_2 in
                # "sapper_2->auditor_2->sapper_2(loop)").  There is no upstream actor to
                # send an initial directive, so the actor must self-bootstrap from the
                # task string instead of waiting on inbox.
                coros.append(_run_loop_producer(
                    ctx, spec, self.backend, task, events,
                    result_queue, debate_done,
                    max_rounds, round_timeout,
                    self_bootstrap=True,
                    on_demand_ctx=on_demand_ctx,
                ))

            elif name in loop_targets and name not in loop_sources:
                # Loop producer with upstream entry actor (e.g., Sapper in primary lane).
                coros.append(_run_loop_producer(
                    ctx, spec, self.backend, task, events,
                    result_queue, debate_done,
                    max_rounds, round_timeout,
                    on_demand_ctx=on_demand_ctx,
                ))

            elif name in loop_sources:
                # Loop reviewer (e.g., Auditor / auditor_2).
                coros.append(_run_loop_reviewer(
                    ctx, spec, self.backend, task, events,
                    debate_done, pass_threshold, round_timeout,
                ))

            elif spec.role in RESEARCH_ROLES:
                coros.append(run_research_actor(
                    ctx, spec, self.backend, task, events, round_timeout,
                ))

            elif name in fanin_targets:
                coros.append(_run_forward_actor(
                    ctx, spec, self.backend, task, events,
                    result_queue if spec.is_terminal else None,
                    round_timeout,
                    is_fanin=True,
                    fanin_count=fanin_targets[name],
                ))

            else:
                coros.append(_run_forward_actor(
                    ctx, spec, self.backend, task, events,
                    result_queue if spec.is_terminal else None,
                    round_timeout,
                ))

        return coros

    async def run(
        self,
        task: str,
        code_map: Optional[dict] = None,
        language: str = "python",
        task_plan: str = "",
        project_context: str = "",
        existing_files: Optional[list[str]] = None,
    ) -> FormationResult:
        """Execute the formation for a given task.

        Spawns all actors as asyncio coroutines with ZMQ sockets wired
        according to the topology, runs the debate, and returns a
        FormationResult.

        When a secondary topology is present, both the primary lane and
        secondary lane run in parallel against the same task. Both lanes
        push results to the same result_queue. The first PASS wins; if
        neither produces PASS the primary lane result is used. When
        consensus mode is enabled both auditor verdicts are compared.

        Args:
            task: The mission task string (may include project context header).
            code_map: Optional {filename: content} dict from the project code map
                (built by project_runner after each committed task). When provided
                it is injected into on_demand_ctx so the intel swarm and review
                gate can reason about prior task outputs.
        """
        if zmq is None:
            raise RuntimeError("pyzmq is required for FormationRunner")

        specs = self._factory.build_all()
        spawn_order = self._factory.get_spawn_order()

        # Inject system prompts
        for name, spec in specs.items():
            if name in self.prompts:
                spec.system_prompt = self.prompts[name]

        # Build secondary lane specs (if present)
        secondary_specs: dict = {}
        secondary_spawn_order: list[str] = []
        if self._secondary_factory is not None:
            secondary_specs = self._secondary_factory.build_all()
            secondary_spawn_order = self._secondary_factory.get_spawn_order()
            for name, spec in secondary_specs.items():
                if name in self.prompts:
                    spec.system_prompt = self.prompts[name]

        # Guard against IPC socket collisions from concurrent runners
        if self.mission_id in FormationRunner._active_missions:
            raise RuntimeError(
                f"mission_id '{self.mission_id}' already active — "
                "concurrent FormationRunners must use unique IDs"
            )
        FormationRunner._active_missions.add(self.mission_id)

        # Ensure IPC directory exists
        os.makedirs(self.ipc_dir, exist_ok=True)

        # Clean stale IPC sockets for primary lane
        for name, spec in specs.items():
            if spec.bind_address and spec.bind_address.startswith("ipc://"):
                p = spec.bind_address.replace("ipc://", "")
                try:
                    os.unlink(p)
                except OSError:
                    pass  # File doesn't exist or already cleaned

        # Clean stale IPC sockets for secondary lane
        for name, spec in secondary_specs.items():
            if spec.bind_address and spec.bind_address.startswith("ipc://"):
                p = spec.bind_address.replace("ipc://", "")
                try:
                    os.unlink(p)
                except OSError:
                    pass

        ctx = zmq.asyncio.Context()
        try:
            return await self._run_debate_inner(ctx, task, specs, spawn_order,
                                                 secondary_specs, secondary_spawn_order,
                                                 existing_files, code_map, language,
                                                 task_plan, project_context)
        finally:
            ctx.destroy(linger=0)
            FormationRunner._active_missions.discard(self.mission_id)

    async def _run_debate_inner(
        self, ctx, task, specs, spawn_order,
        secondary_specs, secondary_spawn_order,
        existing_files, code_map, language, task_plan, project_context,
    ) -> "FormationResult":
        """Inner debate loop — extracted so ctx.destroy() is guaranteed in finally."""
        primary_events: list[dict] = []
        secondary_events: list[dict] = []
        result_queue: asyncio.Queue = asyncio.Queue()
        debate_done = asyncio.Event()           # primary lane done signal
        secondary_debate_done = asyncio.Event() # secondary lane done signal
        t0 = time.perf_counter()

        max_rounds = self.formation.debate.max_rounds
        round_timeout = self.formation.debate.round_timeout_s
        pass_threshold = self.formation.debate.pass_threshold

        # Build on-demand context for support layer consultants.
        # Includes ALL personas with ports (except core debate loop actors that
        # are wired via ZMQ: architect, sapper, auditor).  This ensures sapper_2,
        # auditor_2, researcher, and any future roles are reachable by the intel
        # swarm, review gate, and speculative sapper.
        _core_debate_actors = set(self._topology.node_names) if self._topology else set()
        # Roles that are in the topology BUT also needed for on-demand HTTP calls
        # (intel swarm, review gate, etc.).  These get ZMQ wiring AND HTTP access.
        _DUAL_ACCESS_ROLES = frozenset({"researcher"})
        _od_ports: dict[str, int] = {}
        for slot_name, slot in self.formation.persona_slots.items():
            if slot_name in _core_debate_actors and slot_name not in _DUAL_ACCESS_ROLES:
                continue  # Core actors use ZMQ, not HTTP on-demand
            _port = getattr(slot, "port_start", 0)
            if _port:
                _od_ports[slot_name] = _port
        on_demand_ctx: Optional[dict] = None
        if _od_ports:
            # Build prompts for ALL personas with ports (not just support roles)
            _all_od_roles = set(_od_ports.keys())
            on_demand_ctx = {
                "persona_ports": _od_ports,
                "prompts": {
                    name: self.prompts.get(name, f"You are a {name} agent.")
                    for name in _all_od_roles
                },
                "existing_files": existing_files or [],
                # code_map: injected by project_runner so intel swarm and review gate
                # can reason about files produced by prior tasks. Defaults to {} so
                # existing test mocks that don't pass code_map continue to work.
                "code_map": code_map or {},
                "language": language,
                "task_plan": task_plan,
                "project_context": project_context,
                # Memory subsystem handles (set by project_runner if available)
                "memory_store": getattr(self, "_memory_store", None),
                "episode_writer": getattr(self, "_episode_writer", None),
            }
            logger.debug(
                "On-demand context built: %d roles available %s",
                len(_od_ports), list(_od_ports.keys()),
            )
        # Expose on_demand_ctx on the instance so _has_review_gate() can inspect it
        self._on_demand_ctx = on_demand_ctx

        # Build primary lane coroutines
        coros = self._build_lane_coros(
            specs=specs,
            spawn_order=spawn_order,
            topology=self._topology,
            ctx=ctx,
            task=task,
            events=primary_events,
            result_queue=result_queue,
            debate_done=debate_done,
            max_rounds=max_rounds,
            round_timeout=round_timeout,
            pass_threshold=pass_threshold,
            on_demand_ctx=on_demand_ctx,
        )

        # Build secondary lane coroutines (parallel debate lane)
        if self._secondary_factory is not None and self._secondary_topology is not None:
            secondary_coros = self._build_lane_coros(
                specs=secondary_specs,
                spawn_order=secondary_spawn_order,
                topology=self._secondary_topology,
                ctx=ctx,
                task=task,
                events=secondary_events,
                result_queue=result_queue,
                debate_done=secondary_debate_done,
                max_rounds=max_rounds,
                round_timeout=round_timeout,
                pass_threshold=pass_threshold,
                on_demand_ctx=on_demand_ctx,
            )
            coros.extend(secondary_coros)
            logger.info(
                "Secondary lane enabled: %d additional actors (%s)",
                len(secondary_coros),
                secondary_spawn_order,
            )

        logger.info("Spawning %d actors total for formation '%s'",
                     len(coros), self.formation.name)

        # Run all actors concurrently
        _gather_results = await asyncio.gather(*coros, return_exceptions=True)
        for _gr in _gather_results:
            if isinstance(_gr, BaseException):
                logger.error("Actor raised unhandled exception: %s", _gr)

        # Merge events from both lanes, sorted by timestamp
        events = sorted(primary_events + secondary_events, key=lambda e: e.get("ts", 0))

        debate_ms = 0.0
        if len(events) >= 2:
            debate_ms = (events[-1]["ts"] - events[0]["ts"]) * 1000

        # Collect all results produced by both lanes.
        # Pick the first PASS, or the best-scoring FAIL if no PASS.
        all_results: list[tuple] = []
        while not result_queue.empty():
            try:
                all_results.append(result_queue.get_nowait())
            except asyncio.QueueEmpty:
                break

        if not all_results:
            # Fallback: blocking get with short timeout
            try:
                item = await asyncio.wait_for(result_queue.get(), timeout=5.0)
                all_results.append(item)
            except asyncio.TimeoutError:
                logger.error("Result queue timeout — no actor produced outcome")
                all_results = [("QUEUE_TIMEOUT", 0, "", 0.0)]

        # Apply consensus logic if enabled and multiple results available
        outcome, rounds, artifact, score = _select_best_result(
            all_results,
            consensus_enabled=getattr(self.formation.debate, "consensus_enabled", False),
            consensus_mode=getattr(self.formation.debate, "consensus_mode", "majority"),
        )
        logger.info(
            "Formation result from %d lane result(s): %s (score=%.2f)",
            len(all_results), outcome, score,
        )

        # Build transcript from events
        raw_parts = []
        for e in events:
            raw_parts.append(
                f"[{e['actor']}] {e['kind']}: {json.dumps(e['payload'])}"
            )
        raw_transcript = "\n".join(raw_parts)

        # Post-debate: run API actors (e.g., Scribe)
        post_processing: dict = {}
        api_specs = [
            specs[n.name] for n in self._topology.api_nodes
            if n.name in specs
        ]
        if api_specs:
            debate_result = {
                "mission_id": self.mission_id,
                "verdict": outcome,
                "rounds": rounds,
                "score": score,
                "artifact": artifact,
                "transcript": raw_transcript,
            }
            for api_spec in api_specs:
                if api_spec.name in self.prompts:
                    api_spec.system_prompt = self.prompts[api_spec.name]
                try:
                    result = await _run_api_actor(
                        api_spec, self.backend, task,
                        debate_result, round_timeout,
                    )
                    post_processing[api_spec.name] = result
                    # Merge Scribe-style results to top level
                    if "summary" in result:
                        post_processing["summary"] = result["summary"]
                    if "findings" in result:
                        post_processing["findings"] = result["findings"]
                except Exception as e:
                    logger.warning("[%s] Post-processing failed: %s",
                                   api_spec.name, e)
                    post_processing[api_spec.name] = {"error": str(e)}

        total_ms = (time.perf_counter() - t0) * 1000

        return FormationResult(
            task=task,
            mission_id=self.mission_id,
            final_verdict=outcome,
            rounds_taken=rounds,
            total_ms=total_ms,
            debate_ms=debate_ms,
            final_score=score,
            events=events,
            approved_artifact=artifact,
            raw_transcript=raw_transcript,
            post_processing=post_processing,
        )
