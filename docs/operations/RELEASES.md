# DayFrame releases

Ship releases in deliberate waves. Everyday work updates source, tests and documentation; it does not rebuild or replace the packaged application. This keeps a stable daily-use version while focused commits record development between releases.

## When to suggest a release

At a natural task completion point, first summarize completed changes and validation. Ask whether to prepare a release when:

- Significant unreleased work is ready: a useful feature group, substantial UI improvements or important fixes.
- Schema, sync, account, startup, dependency or packaging changes need a coordinated rollout.
- The last package is at least 14 calendar days old and unreleased source changes are waiting.

The 14-day threshold is the initial default. Documentation, comments and internal housekeeping alone do not need a release suggestion. Check the packaged baseline below and compare its source commit with the current revision; do not infer release age from a copied file's timestamp.

Ask once per task and respect a deferral. A suggestion, elapsed time, passing CI or a significant change never authorizes a build. Continue source work and wait for an explicit answer. This check happens during active work; no background reminder is configured.

## Source work and CI

- Keep useful changes under Unreleased in [CHANGELOG.md](../../CHANGELOG.md). Leave application and installer versions unchanged until a release is requested.
- Preview development through app.py. Start DayFrame.cmd prefers the existing packaged version when present.
- Pushes, PRs and default manual workflow runs perform Windows/Ubuntu source tests only.
- The Native desktop checks workflow has a boolean Build and verify portable packages input, off by default. Enable it only after the owner requests a release or validation build. It builds portable bundles and runs packaged smoke checks; it does not build an NSIS installer or publish a GitHub Release.
- Packaging/resource changes need packaged verification before shipping. If no build has been authorized, run available source checks and record packaged verification as pending. Do not create a bundle automatically to satisfy this check.

An explicitly requested validation build stays in dist/build output and does not replace release/, change the version, create a tag or publish assets. Preserve the current daily-use package.

## Requested release checklist

1. Confirm the requested version, target platforms and whether the request covers local packaging, tagging or GitHub publication. Complete all preparation and checks within the existing authorization before asking for any remaining publication approval.
2. Review the diff since the last packaged source commit. Select a coherent wave and summarize user-visible changes, compatibility concerns and known limitations.
3. Align pyproject.toml, dayframe/__init__.py, scripts/installer.nsi and Start DayFrame.cmd. Move the included Unreleased notes into a dated version entry. Commit the release preparation separately from feature work.
4. Run the functional suite. Build on each requested target OS and run packaged smoke checks with a fresh isolated profile. Check affected themes/window sizes and account/data continuity. Ubuntu CI does not verify the owner's specific Mint installation.
5. Follow [the packaging commands](../../CONTRIBUTING.md#version-and-release). Verify the complete portable folder and any requested installer before replacing the local stable package. Preserve user profiles and runtime data.
6. Record the version, build date, exact source commit, artifacts and validation below only after the requested package exists and checks pass. Keep binaries, runtime data and credentials out of Git.
7. Tag or publish only if the owner requested it. A request for a local package alone does not authorize GitHub publication. When requested, upload binaries as GitHub Release assets and keep release notes concrete.

## Last packaged baseline

| Item | Value |
|---|---|
| Version | 0.12.0 |
| Packaged date | 2026-12-14 |
| Source commit | e8d08321b17da4c47dafcd1e9743f1ac5e7de975 (the smoke check's Translate leg; the version commit is 17fe8fc and the last feature commit 7457f37) |
| Windows artifacts | release/native-0.12.0/DayFrame/ (portable, 1333 files) with SHA256SUMS.txt and verification.json, on the development machine |
| Verification | Full source suite on 7457f37: 645 tests passed; ruff is clean. 163-screen packaged smoke check with a fresh isolated profile, now including Translate: a workbench with made-up lines, Sudachi cutting Japanese, the starter library, CSV, PowerPoint, Word and Excel files read and written, the Chips, Align and Box modes, the Scene view, a slide preview and the Proposals, Termbase and Learn tabs. The move from LocForge has not been run on the owner's real profile, the local AI's drafts have not been tried with the real model in the package, and next-ocr is not in E:\LLM\ocr yet |
| Build tools | Python 3.14.10, PyInstaller 6.22.3 |
| DayFrame.exe SHA-256 | cf64341c3d71e208f7841450b8823f9ab47743fb2a275d29c3b3fd99aca4272c |
| Windows installer | Not built for 0.12.0: NSIS is not installed on this machine. The 0.5.2 installer remains the last one built |
| Source review and CI | Kept local on branch foundations: nothing was pushed and no CI ran |
| Hub | No change from 0.10.0 (schema 19); the translation database is device-only and never reaches the hub |
| Linux Mint | Not built or verified for 0.12.0; Translate shows a Windows-only notice there |
| GitHub publication | None: no GitHub Release or release tag |

The build commit identifies the packaged source. Binaries and test profiles are excluded from Git. verification.json and SHA256SUMS.txt (one hash per bundle file) accompany the local release. Current packaged UI references are in [docs/screenshots/current/](../screenshots/current/).

This package was built with Python 3.14, which the project supports (3.12–3.14). The 0.11.2, 0.11.1, 0.11.0 and 0.10.0 packages stay in release/ until the owner has used 0.12.0; all use schema 19, so going back needs no backup. 0.12.0 keeps translation work in its own database beside timemanager.db; an older package ignores it and its Translate page calls LocForge, which the move leaves unchanged. Packages before 0.10.0 cannot open a profile 0.10.0 or later has opened. The desktop shortcut on the development machine and Start DayFrame.cmd open release/native-0.12.0/DayFrame/DayFrame.exe; Start DayFrame.cmd falls back to dist/ and then to the source checkout when the package is missing.
