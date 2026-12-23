#!/usr/bin/env python3
"""Generate and verify the install manifests that this repository ships.

Agents install skills straight from this repository over HTTP, each through its
own manifest:

* ``skills/index.json`` — OpenCode's ``skills`` setting (remote skill sources).
  It must sit next to the skill folders because OpenCode derives every download
  URL from the directory that holds the manifest.
* ``variants/<harness>/index.json`` — the same format, one file per harness that
  has variants: skills replacing the one of the same name in ``skills/`` there.
* ``.claude-plugin/marketplace.json`` — Claude Code's plugin marketplace.

All of them are *generated* from the skills themselves plus the project version in
``VERSION``; they are never hand-edited.  Because the agents fetch the files as
they are committed, generation happens locally and the result is committed.  CI
does not write: it regenerates and fails when the committed bytes differ, which
turns "someone edited a manifest by hand" and "someone added a file and forgot to
regenerate" into build failures.

Run from the repository root::

    python tools/manifests.py --check    # default; verify the committed files
    python tools/manifests.py --write    # regenerate them

The exit code is 0 when the committed manifests match the generated ones and 1
otherwise.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import validate

# --------------------------------------------------------------------------- #
# Conventions
# --------------------------------------------------------------------------- #

#: File (relative to the repository root) holding the project version, which is
#: the single machine-readable declaration of it.  Skill versions live in each
#: ``SKILL.md`` and are a separate axis.
VERSION_FILENAME = "VERSION"

#: Name of a generated skill index.  It always sits next to the skill folders it
#: lists, because every download URL is derived from its own location.
INDEX_FILENAME = "index.json"

#: Generated manifest consumed by OpenCode's ``skills`` setting (remote skill
#: sources).
INDEX_RELPATH = Path(validate.SKILLS_DIRNAME) / INDEX_FILENAME

#: Generated manifest consumed by Claude Code's plugin marketplace.
MARKETPLACE_RELPATH = Path(".claude-plugin") / "marketplace.json"

#: Optional Claude Code plugin manifest.  This repository deliberately does not
#: ship one: its ``version`` would silently win over the marketplace entry's,
#: letting a stale value mask the real project version.
PLUGIN_JSON_RELPATH = Path(".claude-plugin") / "plugin.json"

#: Marketplace identifier, which users see in ``/plugin marketplace update``.
#:
#: It is deliberately prefixed with the owner rather than being the bare
#: repository name: Claude Code reserves ``agent-skills`` for official Anthropic
#: marketplaces and refuses to add a third-party marketplace that claims it.  The
#: reservation is on the exact name only, and it does not apply to the plugin
#: name below.
MARKETPLACE_NAME = "xhighhongo41-agent-skills"

#: Owner of the public repository.  The schema requires ``owner`` to be a
#: mapping whose ``name`` is mandatory, so this value is nested rather than used
#: as the field itself.
MARKETPLACE_OWNER = "xhighhongo41"

#: Single plugin entry.  Every skill ships in one plugin, so the invocation name
#: becomes ``/agent-skills:<skill-name>``.
PLUGIN_NAME = "agent-skills"

#: Plugin source, relative to the marketplace root.  With this value and no
#: ``skills`` key, Claude Code scans the default ``skills/`` directory, so adding
#: or removing a skill never requires touching the manifest.
PLUGIN_SOURCE = "./"

#: One-line summary shown in the plugin browser.
PLUGIN_DESCRIPTION = "Agent Skills for coding agents, kept in one place."

#: Harness served by ``skills/index.json``, as a key of
#: :data:`validate.KNOWN_HARNESSES`.  A skill that restricts itself to other
#: harnesses is not offered here; the vocabulary itself (which keys exist, how
#: the value is spelled) lives in :mod:`validate` and is not repeated below.
INDEX_HARNESS = "opencode"

#: Directory names never listed in a skill's ``files``.
EXCLUDED_DIR_NAMES = frozenset({"__pycache__"})

#: Indentation of the generated JSON.  Fixed so the output is byte-stable.
JSON_INDENT = 2


# --------------------------------------------------------------------------- #
# Data structures
# --------------------------------------------------------------------------- #


class ManifestError(RuntimeError):
    """Raised when the manifests cannot be generated from the repository.

    Generation needs facts that the convention checks in :mod:`validate` already
    guarantee (a parseable ``SKILL.md``, a ``metadata.version``, a well-formed
    ``VERSION``).  When one is missing the generator refuses rather than emitting
    a manifest with a hole in it.
    """


@dataclasses.dataclass(frozen=True)
class ManifestMismatch:
    """A difference between a generated manifest and the file on disk.

    Attributes:
        rel_path: Repository-relative path of the manifest that differs.
        message: Human-readable description of the difference.
    """

    rel_path: str
    message: str


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


def read_project_version(repo_root: Path) -> str:
    """Return the project version declared in ``VERSION``.

    Args:
        repo_root: Repository root (the directory containing ``VERSION``).

    Returns:
        The version string with surrounding whitespace removed.

    Raises:
        ManifestError: When the file is missing, empty, holds more than one
            non-empty line, or does not look like ``x.y.z``.
    """
    version_path = repo_root / VERSION_FILENAME
    if not version_path.is_file():
        raise ManifestError(f"{VERSION_FILENAME} is missing under {repo_root}.")

    # A stray blank line (trailing or otherwise) is common and harmless; only
    # non-empty lines count towards "exactly one version declared".
    non_blank_lines = [
        line.strip()
        for line in version_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if len(non_blank_lines) != 1:
        raise ManifestError(
            f"{VERSION_FILENAME} must hold exactly one non-empty line, "
            f"found {len(non_blank_lines)}."
        )

    version = non_blank_lines[0]
    if not validate.VERSION_PATTERN.match(version):
        raise ManifestError(f"{VERSION_FILENAME} content {version!r} does not match x.y.z.")
    return version


def collect_skill_files(skill_dir: Path) -> list[str]:
    """Return every distributable file in one skill folder.

    OpenCode downloads files one by one, so directories cannot be named; the
    manifest has to enumerate each path.  Hidden files and ``__pycache__`` are
    excluded because they are local artefacts rather than part of the skill.

    Args:
        skill_dir: The skill folder.

    Returns:
        Slash-separated paths relative to ``skill_dir``, sorted so that the
        generated manifest is byte-stable across platforms.

    Raises:
        ManifestError: When the folder holds no distributable file.
    """
    files: list[str] = []
    for path in skill_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(skill_dir).parts
        # A hidden component or a ``__pycache__`` component anywhere in the
        # relative path excludes the whole file, not just a bare top-level match.
        if any(part.startswith(".") for part in rel_parts):
            continue
        if any(part in EXCLUDED_DIR_NAMES for part in rel_parts):
            continue
        files.append("/".join(rel_parts))

    files.sort()
    if not files:
        raise ManifestError(f"{skill_dir} holds no distributable file.")
    return files


def collect_skill_digests(skill_dir: Path, files: Sequence[str]) -> dict[str, str]:
    """Return the SHA-256 of every listed file in one skill folder.

    Each file is read as raw bytes and no line-ending or encoding conversion is
    applied, so the digest is that of the bytes an installer would download.

    Args:
        skill_dir: The skill folder.
        files: Slash-separated paths relative to ``skill_dir``, as returned by
            :func:`collect_skill_files`.

    Returns:
        A mapping from each path in ``files`` to the lowercase hexadecimal
        SHA-256 (64 characters) of that file's content, in the order of
        ``files``.
    """
    return {
        rel_path: hashlib.sha256((skill_dir / rel_path).read_bytes()).hexdigest()
        for rel_path in files
    }


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #


def _targets_index_harness(doc: validate.SkillDoc) -> bool:
    """Return whether a skill belongs in the OpenCode manifest.

    A skill that declares no ``compatibility`` works everywhere, so it ships.
    One that declares a list ships only when the list names
    :data:`INDEX_HARNESS`.  A declaration that is present but unusable (a
    non-string value) names nothing, so it does not qualify either; ``V15``
    reports that value as the defect it is.

    Args:
        doc: The parsed ``SKILL.md``.

    Returns:
        ``True`` when the skill may be listed in ``skills/index.json``.
    """
    if "compatibility" not in doc.frontmatter:
        return True
    value = doc.declared_compatibility
    if value is None:
        return False
    return INDEX_HARNESS in validate.parse_compatibility(value)


def _build_skill_index(
    repo_root: Path,
    skill_dirs: Sequence[Path],
    is_listed: Callable[[validate.SkillDoc], bool] = lambda doc: True,
) -> dict[str, Any]:
    """Build an index of ``skill_dirs``, the format every ``index.json`` shares.

    The requirements every skill must meet are checked before ``is_listed`` is
    asked, so an omitted skill is still refused when it cannot be parsed or
    declares no version — being unlisted is not a way to escape them.

    Each entry repeats the skill's own ``compatibility`` when it declares one,
    because an installer reading the manifest never sees the frontmatter and
    would otherwise have no way to tell a restricted skill from one common to
    every harness.  The key is left out when nothing is declared: an absent key
    already reads as "every harness", and a stand-in such as ``""`` or
    ``"all"`` would be a second spelling of that same fact.

    Each entry also carries ``sha256``, a mapping from every path in ``files``
    to the SHA-256 of that file's content.  It is there so that an installer
    (this repository's ``skill-sync``) can tell whether its local copy differs
    from the published one without fetching every file of the source.  OpenCode
    itself does not read this key.

    Args:
        repo_root: Repository root.
        skill_dirs: The skill folders to consider.
        is_listed: Tells whether a parsed skill goes into the index. Lists every
            skill by default.

    Returns:
        The manifest as
        ``{"skills": [{"name", "version", "files", "sha256"}, ...]}``, with
        skills in name order and ``compatibility`` inserted before ``files`` in
        the entries that declare it.  ``sha256`` comes last and has the same
        keys, in the same order, as ``files``.  ``{"skills": []}`` when no
        skill qualifies.

    Raises:
        ManifestError: When a skill cannot be parsed or declares no version.
    """
    entries: list[dict[str, Any]] = []
    for skill_dir in skill_dirs:
        doc, violations = validate.load_skill(skill_dir, repo_root)
        if doc is None:
            reasons = "; ".join(violation.message for violation in violations)
            raise ManifestError(f"Cannot parse {skill_dir}: {reasons}")

        version = doc.declared_version
        if version is None:
            raise ManifestError(f"{doc.rel_path} has no 'metadata.version'.")

        if not is_listed(doc):
            continue

        name = doc.declared_name if doc.declared_name is not None else skill_dir.name
        entry: dict[str, Any] = {"name": name, "version": version}
        # The value is copied exactly as written, spacing and order included:
        # ``V15`` has already fixed the vocabulary, so re-spelling it here would
        # only make the manifest disagree with the ``SKILL.md`` it came from.
        # ``None`` means "not declared": ``skills/index.json`` filters out a
        # declaration that is present but unusable, and in a variant ``V15``
        # fails the build over it.
        declared_compatibility = doc.declared_compatibility
        if declared_compatibility is not None:
            entry["compatibility"] = declared_compatibility
        # ``files`` and then ``sha256`` are added last on purpose: the committed
        # manifest is compared byte for byte, so the field order is part of what
        # the file promises.
        files = collect_skill_files(skill_dir)
        entry["files"] = files
        entry["sha256"] = collect_skill_digests(skill_dir, files)
        entries.append(entry)

    # ``discover_skill_dirs`` already sorts by folder name, but the manifest
    # order must follow the declared ``name``, so it is sorted again explicitly.
    entries.sort(key=lambda entry: entry["name"])
    return {"skills": entries}


def build_index(repo_root: Path) -> dict[str, Any]:
    """Build the OpenCode manifest.

    Only the skills this manifest may serve are listed: one that restricts
    itself with ``compatibility`` to harnesses other than :data:`INDEX_HARNESS`
    is left out.

    Args:
        repo_root: Repository root (the directory containing ``skills/``).

    Returns:
        The manifest in the format of :func:`_build_skill_index`.

    Raises:
        ManifestError: When a skill cannot be parsed or declares no version.
    """
    skill_dirs = validate.discover_skill_dirs(repo_root / validate.SKILLS_DIRNAME)
    return _build_skill_index(repo_root, skill_dirs, _targets_index_harness)


def variant_index_relpath(harness: str) -> Path:
    """Return the repository-relative path of the index of one harness's variants.

    Args:
        harness: A key of :data:`validate.KNOWN_HARNESSES`.

    Returns:
        ``variants/<harness>/index.json``.
    """
    return Path(validate.VARIANTS_DIRNAME) / harness / INDEX_FILENAME


def variant_index_harnesses(repo_root: Path) -> list[str]:
    """Return the harnesses that have at least one variant and so get an index.

    A folder that is not a key of :data:`validate.KNOWN_HARNESSES` is left out:
    ``V21`` reports the folder itself, and no agent would look for its index.

    Args:
        repo_root: Repository root (the directory containing ``variants/``).

    Returns:
        The harness keys, sorted. Empty when there is no variant.
    """
    found = {variant_dir.parent.name for variant_dir in validate.discover_variant_dirs(repo_root)}
    return sorted(found & set(validate.KNOWN_HARNESSES))


def build_variant_index(repo_root: Path, harness: str) -> dict[str, Any]:
    """Build the index of the variants written for one harness.

    Every variant in the harness folder is listed. ``V21`` guarantees that each
    declares exactly that harness, so there is nothing to filter.

    Args:
        repo_root: Repository root (the directory containing ``variants/``).
        harness: Name of the harness folder.

    Returns:
        The manifest in the format of :func:`_build_skill_index`.

    Raises:
        ManifestError: When a variant cannot be parsed or declares no version.
    """
    harness_root = repo_root / validate.VARIANTS_DIRNAME / harness
    return _build_skill_index(repo_root, validate.discover_skill_dirs(harness_root))


def build_marketplace(repo_root: Path) -> dict[str, Any]:
    """Build the Claude Code marketplace manifest.

    The entry deliberately carries no ``skills`` key: listing paths under a
    marketplace-root ``source`` replaces the default scan instead of adding to
    it, which would mean editing this manifest every time a skill is added.

    Args:
        repo_root: Repository root (the directory containing ``VERSION``).

    Returns:
        The manifest as a mapping ready to be rendered.

    Raises:
        ManifestError: When the project version cannot be read.
    """
    version = read_project_version(repo_root)
    plugin = {
        "name": PLUGIN_NAME,
        "source": PLUGIN_SOURCE,
        "description": PLUGIN_DESCRIPTION,
        "version": version,
    }
    return {
        "name": MARKETPLACE_NAME,
        "owner": {"name": MARKETPLACE_OWNER},
        "plugins": [plugin],
    }


def render(document: Mapping[str, Any]) -> str:
    """Render a manifest as the exact text that belongs on disk.

    Args:
        document: The manifest mapping.

    Returns:
        Pretty-printed JSON with a trailing newline, non-ASCII characters kept
        verbatim and key order preserved.
    """
    return json.dumps(document, indent=JSON_INDENT, ensure_ascii=False) + "\n"


def manifest_targets(repo_root: Path) -> list[tuple[Path, str]]:
    """Return every manifest together with the text it should contain.

    Args:
        repo_root: Repository root.

    Returns:
        Pairs of (absolute path, expected file content): the skill index, one
        index per harness that has variants, then the marketplace manifest.

    Raises:
        ManifestError: When a manifest cannot be generated.
    """
    return [
        (repo_root / INDEX_RELPATH, render(build_index(repo_root))),
        *(
            (
                repo_root / variant_index_relpath(harness),
                render(build_variant_index(repo_root, harness)),
            )
            for harness in variant_index_harnesses(repo_root)
        ),
        (repo_root / MARKETPLACE_RELPATH, render(build_marketplace(repo_root))),
    ]


# --------------------------------------------------------------------------- #
# Writing and checking
# --------------------------------------------------------------------------- #


def write_manifests(repo_root: Path) -> list[Path]:
    """Regenerate every manifest on disk, creating parent directories as needed.

    Args:
        repo_root: Repository root.

    Returns:
        The paths that were written, in a stable order.

    Raises:
        ManifestError: When a manifest cannot be generated.
    """
    written: list[Path] = []
    for path, text in manifest_targets(repo_root):
        path.parent.mkdir(parents=True, exist_ok=True)
        # ``newline="\n"`` pins the line ending regardless of platform default,
        # which is required for the generated bytes to be reproducible.
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written


def check_manifests(repo_root: Path) -> list[ManifestMismatch]:
    """Compare the committed manifests against freshly generated ones.

    Also reports two kinds of file that must not exist: an index left in a
    harness folder that has no variant any more, and a committed
    ``.claude-plugin/plugin.json``, whose ``version`` would take precedence over
    the marketplace entry's without any warning.

    Args:
        repo_root: Repository root.

    Returns:
        One mismatch per problem found, in the order of :func:`manifest_targets`
        and then the files that must not exist. Empty when the committed files
        are exactly what the generator produces.

    Raises:
        ManifestError: When a manifest cannot be generated at all, which is a
            different failure from the committed copy being out of date.
    """
    mismatches: list[ManifestMismatch] = []
    for path, expected_text in manifest_targets(repo_root):
        rel_path = str(path.relative_to(repo_root))
        if not path.is_file():
            mismatches.append(ManifestMismatch(rel_path, "File is missing."))
            continue
        # Compared as bytes rather than text: reading in text mode would
        # translate CRLF to LF and silently accept a file whose line endings
        # differ from what the generator writes.
        if path.read_bytes() != expected_text.encode("utf-8"):
            mismatches.append(
                ManifestMismatch(rel_path, "Committed file does not match the generated manifest.")
            )

    for harness in sorted(set(validate.KNOWN_HARNESSES) - set(variant_index_harnesses(repo_root))):
        rel_path = variant_index_relpath(harness)
        if (repo_root / rel_path).is_file():
            mismatches.append(
                ManifestMismatch(
                    str(rel_path),
                    f"Must not exist: '{rel_path.parent}' holds no variant, so nothing "
                    "generates this file. Delete it.",
                )
            )

    plugin_json_path = repo_root / PLUGIN_JSON_RELPATH
    if plugin_json_path.is_file():
        mismatches.append(
            ManifestMismatch(
                str(PLUGIN_JSON_RELPATH),
                "Must not exist: its 'version' would silently take precedence over "
                "the marketplace entry's.",
            )
        )
    return mismatches


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        0 when the manifests were written, or when every committed manifest
        matches the generated one; 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Regenerate the manifests.")
    mode.add_argument(
        "--check",
        action="store_true",
        help="Verify the committed manifests against freshly generated ones (default).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent

    if args.write:
        try:
            write_manifests(repo_root)
        except ManifestError as exc:
            print(f"Cannot write manifests: {exc}")
            return 1
        return 0

    # ``--check`` is the default, so this branch also runs when neither flag
    # is given.
    try:
        mismatches = check_manifests(repo_root)
    except ManifestError as exc:
        print(f"Cannot check manifests: {exc}")
        return 1

    if mismatches:
        for mismatch in mismatches:
            print(f"{mismatch.rel_path}: {mismatch.message}")
        return 1

    print("All manifests are up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
