"""SITREP pipeline for the Hekaton War Room.

Compiles debate results into structured SITREPs, encrypts with AES-256-GCM,
and writes to PostgreSQL. Implements V11 artifact handoff equivalent.

Encryption format (compatible with Rust secure-bridge/src/crypto.rs):
    nonce (12 bytes) || ciphertext || tag (16 bytes)

SITREP compilation modes:
    api      -- Gemini Flash via litellm (requires GEMINI_API_KEY + litellm installed)
    template -- Pure Python template (always available, used as fallback)

Override with HEKATON_SCRIBE_MODE=template to force template mode.
"""

import hashlib
import hmac
import json
import logging
import os
import pathlib
from datetime import datetime, timezone
from typing import Any, Optional

import psycopg2
from psycopg2.extras import Json

try:
    import litellm
    litellm.set_verbose = False
    HAS_LITELLM = True
except ImportError:
    HAS_LITELLM = False

logger = logging.getLogger(__name__)


def derive_mission_key(master_key: bytes, mission_id: str) -> bytes:
    """Derive a per-mission encryption key using HMAC-SHA256.

    Compatible with the Rust derive_mission_key() in crypto.rs.

    Args:
        master_key: 32-byte master key
        mission_id: Mission UUID string

    Returns:
        32-byte derived key
    """
    data = mission_id.encode("utf-8") + b"hekaton-sitrep-v1"
    return hmac.new(master_key, data, hashlib.sha256).digest()


def encrypt_sitrep(key: bytes, plaintext: bytes) -> bytes:
    """Encrypt SITREP data with AES-256-GCM.

    Output format: nonce (12 bytes) || ciphertext || tag (16 bytes)
    Compatible with Rust decrypt_aes256_gcm() in crypto.rs.

    Args:
        key: 32-byte encryption key
        plaintext: Data to encrypt

    Returns:
        Encrypted bytes (nonce || ciphertext || tag)
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)  # 96-bit nonce
    aesgcm = AESGCM(key)
    # AESGCM.encrypt returns ciphertext || tag (tag is last 16 bytes)
    ciphertext_with_tag = aesgcm.encrypt(nonce, plaintext, None)
    return nonce + ciphertext_with_tag


def decrypt_sitrep(key: bytes, encrypted: bytes) -> bytes:
    """Decrypt SITREP data encrypted with AES-256-GCM.

    Args:
        key: 32-byte encryption key
        encrypted: nonce (12 bytes) || ciphertext || tag (16 bytes)

    Returns:
        Decrypted plaintext bytes

    Raises:
        ValueError: If data is too short or decryption fails
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(encrypted) < 28:  # 12 (nonce) + 16 (tag) minimum
        raise ValueError(f"Encrypted data too short: {len(encrypted)} bytes (min 28)")

    nonce = encrypted[:12]
    ciphertext_with_tag = encrypted[12:]
    aesgcm = AESGCM(key)
    return aesgcm.decrypt(nonce, ciphertext_with_tag, None)


