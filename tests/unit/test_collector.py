"""Tests for sitrep_collector — SITREP decryption and report generation."""
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

from collector import SitrepCollector, derive_mission_key, decrypt_sitrep


class TestKeyDerivation:
    def test_deterministic(self):
        key = os.urandom(32)
        k1 = derive_mission_key(key, "mission-001")
        k2 = derive_mission_key(key, "mission-001")
        assert k1 == k2

    def test_different_missions(self):
        key = os.urandom(32)
        k1 = derive_mission_key(key, "mission-001")
        k2 = derive_mission_key(key, "mission-002")
        assert k1 != k2

    def test_compatible_with_pipeline(self):
        """Key derivation must match sitrep_pipeline.py."""
        from sitrep_pipeline import derive_mission_key as pipeline_derive
        key = os.urandom(32)
        mid = "test-mission-xyz"
        assert derive_mission_key(key, mid) == pipeline_derive(key, mid)


class TestEncryptDecryptRoundTrip:
    def test_round_trip(self):
        """Encrypt with sitrep_pipeline, decrypt with collector."""
        from sitrep_pipeline import encrypt_sitrep
        key = os.urandom(32)
        plaintext = b'{"verdict": "PASS", "score": 0.85}'
        encrypted = encrypt_sitrep(key, plaintext)
        decrypted = decrypt_sitrep(key, encrypted)
        assert decrypted == plaintext

    def test_json_payload_round_trip(self):
        from sitrep_pipeline import encrypt_sitrep
        master = os.urandom(32)
        mission_id = "rtrip-test"
        mission_key = derive_mission_key(master, mission_id)

        payload = {
            "summary": "Curl binary analyzed",
            "transcript": [
                {"role": "architect", "content": "Directing analysis", "round": 1},
                {"role": "sapper", "content": "Building exploit", "round": 1},
            ],
            "verdict": "PASS",
            "score": 0.92,
        }
        plaintext = json.dumps(payload).encode("utf-8")
        encrypted = encrypt_sitrep(mission_key, plaintext)
        decrypted = decrypt_sitrep(mission_key, encrypted)
        assert json.loads(decrypted) == payload


class TestCollectorFromFile:
    def test_collect_from_file(self):
        from sitrep_pipeline import encrypt_sitrep
        master = os.urandom(32)
        mission_id = "file-test-001"
        mission_key = derive_mission_key(master, mission_id)

        payload = {"verdict": "PASS", "summary": "Test report"}
        encrypted = encrypt_sitrep(mission_key, json.dumps(payload).encode())

        with tempfile.TemporaryDirectory() as tmpdir:
            enc_file = Path(tmpdir) / "encrypted.bin"
            enc_file.write_bytes(encrypted)

            collector = SitrepCollector(
                output_dir=tmpdir,
                master_key=master,
            )
            result = collector.collect_from_file(str(enc_file), mission_id)
            assert result["decrypted"] is True
            assert result["payload"]["verdict"] == "PASS"
            assert result["payload"]["summary"] == "Test report"

    def test_collect_without_key_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            enc_file = Path(tmpdir) / "encrypted.bin"
            enc_file.write_bytes(os.urandom(100))

            collector = SitrepCollector(output_dir=tmpdir, master_key=None)
            try:
                collector.collect_from_file(str(enc_file), "test")
                assert False, "Should have raised ValueError"
            except ValueError as e:
                assert "HEKATON_MASTER_KEY" in str(e)


class TestFormatReport:
    def test_format_complete_report(self):
        collector = SitrepCollector(output_dir="/tmp")
        sitrep = {
            "mission_id": "fmt-test",
            "target": "curl",
            "verdict": "PASS",
            "score": 0.88,
            "encrypted": True,
            "payload": {
                "summary": "Binary analysis complete",
                "transcript": [
                    {"role": "architect", "content": "Starting analysis", "round": 1},
                ],
            },
        }
        report = collector.format_report(sitrep)
        assert "fmt-test" in report
        assert "curl" in report
        assert "PASS" in report
        assert "0.88" in report
        assert "Binary analysis complete" in report
        assert "ARCHITECT" in report

    def test_format_no_payload(self):
        collector = SitrepCollector(output_dir="/tmp")
        sitrep = {
            "mission_id": "empty",
            "target": "test",
            "verdict": "FAIL",
            "score": 0.2,
            "encrypted": False,
            "payload": None,
        }
        report = collector.format_report(sitrep)
        assert "No payload available" in report


class TestSaveReport:
    def test_save_creates_files(self):
        from sitrep_pipeline import encrypt_sitrep
        master = os.urandom(32)

        with tempfile.TemporaryDirectory() as tmpdir:
            collector = SitrepCollector(output_dir=tmpdir, master_key=master)
            sitrep = {
                "mission_id": "save-test",
                "target": "test",
                "verdict": "PASS",
                "score": 0.9,
                "encrypted": False,
                "payload": {"summary": "saved"},
            }
            report_path = collector.save_report(sitrep)
            assert Path(report_path).exists()
            assert "save-test" in report_path

            # Check JSON file also created
            json_file = report_path.replace(".txt", ".json")
            assert Path(json_file).exists()
            data = json.loads(Path(json_file).read_text())
            assert data["mission_id"] == "save-test"
