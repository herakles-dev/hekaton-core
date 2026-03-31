---
name: Bug report
about: Something is broken or behaving incorrectly
title: "[bug] "
labels: bug
assignees: ''
---

## Describe the bug

A clear, concise description of what is broken.

## Steps to reproduce

```bash
# Exact commands you ran
```

1. Step one
2. Step two
3. ...

## Expected behavior

What should have happened.

## Actual behavior

What happened instead. Include the full error message and traceback if applicable.

```
# Paste error output here
```

## Environment

| Field | Value |
|-------|-------|
| OS | (e.g. Ubuntu 22.04, macOS 14) |
| Python version | (e.g. 3.12.3) |
| Formation | (e.g. heavy-hitter-tq) |
| GPU | (e.g. NVIDIA GH200 96GB, or CPU-only) |
| vLLM version | (if running local models) |
| Docker version | |

## Logs

<details>
<summary>Relevant log output</summary>

```
# docker compose logs, pytest output, or dashboard stderr
```

</details>

## Additional context

Any other information that might be relevant: formation YAML changes, custom prompt files, recent dependency updates.
