#!/usr/bin/env python3
"""G8 Pre-flight — run on GH200 before gate validation to catch infra issues early.

Usage:
    python3 scripts/g8_preflight.py
    python3 scripts/g8_preflight.py --host localhost --ports 8000,8001,8002
    python3 scripts/g8_preflight.py --ports 8001,8002 --skip-api

Exit 0 if all critical checks pass, exit 1 if any critical check fails.
Non-critical failures (WARN) do not affect the exit code.
"""
from __future__ import annotations

import argparse, os, shutil, subprocess, sys, urllib.error, urllib.request
from pathlib import Path

_ROOT = Path(__file__).parent.parent
_IPC_DIR = Path("/tmp/hekaton")
_WARN = "WARN"

def _ok(label, detail=""): print(f"  PASS  {label}" + (f"  ({detail})" if detail else ""))
def _bad(label, detail="", level=None):
    tag = "WARN" if level == _WARN else "FAIL"
    print(f"  {tag}  {label}" + (f"  ({detail})" if detail else ""))


# ── 1. Docker images ──────────────────────────────────────────────────────────

_PY_CMDS  = [("pytest",  ["python3","-m","pytest","--version"]),
             ("flask",   ["python3","-c","import flask;print(flask.__version__)"]),
             ("fastapi", ["python3","-c","import fastapi;print(fastapi.__version__)"])]
_NODE_CMDS= [("jest",    ["npx","--yes","jest","--version"]),
             ("express", ["node","-e","require('express');console.log('ok')"])]

def _img_exists(img):
    return subprocess.run(["docker","image","inspect",img], capture_output=True).returncode == 0

def _drun(img, cmd, timeout=15):
    try:
        r = subprocess.run(["docker","run","--rm",img]+cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout+r.stderr).strip()
    except subprocess.TimeoutExpired: return False, "timeout"
    except FileNotFoundError:         return False, "docker not found"

def check_docker():
    print("\n[Docker images]")
    fails = []
    for img, checks in [("hekaton-python:latest", _PY_CMDS), ("hekaton-node:latest", _NODE_CMDS)]:
        if not _img_exists(img):
            _bad(img, "image not found — run: docker build -t " + img.split(":")[0] + " .")
            fails.append(True); continue
        for tool, cmd in checks:
            ok, out = _drun(img, cmd)
            if ok: _ok(f"{img} → {tool}", out.splitlines()[0][:40] if out else "ok")
            else:  _bad(f"{img} → {tool}", out[:80]); fails.append(True)
    return fails


# ── 2. vLLM endpoints ────────────────────────────────────────────────────────

_LABELS = {8000:"Architect", 8001:"Sapper", 8002:"Auditor"}

def check_vllm(host, ports):
    print("\n[vLLM model endpoints]")
    fails = []
    for port in ports:
        label = _LABELS.get(port, f"port-{port}")
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/v1/models", timeout=5) as r:
                body = r.read(512).decode(errors="replace")
            if "data" in body or "model" in body.lower():
                _ok(f":{port} ({label})", "GET /v1/models OK")
            else:
                _bad(f":{port} ({label})", f"unexpected body: {body[:60]}"); fails.append(True)
        except urllib.error.URLError as e:
            _bad(f":{port} ({label})", str(e.reason)[:80]); fails.append(True)
        except Exception as e:
            _bad(f":{port} ({label})", str(e)[:80]); fails.append(True)
    return fails


# ── 3. Gemini API key ─────────────────────────────────────────────────────────

