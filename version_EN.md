# Agent-Gateway Version Correspondence

This document records how each Agent-Gateway version maps to the kernel, protocol and runtime components it depends on, and to the WorkSwarm releases that ship it.

Data was collected on **2026-12-05** from the branches and tags of the related repositories, PyPI and GitCode Releases; all times are China Standard Time (UTC+8). Branch tips keep moving, so verify against commit ids and tags when rechecking.

## 1. Overview

| Agent-Gateway version | Status | Location | Commit | Kernel `openjiuwen` | Protocol `openjiuwen-e2a` | `openjiuwen-runtime-foundation` | WorkSwarm baseline |
|---|---|---|---|---|---|---|---|
| **0.1.0** | Released | `release/0.1.0`, tag `V0.1.0` | `9ba942ac2` | 0.1.21 | 0.3.0 | 0.1.2b1 | 0.2.9 |
| **0.1.1** | Released | `release/0.1.1` | `4a8ee6b9e` | 0.1.22 | 0.3.1 | 0.1.2b3 | 0.2.10 |
| Development line | Unreleased | `develop` | `26ccce6ed` | git `286f9a326` (package version 0.1.21) | git `151460040` (package version 0.3.0) | git `70548ece` (package version 0.1.0) | 0.2.8 |

Released versions pin their dependencies by PyPI version; the development line pins them by git commit. Tag `V0.1.1` points at the development line, not at `release/0.1.1`; see section 5.

## 2. Version details

### 0.1.0

