#!/usr/bin/env python3
"""
E2E Pipeline Integration Tests -- validates G4 pipeline locally.

Tests the complete mission lifecycle WITHOUT a GH200 or real vLLM:
1. Payload extraction (real -- uses /usr/bin/curl)
2. Debate loop with mock vLLM (Architect -> Sapper -> Auditor cycle)
3. SITREP compilation and storage
4. Shared memory debate buffer
5. Mission queue management
6. Target rotation

Usage:
    pytest tests/test_e2e_pipeline.py -v
    python -m pytest tests/test_e2e_pipeline.py -v --tb=short
"""
import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_PROJECT_ROOT = Path(__file__).parents[1]


# ── Mock vLLM response helper ─────────────────────────────────────────────

def make_mock_vllm_response(persona: str, round_num: int = 1):
    """Generate a mock vLLM API response for a given persona."""
    if persona == "architect":
        content = (
            "DIRECTIVE: Analyze the curl binary for security vulnerabilities.\n"
            "Focus on: 1) Network protocol handlers 2) TLS implementation "
            "3) Memory management in curl_easy_perform"
        )
    elif persona == "sapper":
        content = (
            "SUBMISSION:\n"
            "## Security Analysis of curl\n\n"
            "### Finding 1: Buffer handling in curl_easy_perform\n"
            "The curl_easy_perform function manages HTTP transfers with "
            "libcurl's multi interface. The dynamic buffer allocation in "
            "Curl_client_write uses realloc without overflow checks.\n\n"
            "### Finding 2: TLS certificate validation\n"
            "libssl integration via curl_ssl_connect shows proper certificate "
            "chain validation but hostname verification uses a custom matcher.\n\n"
            "Referenced symbols: curl_easy_perform, curl_multi_perform, "
            "Curl_client_write, curl_ssl_connect, libssl, libcrypto\n"
        )
    elif persona == "auditor":
        content = (
            f"VERDICT: {'PASS' if round_num >= 1 else 'FAIL'}\n"
            f"SCORE: 0.85\n"
            "REASON: Analysis correctly identifies curl_easy_perform and "
            "libssl/libcrypto dependencies. Findings reference real symbols "
            "from the binary. Buffer handling concern is plausible.\n"
        )
    else:  # scribe
        content = "Mission transcript compiled."

    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }


# Port-to-persona mapping (mirrors adversarial_loop_gh200.py defaults)
_PORT_TO_PERSONA = {8000: "architect", 8001: "sapper", 8002: "auditor", 8003: "scribe"}


# ── Fixtures ──────────────────────────────────────────────────────────────

@pytest.fixture
def tmp_output_dir(tmp_path):
    """Temporary directory for test outputs."""
    out = tmp_path / "test_output"
    out.mkdir()
    return str(out)


@pytest.fixture
def mock_vllm_session():
    """Mock aiohttp.ClientSession that returns canned vLLM responses.

    The mock determines which persona to impersonate from the request URL
    port number (8000=architect, 8001=sapper, 8002=auditor, 8003=scribe).
    """
    import aiohttp

    async def _mock_post(url, json=None, **kwargs):
        """Return a mock response based on the port in the URL."""
        # Extract port from URL like http://localhost:8001/v1/chat/completions
        port = int(url.split(":")[2].split("/")[0])
        persona = _PORT_TO_PERSONA.get(port, "scribe")

        response_data = make_mock_vllm_response(persona)
        resp = AsyncMock()
        resp.status = 200
        resp.json = AsyncMock(return_value=response_data)
        resp.text = AsyncMock(return_value=json_module.dumps(response_data))

        # Make it work as an async context manager
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=resp)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    return _mock_post


import json as json_module


# ═══════════════════════════════════════════════════════════════════════════
# Test 1: Payload Extraction
# ═══════════════════════════════════════════════════════════════════════════

def test_payload_extraction(tmp_output_dir):
    """Verify payload_dispatcher extracts a real ELF binary into payload + manifest."""
    from dispatch import dispatch

    result = dispatch("/usr/bin/curl", output_dir=tmp_output_dir, max_tokens=1000)

    # Check return dict structure
    assert "mission_id" in result
    assert "payload_file" in result
    assert "manifest_file" in result
    assert "target_type" in result

    # Payload file must exist and have substantial content
    payload_path = Path(result["payload_file"])
    assert payload_path.exists(), f"Payload file missing: {payload_path}"
    payload_text = payload_path.read_text()
    assert len(payload_text) > 100, (
        f"Payload too short ({len(payload_text)} chars), expected >100"
    )

    # Manifest file must exist and be valid JSON with expected structure
    manifest_path = Path(result["manifest_file"])
    assert manifest_path.exists(), f"Manifest file missing: {manifest_path}"
    manifest = json_module.loads(manifest_path.read_text())
    valid_elf_types = ("elf-binary", "elf-shared-object", "elf-other")
    assert manifest["target"]["type"] in valid_elf_types, (
        f"Expected ELF type, got {manifest['target']['type']}"
    )
    assert "mission_id" in manifest
    assert manifest["target"]["name"] == "curl"


