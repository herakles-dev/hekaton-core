"""Tests for payload_dispatcher extract.py — binary profiling."""
from pathlib import Path
from unittest.mock import patch
from dataclasses import asdict

from extract import (
    BinaryProfile, extract_file_info, extract_dynamic_symbols,
    extract_libraries, extract_strings, format_summary, profile_binary,
)


class TestFormatSummary:
    def _make_profile(self, **overrides) -> BinaryProfile:
        defaults = {
            "path": "/usr/bin/test",
            "file_type": "ELF 64-bit LSB pie executable",
            "arch": "x86-64",
            "size_bytes": 100000,
            "is_stripped": False,
            "is_static": False,
            "dynamic_symbols": [{"name": "main", "type": "T"}],
            "imported_libs": ["libc.so.6"],
            "sections": [{"name": ".text", "type": "PROGBITS", "size": "1234"}],
            "interesting_strings": ["https://example.com"],
            "exports": ["main"],
            "imports": ["printf", "malloc"],
        }
        defaults.update(overrides)
        return BinaryProfile(**defaults)

    def test_basic_output(self):
        profile = self._make_profile()
        text = format_summary(profile, max_tokens=2000)
        assert "test" in text
        assert "x86-64" in text
        assert "libc.so.6" in text

    def test_token_cap(self):
        """Output is capped at max_tokens * 4 chars."""
        profile = self._make_profile(
            interesting_strings=["x" * 100] * 200  # lots of strings
        )
        text = format_summary(profile, max_tokens=500)
        assert len(text) <= 500 * 4 + 100  # some slack for truncation message

    def test_truncation_marker(self):
        profile = self._make_profile(
            interesting_strings=["long_string_" * 20] * 100
        )
        text = format_summary(profile, max_tokens=200)
        assert "truncated" in text.lower()

    def test_empty_sections(self):
        profile = self._make_profile(sections=[], imported_libs=[], interesting_strings=[])
        text = format_summary(profile)
        assert "Binary Analysis Target" in text


class TestProfileBinary:
    def test_real_binary(self):
        """Profile /usr/bin/true — should always exist on Linux."""
        binary = "/usr/bin/true"
        if not Path(binary).exists():
            return  # skip if not available
        profile = profile_binary(binary)
        assert profile.size_bytes > 0
        assert profile.arch in ("x86-64", "aarch64", "ARM", "x86", "")

    def test_nonexistent_binary(self):
        """Should raise FileNotFoundError."""
        try:
            profile_binary("/nonexistent/binary")
            assert False, "Should have raised"
        except FileNotFoundError:
            pass


class TestExtractStrings:
    @patch("extract.run_cmd")
    def test_filters_interesting(self, mock_cmd):
        mock_cmd.return_value = (
            "https://example.com/api\n"
            "boring plain text\n"
            "/etc/ssl/certs\n"
            "password_hash\n"
            "short\n"
        )
        result = extract_strings("/fake")
        assert any("https://" in s for s in result)
        assert any("/etc/" in s for s in result)
        assert any("password" in s.lower() for s in result)

    @patch("extract.run_cmd")
    def test_max_count(self, mock_cmd):
        # Generate many interesting strings
        lines = [f"https://example.com/{i}" for i in range(200)]
        mock_cmd.return_value = "\n".join(lines)
        result = extract_strings("/fake", max_count=80)
        assert len(result) <= 80