def check_gemini(skip_api):
    print("\n[Gemini API key]")
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        _bad("GEMINI_API_KEY not set", level=_WARN)
        print("       Set with: export GEMINI_API_KEY=... (or cp .env.example .env && source .env  # see .env.example
        return []
    _ok("GEMINI_API_KEY", f"{key[:8]}...{key[-4:]}")
    if skip_api:
        _ok("Gemini completion test", "skipped (--skip-api)"); return []
    try:
        import litellm; litellm.set_verbose = False  # type: ignore
        resp = litellm.completion(model="gemini/gemini-2.5-flash",
                                  messages=[{"role":"user","content":"say ok"}],
                                  max_tokens=5, temperature=0.0)
        _ok("Gemini completion test", repr((resp.choices[0].message.content or "").strip()))
    except ImportError:
        _bad("litellm not installed", "pip install litellm", level=_WARN)
    except Exception as e:
        _bad("Gemini completion test", str(e)[:100], level=_WARN)
    return []  # API failures are non-critical


# ── 4. Router config ─────────────────────────────────────────────────────────
# Sprint 17 root cause: router.yaml missing on GH200 → all routes defaulted to local

def check_router_config():
    print("\n[Router config]")
    fails = []
    router_path = _ROOT / "config" / "router.yaml"
    if not router_path.exists():
        _bad("config/router.yaml", "file not found — copy from Hetzner before validation")
        return [True]
    _ok("config/router.yaml", "exists")
    try:
        raw = router_path.read_text()
    except OSError as e:
        _bad("config/router.yaml", f"cannot read: {e}"); return [True]
    try:
        import yaml
        cfg = yaml.safe_load(raw)
    except ImportError:
        # yaml not available — fall back to a simple key scan
        cfg = None
        if "providers:" not in raw:
            _bad("config/router.yaml", "no 'providers' key found (install pyyaml for full validation)")
            fails.append(True)
        if "api:" not in raw:
            _bad("config/router.yaml", "no 'api' key found (install pyyaml for full validation)")
            fails.append(True)
        if not fails:
            _ok("config/router.yaml", "key scan OK (pyyaml unavailable)")
        return fails
    except Exception as e:
        _bad("config/router.yaml", f"yaml parse error: {e}"); return [True]

    providers = cfg.get("providers") if isinstance(cfg, dict) else None
    if not isinstance(providers, dict) or "local" not in providers:
        _bad("config/router.yaml providers.local", "missing — router cannot serve local models")
        fails.append(True)
    else:
        _ok("config/router.yaml providers.local", "present")

    api_cfg = cfg.get("api") if isinstance(cfg, dict) else None
    if not isinstance(api_cfg, dict) or not api_cfg:
        _bad("config/router.yaml api", "missing or empty — no API escalation model configured")
        fails.append(True)
    else:
        _ok("config/router.yaml api", f"{list(api_cfg.keys())}")

    return fails


# ── 5. ZMQ IPC directory ─────────────────────────────────────────────────────

def check_ipc():
    print("\n[ZMQ IPC directory]")
    fails = []
    if not _IPC_DIR.exists():
        try:   _IPC_DIR.mkdir(parents=True, mode=0o755); _ok(str(_IPC_DIR), "created")
        except OSError as e: _bad(str(_IPC_DIR), f"cannot create: {e}"); return [True]
    tmp = _IPC_DIR / ".preflight_write_test"
    try:
        tmp.write_text("ok"); tmp.unlink()
        _ok(str(_IPC_DIR), "exists and writable")
    except OSError as e:
        _bad(str(_IPC_DIR), f"not writable: {e}"); fails.append(True)
    return fails


# ── 6. Python imports ─────────────────────────────────────────────────────────

_IMPORTS = [
    ("adversarial_loop_gh200", str(_ROOT/"scripts"/"war-room-mock"),         None),
    ("router",                  str(_ROOT/"war-room-gh200"/"zmq_broker"),     None),
    ("executor.sandbox",        str(_ROOT/"war-room-gh200"),                  _WARN),
    ("workspace.manager",       str(_ROOT/"war-room-gh200"),                  _WARN),
    ("router.litellm_bridge",   str(_ROOT/"war-room-gh200"/"zmq_broker"),     _WARN),
]

def check_imports():
    print("\n[Python imports]")
    fails = []
    for mod, spath, level in _IMPORTS:
        if spath not in sys.path: sys.path.insert(0, spath)
        short = spath.replace(str(_ROOT)+"/", "")
        try:
            __import__(mod); _ok(mod, short)
        except ImportError as e:
            _bad(mod, str(e)[:80], level=level)
            if level != _WARN: fails.append(True)
        except Exception as e:
            detail = f"{type(e).__name__}: {str(e)[:60]}"
            _bad(mod, detail, level=level)
            if level != _WARN: fails.append(True)
    return fails


# ── 7. Disk space ─────────────────────────────────────────────────────────────

def check_disk():
    print("\n[Disk space]")
    free_gb = shutil.disk_usage("/tmp").free / 1024**3
    if free_gb >= 1.0:
        _ok("/tmp free space", f"{free_gb:.1f} GB (>= 1 GB required)")
        return []
    _bad("/tmp free space", f"{free_gb:.2f} GB free — need >= 1 GB")
    return [True]


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Hekaton G8 Pre-flight Validation")
    p.add_argument("--host",     default="localhost", help="vLLM host (default: localhost)")
    p.add_argument("--ports",    default="8000,8001,8002", help="Comma-separated vLLM ports")
    p.add_argument("--skip-api", action="store_true",      help="Skip live Gemini API test")
    args = p.parse_args()

    try:
        ports = [int(x.strip()) for x in args.ports.split(",") if x.strip()]
    except ValueError:
        print(f"ERROR: invalid --ports value: {args.ports!r}"); return 1

    print("=" * 60)
    print("Hekaton G8 Pre-flight Validation")
    print(f"  Host  : {args.host}")
    print(f"  Ports : {ports}")
    print(f"  Root  : {_ROOT}")
    print("=" * 60)

    failures = (check_docker() + check_vllm(args.host, ports) +
                check_gemini(args.skip_api) + check_router_config() + check_ipc() +
                check_imports() + check_disk())

    print("\n" + "=" * 60)
    n = sum(failures)
    if n == 0:
        print("PRE-FLIGHT PASS — infrastructure ready for G8 validation.")
        return 0
    print(f"PRE-FLIGHT FAIL — {n} critical issue(s) must be resolved.")
    print("Fix the FAIL items above before running g8_gh200_validation.py.")
    return 1

if __name__ == "__main__":
    sys.exit(main())