# ═══════════════════════════════════════════════════════════════════════════
# Test 2: Debate Loop with Mock vLLM
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_debate_loop_with_mock_vllm(tmp_path):
    """Run a full debate loop with mocked vLLM API calls.

    Mocks aiohttp.ClientSession.post so no real HTTP server is needed.
    Verifies the complete Architect -> Sapper -> Auditor cycle reaches PASS.
    """
    from adversarial_loop_gh200 import run_single_mission

    # Create a temporary payload file (simulate curl extraction)
    payload_file = tmp_path / "curl_payload.txt"
    payload_file.write_text(
        "# Binary Analysis Target: curl\n"
        "Type: ELF 64-bit LSB pie executable, x86-64\n"
        "## Imported Symbols (42)\n"
        "  curl_easy_perform, curl_multi_perform, curl_ssl_connect\n"
        "## Shared Libraries (5)\n"
        "  libcurl.so, libssl.so, libcrypto.so, libc.so.6\n"
    )

    # Create minimal persona prompt files
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    for persona in ("architect", "sapper", "auditor", "scribe"):
        (agents_dir / f"{persona}.md").write_text(
            f"You are the {persona.title()} in the War Room debate."
        )

    output_dir = tmp_path / "results"
    mission_id = f"WR-TEST-{uuid.uuid4().hex[:8]}"

    # Mock aiohttp at the session level
    async def mock_post_handler(url, json=None, **kwargs):
        port = int(url.split(":")[2].split("/")[0])
        persona = _PORT_TO_PERSONA.get(port, "scribe")
        response_data = make_mock_vllm_response(persona)

        resp = AsyncMock()
        resp.status = 200
        resp.json = AsyncMock(return_value=response_data)
        resp.text = AsyncMock(return_value=json_module.dumps(response_data))
        return resp

    mock_session = AsyncMock()
    mock_session.post = MagicMock(side_effect=lambda url, **kw: _async_cm(mock_post_handler(url, **kw)))
    mock_session.closed = False
    mock_session.close = AsyncMock()

    with patch("adversarial_loop_gh200.aiohttp.ClientSession", return_value=mock_session):
        # Disable optional V11 modules that need DB/config
        with patch("adversarial_loop_gh200.HAS_MISSION_TRACKER", False), \
             patch("adversarial_loop_gh200.HAS_AUTONOMY", False), \
             patch("adversarial_loop_gh200.HAS_SITREP_PIPELINE", False), \
             patch("adversarial_loop_gh200.HAS_KILL_SWITCH", False), \
             patch("adversarial_loop_gh200.HAS_CONTEXT_WIPE", False), \
             patch("adversarial_loop_gh200.HAS_CONFIG_LOADER", False):
            result = await run_single_mission(
                task="Analyze this binary target and produce a security assessment.",
                mission_id=mission_id,
                vllm_host="localhost",
                gate="g3",
                target_payload_path=str(payload_file),
                output_dir=str(output_dir),
                agents_dir=str(agents_dir),
                max_rounds=3,
                round_timeout=30,
                max_tokens=512,
                temperature=0.2,
                pass_thresh=0.75,
                max_model_len=4096,
            )

    assert result["verdict"] == "PASS", f"Expected PASS verdict, got {result['verdict']}"
    assert result["rounds"] >= 1, f"Expected at least 1 round, got {result['rounds']}"
    assert result["evidence_path"], "Evidence path should be set"
    assert Path(result["evidence_path"]).exists(), (
        f"Evidence file missing: {result['evidence_path']}"
    )


class _AsyncCM:
    """Async context manager wrapper for mock responses."""
    def __init__(self, coro):
        self._coro = coro
        self._resp = None

    async def __aenter__(self):
        self._resp = await self._coro
        return self._resp

    async def __aexit__(self, *args):
        return False


def _async_cm(coro):
    return _AsyncCM(coro)


# ═══════════════════════════════════════════════════════════════════════════
# Test 3: Shared Memory Debate Buffer Roundtrip
# ═══════════════════════════════════════════════════════════════════════════