| Item | Value |
|---|---|
| Branch and commit | `release/0.1.0`, `9ba942ac2` (2026-11-20); tag `V0.1.0` points at the same commit |
| Branch origin | Cut from develop at `ab7349af2` on 2026-11-05; the branch has since accumulated 35 commits that develop does not have |
| Package | [`openjiuwen-agent-gateway` 0.1.0](https://pypi.org/project/openjiuwen-agent-gateway/0.1.0/), uploaded to PyPI on 2026-11-20 21:33 (wheel only) |
| GitCode Release | `agent-gateway-V0.1.0`, 2026-11-20 22:22 |
| Dependencies | `openjiuwen==0.1.21`, `openjiuwen-e2a==0.3.0`, `openjiuwen-runtime-foundation==0.1.2b1` |
| WorkSwarm baseline | 0.2.9 |
| Matching WorkSwarm | WorkSwarm 0.2.9 depends on `openjiuwen-agent-gateway==0.1.0` |

### 0.1.1

| Item | Value |
|---|---|
| Branch and commit | `release/0.1.1`, `4a8ee6b9e` (2026-12-04); the package was built from `0b10839d5`, which has the same source tree |
| Branch origin | Cut from develop at `f7bd195d4` on 2026-11-24; the branch has since accumulated 27 commits that develop does not have |
| Package | [`openjiuwen-agent-gateway` 0.1.1](https://pypi.org/project/openjiuwen-agent-gateway/0.1.1/), uploaded to PyPI on 2026-12-04 22:09 (wheel only) |
| GitCode Release | `V0.1.1`, 2026-12-04 22:13; the tag of the same name points at develop `26ccce6ed`, see section 5 |
| Dependencies | `openjiuwen==0.1.22`, `openjiuwen-e2a==0.3.1`, `openjiuwen-runtime-foundation==0.1.2b3` (`enterprise` extra) |
| WorkSwarm baseline | 0.2.10 |
| Matching WorkSwarm | jiuwenswarm `releases/0.2.10` currently depends on gateway commit `f6db314722`, the last commit on this branch before it switched to PyPI version pins |

### Development line

| Item | Value |
|---|---|
| Branch and commit | `develop`, `26ccce6ed` (2026-12-04) |
| Package name and version | `agent-gateway` / `0.0.1` |
| Dependencies | agent-core `286f9a326`, agent-protocol `151460040` and agent-runtime `70548ece`, all pinned by git commit; plus `ag-ui-protocol==1.0.0` |
| WorkSwarm baseline | 0.2.8 |
| Matching WorkSwarm | jiuwenswarm `develop` currently depends on gateway commit `33f27d7238` (2026-12-02) |
| Next version | Platform milestone `agent-gateway 0.1.2` exists; there is no `release/0.1.2` branch yet |

The version number is written only on the release branch. Since 2026-10-29 the `pyproject.toml` on develop has carried the package name `agent-gateway` and version `0.0.1`. Both releases renamed the package to `openjiuwen-agent-gateway`, wrote in the version number and replaced the git commit pins with PyPI version pins on the release branch (0.1.0 in !279, 0.1.1 in !574).

## 3. Upstream component versions

### Released versions

| Component | Repository | Version | Repository tag | PyPI upload time | Used by |
|---|---|---|---|---|---|
| `openjiuwen` | agent-core | 0.1.21 | `v0.1.21` | 2026-11-20 19:41 | Agent-Gateway 0.1.0, WorkSwarm 0.2.9 |
| `openjiuwen` | agent-core | 0.1.22 | `v0.1.22` | 2026-12-04 18:58 | Agent-Gateway 0.1.1 |
| `openjiuwen-e2a` | agent-protocol (`openjiuwen-e2a/`) | 0.3.0 | `agent-protocol-V0.3.0` | 2026-11-20 17:58 | Agent-Gateway 0.1.0, WorkSwarm 0.2.9 |
| `openjiuwen-e2a` | agent-protocol (`openjiuwen-e2a/`) | 0.3.1 | `agent-protocol-V0.3.1` | 2026-12-04 20:53 | Agent-Gateway 0.1.1 |
| `openjiuwen-runtime-foundation` | agent-runtime (`foundation/`) | 0.1.2b1 | none (latest tag in the repository is `v0.1.1`) | 2026-11-19 20:11 | Agent-Gateway 0.1.0, WorkSwarm 0.2.9 |
| `openjiuwen-runtime-foundation` | agent-runtime (`foundation/`) | 0.1.2b2 | none | 2026-12-01 17:38 | none |
| `openjiuwen-runtime-foundation` | agent-runtime (`foundation/`) | 0.1.2b3 | none | 2026-12-04 14:29 | Agent-Gateway 0.1.1 |

### Git commits used by development lines

| Repository | Commit | Commit date | Package version | Relation to released versions | Used by |
|---|---|---|---|---|---|
| agent-core | `286f9a326` | 2026-12-02 | 0.1.21 | — | Agent-Gateway develop |
| agent-core | `15aacd524a` | 2026-12-04 | 0.1.21 | — | jiuwenswarm develop |
| agent-core | `96e1f28234` | 2026-12-03 | 0.1.21 | — | jiuwenswarm `releases/0.2.10` |
| agent-protocol | `151460040` | 2026-11-27 | 0.3.0 | After `agent-protocol-V0.3.0`, before `agent-protocol-V0.3.1` | Agent-Gateway develop, jiuwenswarm develop |
| agent-protocol | `10ad4a2ee` | 2026-11-18 | 0.3.0 | Part of `agent-protocol-V0.3.0` | jiuwenswarm `releases/0.2.10` |
| agent-runtime | `70548ece` | 2026-12-03 | 0.1.0 | No matching tag in the repository | Agent-Gateway develop |

## 4. WorkSwarm correspondence

WorkSwarm lives in the jiuwenswarm repository, which pulls in Agent-Gateway by depending on `openjiuwen-agent-gateway` (released versions) or on a git commit of `agent-gateway` (versions still in development).

| WorkSwarm version | Branch and commit | How gateway is referenced | `openjiuwen` | `openjiuwen-e2a` | `openjiuwen-runtime-foundation` |
|---|---|---|---|---|---|
| 0.2.9 | `releases/0.2.9`, branch tip `3df89588f3` (2026-12-03); tag `v0.2.9` is `453dce3054` (2026-11-21) | PyPI `openjiuwen-agent-gateway==0.1.0` | 0.1.21 | 0.3.0 | 0.1.2b1 |
| 0.2.10 (unreleased; version inside the branch is 0.2.9.beta5) | `releases/0.2.10`, `29f8aa949d` (2026-12-05) | git `f6db314722` | git `96e1f28234` | git `10ad4a2ee` | 0.1.2b3 |
| Development line (version 0.2.9.beta5) | `develop`, `719cbcd666` (2026-12-05) | git `33f27d7238` | git `15aacd524a` | git `151460040` | 0.1.2b1 |

The `releases/0.2.8` line of jiuwenswarm (tag `v0.2.8`) does not depend on agent-gateway and has no matching Agent-Gateway version.

## 5. Points to note

- **Tag `V0.1.1` is not on the release branch.** It points at the develop tip `26ccce6ed`, while the 0.1.1 package on PyPI was built from `release/0.1.1`. Checking out this tag yields development-line code: package name `agent-gateway`, version `0.0.1`, dependencies pinned by git commit, WorkSwarm baseline 0.2.8. Use the `release/0.1.1` branch when you need the released 0.1.1 source. Tag `V0.1.0`, by contrast, matches the tip of `release/0.1.0`.
- **The way `openjiuwen-runtime-foundation` is installed has changed.** 0.1.0 lists it as a mandatory dependency. From 0.1.1 on it belongs to the `enterprise` extra and is installed only with `pip install openjiuwen-agent-gateway[enterprise]`. When 0.1.1 is installed without the extra, startup prints an `openjiuwen runtime logging bootstrap failed` warning.
- **Git commit pins on the development line cannot be compared with released versions by package version.** For example, agent-runtime `70548ece`, which develop depends on, carries package version 0.1.0, while the package of the same name on PyPI has reached 0.1.2b3. Compare commits to tell which content is newer.
- **Python upper bounds differ.** Agent-Gateway declares `>=3.11,<3.15`, whereas `openjiuwen` 0.1.21 and 0.1.22 declare `>=3.11,<3.14`, so these kernel versions cannot be installed on Python 3.14.
- **Agent-Gateway has no runtime version number of its own.** `__version__` in `agent_gateway/common/version.py` comes from the WorkSwarm baseline in `_build_config.py`, the "WorkSwarm baseline" column in the section 1 table. That file is generated by `scripts/build_config.py --sync` in jiuwenswarm, and both the version label and the update check take their names from it. For the installed Agent-Gateway version, read the package metadata: `python -c "from importlib.metadata import version; print(version('openjiuwen-agent-gateway'))"`.

## 6. Timeline

| Time | Event |
|---|---|
| 2026-11-05 | `release/0.1.0` cut from develop at `ab7349af2` |
| 2026-11-20 | !279 writes version 0.1.0 on `release/0.1.0` and switches to PyPI version pins |
| 2026-11-20 21:33 | 0.1.0 uploaded to PyPI |
| 2026-11-20 22:22 | GitCode Release `agent-gateway-V0.1.0`, tag `V0.1.0` |
| 2026-11-24 | `release/0.1.1` cut from develop at `f7bd195d4` |
| 2026-12-04 | !574 writes version 0.1.1 on `release/0.1.1` and switches to PyPI version pins |
| 2026-12-04 22:09 | 0.1.1 uploaded to PyPI |
| 2026-12-04 22:13 | GitCode Release `V0.1.1`, tag `V0.1.1` (points at develop `26ccce6ed`) |