class SitrepPipeline:
    """Compiles, encrypts, and stores SITREPs."""

    def __init__(
        self,
        database_url: str = "postgresql://hekaton@localhost:5470/hekaton",
        master_key: Optional[bytes] = None,
    ):
        """Initialize the SITREP pipeline.

        Args:
            database_url: PostgreSQL connection string
            master_key: 32-byte master encryption key. If None, reads from
                       HEKATON_MASTER_KEY env var (hex-encoded).
        """
        self.database_url = database_url

        if master_key is not None:
            self._master_key = master_key
        else:
            key_hex = os.environ.get("HEKATON_MASTER_KEY")
            if key_hex:
                self._master_key = bytes.fromhex(key_hex)
            else:
                self._master_key = None  # Encryption disabled

        self._conn = None
        self._scribe_prompt = self._load_scribe_prompt()

    def _load_scribe_prompt(self) -> Optional[str]:
        """Load the Scribe system prompt from war-room-gh200/agents/scribe.md.

        Walks up from __file__ to locate the agents directory so this works
        regardless of the current working directory.

        Returns:
            The prompt text, or None if the file cannot be found/read.
        """
        # Walk up from this file's directory to find war-room-gh200/agents/scribe.md
        current = pathlib.Path(__file__).resolve().parent
        for _ in range(6):  # at most 6 levels up
            candidate = current / "war-room-gh200" / "agents" / "scribe.md"
            if candidate.exists():
                try:
                    prompt = candidate.read_text(encoding="utf-8")
                    logger.debug("Scribe prompt loaded from %s", candidate)
                    return prompt
                except OSError as exc:
                    logger.warning("Failed to read scribe.md: %s", exc)
                    return None
            current = current.parent
        logger.warning(
            "scribe.md not found (searched up from %s); LLM SITREP disabled",
            pathlib.Path(__file__).resolve().parent,
        )
        return None

    @property
    def conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.database_url)
            self._conn.autocommit = True
        return self._conn

    @property
    def encryption_enabled(self) -> bool:
        return self._master_key is not None and len(self._master_key) == 32

    @property
    def scribe_mode(self) -> str:
        """Current SITREP compilation mode: 'api' or 'template'."""
        mode = os.environ.get("HEKATON_SCRIBE_MODE", "api").lower()
        if (
            mode == "api"
            and HAS_LITELLM
            and self._scribe_prompt
            and os.environ.get("GEMINI_API_KEY")
        ):
            return "api"
        return "template"

    def compile_sitrep_llm(
        self,
        mission_id: str,
        debate_transcript: list[dict],
        final_verdict: str,
        final_score: float,
        target: str,
        metadata: Optional[dict] = None,
    ) -> Optional[dict]:
        """Compile a SITREP via Gemini Flash (litellm).

        Formats the full debate transcript as readable text, sends it to
        gemini/gemini-2.5-flash with the Scribe system prompt, and parses the
        JSON response.  Returns None on any failure so the caller can fall back
        to the template path.

        Args:
            mission_id: Mission UUID
            debate_transcript: List of round dicts with role, content, etc.
            final_verdict: "PASS", "FAIL", "TIMEOUT", or "CONVERGENCE_FAILURE"
            final_score: Final Auditor confidence score
            target: Target name
            metadata: Additional metadata (model versions, config, etc.)

        Returns:
            Parsed SITREP dict if successful, or None on any error.
        """
        # Format transcript as readable text for the LLM
        transcript_lines = []
        for entry in debate_transcript:
            role = entry.get("role", "unknown").upper()
            rnd = entry.get("round", "?")
            content = entry.get("content", "")
            transcript_lines.append(f"[Round {rnd}] {role}: {content}")
        transcript_text = "\n".join(transcript_lines)

        user_msg = (
            f"Compile a SITREP for the following War Room mission.\n\n"
            f"mission_id: {mission_id}\n"
            f"target: {target}\n"
            f"final_verdict: {final_verdict}\n"
            f"final_score: {final_score}\n"
            f"rounds: {len(debate_transcript)}\n\n"
            f"=== DEBATE TRANSCRIPT ===\n"
            f"{transcript_text}\n"
            f"=== END TRANSCRIPT ===\n\n"
            f"Output ONLY valid JSON — no markdown, no code fences, no extra text."
        )

        messages = [
            {"role": "system", "content": self._scribe_prompt},
            {"role": "user", "content": user_msg},
        ]

        try:
            response = litellm.completion(
                model="gemini/gemini-2.5-flash",
                messages=messages,
                max_tokens=2000,
                temperature=0.1,
            )
            raw = response.choices[0].message.content.strip()
        except Exception as exc:
            logger.warning("Gemini Flash API call failed: %s", exc)
            return None

        # Strip markdown fences if the model wrapped the output anyway
        if raw.startswith("```"):
            raw = raw.split("```", 2)[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.rsplit("```", 1)[0].strip()

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("Gemini Flash returned invalid JSON: %s — raw=%r", exc, raw[:200])
            return None

        required_keys = {"mission_id", "verdict", "findings"}
        if not required_keys.issubset(parsed.keys()):
            missing = required_keys - parsed.keys()
            logger.warning("LLM SITREP missing required keys: %s", missing)
            return None

        # Attach pipeline metadata not produced by the LLM
        parsed.setdefault("version", "1.0.0")
        parsed.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        parsed.setdefault("target", target)
        parsed.setdefault("score", final_score)
        parsed.setdefault("rounds_count", len(debate_transcript))
        parsed.setdefault("metadata", metadata or {})
        parsed["scribe_mode"] = "api"

        return parsed

    def compile_sitrep(
        self,
        mission_id: str,
        debate_transcript: list[dict],
        final_verdict: str,
        final_score: float,
        target: str,
        metadata: Optional[dict] = None,
    ) -> dict:
        """Compile debate results into a structured SITREP.

        Tries LLM-powered summarization (Gemini Flash) first; falls back to
        the template-based path if the LLM is unavailable or returns an error.

        Override compilation mode with HEKATON_SCRIBE_MODE=template to skip LLM.

        Args:
            mission_id: Mission UUID
            debate_transcript: List of round dicts with role, content, etc.
            final_verdict: "PASS" or "FAIL"
            final_score: Final Auditor confidence score
            target: Target name
            metadata: Additional metadata (model versions, config, etc.)

        Returns:
            Structured SITREP dict ready for encryption and storage.
        """
        # --- LLM path (Gemini Flash via litellm) ---
        if (
            os.environ.get("HEKATON_SCRIBE_MODE", "api").lower() != "template"
            and HAS_LITELLM
            and self._scribe_prompt
            and os.environ.get("GEMINI_API_KEY")
        ):
            llm_result = self.compile_sitrep_llm(
                mission_id, debate_transcript, final_verdict, final_score, target, metadata
            )
            if llm_result is not None:
                logger.info(
                    "SITREP compiled via Gemini Flash (mission=%s, verdict=%s)",
                    mission_id,
                    final_verdict,
                )
                return llm_result
            logger.warning(
                "LLM SITREP failed, falling back to template (mission=%s)", mission_id
            )

        # --- Template path (always available) ---
        logger.info(
            "SITREP compiled via template (mission=%s, verdict=%s)",
            mission_id,
            final_verdict,
        )
        now = datetime.now(timezone.utc).isoformat()

        # Extract findings from the last Sapper response
        findings = []
        for entry in reversed(debate_transcript):
            if entry.get("role") == "sapper":
                findings.append({
                    "source": "sapper",
                    "content": entry.get("content", ""),
                    "round": entry.get("round", 0),
                })
                break

        # Extract Auditor assessment
        auditor_assessment = None
        for entry in reversed(debate_transcript):
            if entry.get("role") == "auditor":
                auditor_assessment = {
                    "verdict": final_verdict,
                    "score": final_score,
                    "content": entry.get("content", ""),
                    "round": entry.get("round", 0),
                }
                break

        sitrep = {
            "version": "1.0.0",
            "mission_id": mission_id,
            "timestamp": now,
            "target": target,
            "verdict": final_verdict,
            "score": final_score,
            "rounds_count": len(debate_transcript),
            "executive_summary": f"War Room analysis of '{target}': {final_verdict} (score: {final_score:.2f})",
            "findings": findings,
            "auditor_assessment": auditor_assessment,
            "transcript_rounds": len(debate_transcript),
            "metadata": metadata or {},
            "scribe_mode": "template",
        }

        return sitrep

    def encrypt_and_store(
        self,
        mission_id: str,
        sitrep: dict,
    ) -> int:
        """Encrypt a SITREP and store it in PostgreSQL.

        Args:
            mission_id: Mission UUID
            sitrep: Compiled SITREP dict

        Returns:
            The sitrep row ID.
        """
        plaintext = json.dumps(sitrep, indent=2).encode("utf-8")
        encrypted_blob = None

        if self.encryption_enabled:
            mission_key = derive_mission_key(self._master_key, mission_id)
            encrypted_blob = encrypt_sitrep(mission_key, plaintext)

        # Count findings
        findings_count = len(sitrep.get("findings", []))

        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO sitreps
                   (mission_id, findings_count, payload, encrypted_blob)
                   VALUES (%s, %s, %s, %s)
                   RETURNING id""",
                (mission_id, findings_count, Json(sitrep), encrypted_blob),
            )
            return cur.fetchone()[0]

    def process(
        self,
        mission_id: str,
        debate_transcript: list[dict],
        final_verdict: str,
        final_score: float,
        target: str,
        metadata: Optional[dict] = None,
    ) -> tuple[dict, int]:
        """Full pipeline: compile -> encrypt -> store.

        Args:
            mission_id: Mission UUID
            debate_transcript: List of round dicts
            final_verdict: "PASS" or "FAIL"
            final_score: Final Auditor score
            target: Target name
            metadata: Additional metadata

        Returns:
            Tuple of (sitrep_dict, sitrep_row_id)
        """
        sitrep = self.compile_sitrep(
            mission_id, debate_transcript, final_verdict, final_score, target, metadata
        )
        row_id = self.encrypt_and_store(mission_id, sitrep)
        return sitrep, row_id

    def close(self):
        """Close the database connection."""
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