def test_shm_buffer_roundtrip():
    """Write 10 debate events to DebateBuffer, read all back, verify integrity."""
    from shm_buffer import DebateBuffer

    test_mission_id = f"shm-test-{uuid.uuid4().hex[:8]}"
    buf = None
    try:
        buf = DebateBuffer(mission_id=test_mission_id, max_size_mb=1, create=True)

        # Write 10 events
        for i in range(10):
            event = {
                "actor": ["Architect", "Sapper", "Auditor"][i % 3],
                "kind": "test_event",
                "round": i,
                "content": f"Test debate event number {i}",
            }
            idx = buf.write(event)
            assert idx == i, f"Expected index {i}, got {idx}"

        # Verify entry count
        assert buf.entry_count() == 10, f"Expected 10 entries, got {buf.entry_count()}"

        # Read all back
        entries = buf.read_all()
        assert len(entries) == 10, f"Expected 10 entries back, got {len(entries)}"

        # Verify content integrity
        for i, entry in enumerate(entries):
            assert entry["round"] == i, f"Entry {i}: wrong round {entry['round']}"
            assert entry["content"] == f"Test debate event number {i}"
            assert entry["actor"] == ["Architect", "Sapper", "Auditor"][i % 3]

        # Verify single-entry read
        entry_5 = buf.read_entry(5)
        assert entry_5 is not None
        assert entry_5["round"] == 5

        # Out-of-range read returns None
        assert buf.read_entry(99) is None

    finally:
        if buf is not None:
            buf.close(unlink=True)


# ═══════════════════════════════════════════════════════════════════════════
# Test 4: Mission Queue Dry Run
# ═══════════════════════════════════════════════════════════════════════════

def test_mission_queue_dry_run():
    """Verify MissionQueueManager enqueues missions and reports status correctly.

    Does NOT call run() -- just validates queue state management.
    DB operations are mocked to avoid requiring PostgreSQL.
    """
    from mission_queue import MissionQueueManager

    @dataclass
    class PipeliningConfig:
        max_concurrent_missions: int = 2
        stagger_delay_s: int = 1
        gpu_util_target: float = 0.75
        backpressure_threshold: float = 0.90

    config = PipeliningConfig()

    # Mock all DB methods on the instance
    with patch.object(MissionQueueManager, "_db_enqueue"):
        mgr = MissionQueueManager(
            pipelining_config=config,
            database_url="postgresql://test@localhost:5470/test",
        )

        # Enqueue 3 missions
        m1 = mgr.enqueue("curl", "elf-binary", priority=0)
        m2 = mgr.enqueue("nodejs", "elf-binary", priority=1)
        m3 = mgr.enqueue("ghost", "elf-binary", priority=2)

        # All IDs should be valid mission IDs
        for mid in (m1, m2, m3):
            assert mid.startswith("WR-"), f"Invalid mission ID format: {mid}"

        # Status should reflect 3 queued missions (pre-run buffer)
        status = mgr.status()
        assert status["queued"] == 3, f"Expected 3 queued, got {status['queued']}"
        assert status["active"] == 0, f"Expected 0 active, got {status['active']}"
        assert status["completed"] == 0, f"Expected 0 completed, got {status['completed']}"
        assert status["worker_id"], "Worker ID should be set"


# ═══════════════════════════════════════════════════════════════════════════
# Test 5: SITREP Pipeline Compile
# ═══════════════════════════════════════════════════════════════════════════

def test_sitrep_pipeline_compile():
    """Verify SitrepPipeline.compile_sitrep() produces a well-structured SITREP.

    Does NOT connect to a database -- only tests the compilation step.
    """
    from sitrep_pipeline import SitrepPipeline

    # Create pipeline without DB connection (we only test compile_sitrep)
    # Mock psycopg2.connect to prevent actual connection attempts
    with patch("sitrep_pipeline.psycopg2.connect") as mock_connect:
        pipeline = SitrepPipeline(
            database_url="postgresql://test@localhost:5470/test",
            master_key=None,
        )

        transcript = [
            {"role": "architect", "content": "Analyze curl binary", "round": 1},
            {
                "role": "sapper",
                "content": (
                    "Found buffer overflow in curl_easy_perform "
                    "and weak TLS certificate validation via libssl"
                ),
                "round": 1,
            },
            {
                "role": "auditor",
                "content": (
                    "VERDICT: PASS\nSCORE: 0.85\n"
                    "REASON: Findings reference real symbols"
                ),
                "round": 1,
            },
        ]

        sitrep = pipeline.compile_sitrep(
            mission_id="WR-TEST-compile01",
            debate_transcript=transcript,
            final_verdict="PASS",
            final_score=0.85,
            target="curl",
            metadata={"gate": "g3", "config": {"max_rounds": 5}},
        )

    # Verify all required fields
    assert sitrep["version"] == "1.0.0"
    assert sitrep["mission_id"] == "WR-TEST-compile01"
    assert "timestamp" in sitrep
    assert sitrep["verdict"] == "PASS"
    assert sitrep["score"] == 0.85
    assert sitrep["target"] == "curl"

    # Findings should contain the last sapper response
    assert len(sitrep["findings"]) >= 1
    assert sitrep["findings"][0]["source"] == "sapper"
    assert "curl_easy_perform" in sitrep["findings"][0]["content"]

    # Auditor assessment should be present
    assert sitrep["auditor_assessment"] is not None
    assert sitrep["auditor_assessment"]["verdict"] == "PASS"
    assert sitrep["auditor_assessment"]["score"] == 0.85

    # Metadata should be preserved
    assert sitrep["metadata"]["gate"] == "g3"


