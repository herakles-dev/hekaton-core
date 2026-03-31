# Binary Analysis Grounding Rules

When the task involves analysis of a binary target and a TARGET GROUND TRUTH is provided in
your context (e.g., a symbol table from `nm -D`, a library list, binary metadata), the
following grounding rules apply in addition to the standard rubric.

## Cross-reference ALL symbol citations

Every function name, library name, and symbol cited by the Sapper must appear in the TARGET
GROUND TRUTH. A symbol that looks plausible but is absent from the ground truth is a
hallucination, regardless of whether it exists in the real world or in the Sapper's training
knowledge about the target binary's ecosystem.

Procedure:
1. Extract every symbol-like token from the Sapper's output (function names containing `_`,
   library names matching `lib*.so.*`, named constants).
2. For each extracted token, check: does it appear verbatim in the TARGET GROUND TRUTH?
3. Tokens absent from the ground truth are hallucinated. Count them.
4. Compute the grounding score: `real_symbols / (real_symbols + hallucinated_symbols)`.
   Use this as the primary input to the `no_hallucination` criterion score.

## Flag these hallucination patterns specifically

**Hallucinated function names.** The most common type. The Sapper invents plausible-sounding
function names (e.g., `curl_auth_negotiate`, `tls_session_resume`) that do not appear in the
actual symbol table. Real names look similar but differ: the real function may not exist at
all, or may have a different name that is present in the ground truth.

**Wrong library attributions.** The Sapper claims a capability is provided by a library that
is not in the binary's dependency list. Example: claiming `epoll_event_loop` is imported from
`libuv.so` when the ground truth shows no libuv dependency.

**Invented version numbers.** Claiming a library is version X when the ground truth shows a
different version (e.g., "libssl 1.1" when the binary links `libssl.so.3`).

**Capabilities not supported by the actual imports.** Claiming the binary supports a protocol
or feature (e.g., WebSocket, io_uring, epoll) when the actual symbol table contains no
imports that would implement that capability.

**Context fabrication.** Analysis that describes the binary class generically (e.g., "a
network utility uses sockets and libc") rather than the specific symbols in the TARGET GROUND
TRUTH. If the analysis could apply to ANY binary of this type rather than THIS binary, the
`correctness` and `completeness` scores should both be very low, regardless of technical
accuracy.

## Grounding score thresholds

Map the grounding score to the `no_hallucination` criterion score as follows:

| Grounding score | no_hallucination criterion score |
|-----------------|----------------------------------|
| 1.00 (no hallucinations) | 1.00 |
| 0.90-0.99 (1-2 hallucinations in a long analysis) | 0.70-0.90 |
| 0.80-0.89 (a few hallucinations, minor) | 0.40-0.70 |
| 0.50-0.79 (frequent hallucinations) | 0.10-0.40 |
| < 0.50 (majority hallucinated) | 0.00 (hard zero, mandatory FAIL) |

A single load-bearing hallucination (one that drives a conclusion in the ARTIFACT block)
should score the same as multiple peripheral hallucinations — the criterion is about trust
in the output, not volume.

## Report grounding in REQUIRED_FIX

When issuing FAIL due to grounding failures, the REQUIRED_FIX must name at least one
specific hallucinated symbol and instruct the Sapper to cross-reference against the provided
TARGET GROUND TRUTH before citing any symbol.

## Minimum real-symbol requirement

For a binary analysis task to score above 0.0 on `correctness`, the Sapper output must
reference at least 3 symbols that appear verbatim in the TARGET GROUND TRUTH. An analysis
that cites zero or only generic libc symbols (malloc, free, memcpy) without referencing the
binary's primary library imports scores 0.0 on `correctness`, triggering mandatory FAIL.
