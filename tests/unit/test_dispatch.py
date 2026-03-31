"""Tests for payload_dispatcher dispatch.py — mission preparation."""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

from dispatch import dispatch, classify_target, estimate_complexity
from extract import BinaryProfile


class TestClassifyTarget:
    def _profile(self, file_type: str) -> BinaryProfile:
        return BinaryProfile(path="/test", file_type=file_type)

    def test_elf_executable(self):
        assert classify_target(self._profile("ELF 64-bit LSB pie executable")) == "elf-binary"

    def test_elf_shared_object(self):
        assert classify_target(self._profile("ELF 64-bit LSB shared object")) == "elf-shared-object"

    def test_pe_binary(self):
        assert classify_target(self._profile("PE32+ executable (console) x86-64")) == "pe-binary"

    def test_unknown(self):
        assert classify_target(self._profile("ASCII text")) == "unknown"


class TestEstimateComplexity:
    def _profile(self, size_bytes: int = 1000, sym_count: int = 10, lib_count: int = 3):
        p = BinaryProfile(path="/test")
        p.size_bytes = size_bytes
        p.dynamic_symbols = [{"name": f"s{i}", "type": "T"} for i in range(sym_count)]
        p.imported_libs = [f"lib{i}.so" for i in range(lib_count)]
        return p

    def test_low(self):
        assert estimate_complexity(self._profile(1000, 10, 3)) == "low"

    def test_medium(self):
        assert estimate_complexity(self._profile(20_000_000, 500, 10)) == "medium"

    def test_high(self):
        assert estimate_complexity(self._profile(200_000_000, 15000, 50)) == "high"


class TestDispatch:
    def test_dispatch_real_binary(self):
        """Dispatch /usr/bin/true — always available on Linux."""
        binary = "/usr/bin/true"
        if not Path(binary).exists():
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            result = dispatch(
                binary_path=binary,
                output_dir=tmpdir,
                mission_id="test-mission-001",
                max_tokens=500,
            )

            assert result["mission_id"] == "test-mission-001"
            assert Path(result["payload_file"]).exists()
            assert Path(result["manifest_file"]).exists()
            assert result["payload_chars"] > 0

            # Verify manifest structure
            manifest = json.loads(Path(result["manifest_file"]).read_text())
            assert manifest["mission_id"] == "test-mission-001"
            assert manifest["target"]["name"] == "true"
            assert manifest["target"]["size_bytes"] > 0
            assert manifest["mission_config"]["max_rounds"] == 5
            assert len(manifest["mission_config"]["personas"]) == 4
            assert "created_at" in manifest

    def test_dispatch_auto_mission_id(self):
        """Auto-generated mission ID starts with 'mission-{target}'."""
        binary = "/usr/bin/true"
        if not Path(binary).exists():
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            result = dispatch(binary_path=binary, output_dir=tmpdir)
            assert result["mission_id"].startswith("mission-true-")

    def test_dispatch_nonexistent_binary(self):
        """Should raise FileNotFoundError."""
        try:
            dispatch("/nonexistent/binary")
            assert False, "Should have raised"
        except FileNotFoundError:
            pass

    def test_dispatch_custom_config(self):
        """Custom max_rounds, timeout, personas."""
        binary = "/usr/bin/true"
        if not Path(binary).exists():
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            result = dispatch(
                binary_path=binary,
                output_dir=tmpdir,
                max_rounds=10,
                round_timeout=120,
                personas=["sapper", "auditor"],
            )

            manifest = json.loads(Path(result["manifest_file"]).read_text())
            assert manifest["mission_config"]["max_rounds"] == 10
            assert manifest["mission_config"]["round_timeout_seconds"] == 120
            assert manifest["mission_config"]["personas"] == ["sapper", "auditor"]