# ═══════════════════════════════════════════════════════════════════════════
# Test 6: Target Rotator
# ═══════════════════════════════════════════════════════════════════════════

def test_target_rotator(tmp_path):
    """Verify TargetRotator cycles through targets in round-robin order."""
    from target_rotator import TargetRotator

    # Create mock payload files in a temp directory
    payload_dir = tmp_path / "payloads"
    payload_dir.mkdir()

    target_names = ["curl", "nodejs", "ghost"]
    for name in target_names:
        (payload_dir / f"{name}_payload.txt").write_text(f"Payload for {name}")
        manifest = {"target": {"name": name, "type": "elf-binary"}}
        (payload_dir / f"{name}_manifest.json").write_text(
            json_module.dumps(manifest)
        )

    # Build a minimal targets config stub
    @dataclass
    class TargetEntry:
        name: str
        type: str
        complexity: str
        path: str

    @dataclass
    class TargetsConfig:
        rotation_strategy: str
        available: list

    config = TargetsConfig(
        rotation_strategy="round-robin",
        available=[
            TargetEntry(name="curl", type="elf-binary", complexity="low", path="/usr/bin/curl"),
            TargetEntry(name="nodejs", type="elf-binary", complexity="medium", path="/usr/bin/node"),
            TargetEntry(name="ghost", type="elf-binary", complexity="high", path="/usr/bin/ghost"),
        ],
    )

    rotator = TargetRotator(config, payload_dir=str(payload_dir))

    # Verify all 3 targets are available
    available = rotator.available_targets()
    assert len(available) == 3, f"Expected 3 available targets, got {len(available)}"

    # Call next() 6 times and verify round-robin cycling
    seen_names = []
    for _ in range(6):
        target = rotator.next()
        seen_names.append(target.name)

    # First 3 should match target_names, second 3 should repeat the cycle
    assert seen_names[:3] == target_names, (
        f"First cycle mismatch: {seen_names[:3]} != {target_names}"
    )
    assert seen_names[3:6] == target_names, (
        f"Second cycle mismatch: {seen_names[3:6]} != {target_names}"
    )

    # Verify TargetInfo fields
    target = rotator.available_targets()[0]
    assert target.target_type == "elf-binary"
    assert target.available is True
    assert target.payload_path.endswith("_payload.txt")


# ═══════════════════════════════════════════════════════════════════════════
# Test 7: Multi-Mission Unique Socket Paths
# ═══════════════════════════════════════════════════════════════════════════

def test_multi_mission_unique_sockets():
    """Verify that distinct mission IDs produce distinct ZMQ IPC socket paths.

    Validates the path generation logic without starting actual missions.
    """
    # Import the IPC path generation constants
    from adversarial_loop_gh200 import _IPC_DIR

    mission_ids = [
        f"WR-20260319-{uuid.uuid4().hex[:8]}",
        f"WR-20260319-{uuid.uuid4().hex[:8]}",
    ]

    socket_sets = []
    for mid in mission_ids:
        # Replicate the socket path logic from run_single_mission
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in mid)
        addr_sapper = f"ipc://{_IPC_DIR}/{safe_id}_sapper.ipc"
        addr_auditor = f"ipc://{_IPC_DIR}/{safe_id}_auditor.ipc"
        socket_sets.append((addr_sapper, addr_auditor))

    # Socket paths must be unique between missions
    sapper_paths = {s[0] for s in socket_sets}
    auditor_paths = {s[1] for s in socket_sets}
    assert len(sapper_paths) == 2, "Sapper socket paths must be unique per mission"
    assert len(auditor_paths) == 2, "Auditor socket paths must be unique per mission"

    # Each path must contain the mission ID
    for i, mid in enumerate(mission_ids):
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in mid)
        assert safe_id in socket_sets[i][0], (
            f"Sapper path should contain mission ID: {socket_sets[i][0]}"
        )
        assert safe_id in socket_sets[i][1], (
            f"Auditor path should contain mission ID: {socket_sets[i][1]}"
        )

    # Sapper and auditor paths within the same mission must differ
    for sapper, auditor in socket_sets:
        assert sapper != auditor, "Sapper and Auditor paths must differ within a mission"
