"""Tests for ``tools/validate.py``.

The tests pin the behaviour of every check in ``validate.py``. Each one
builds a synthetic repository under ``tmp_path`` (skill folders, and for the
repository-level checks the shared files or the manifests) and drives it
through :func:`validate.validate_skill`, :func:`validate.validate_repository`
or a single check function, so no test touches the network, the user's home
directory or this repository's real ``skills/`` folder. The V18 tests pass
their own table of groups instead of :data:`validate.SHARED_TEXT_GROUPS`.

Each test name embeds the check identifier (``V00``..``V21``) it protects,
per the convention documented in ``validate.py``. For every check there is
at least one "valid" test (a fully compliant skill does not trigger the
check) and at least one "violation" test (breaking exactly one aspect of an
otherwise compliant skill triggers the check).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import manifests
import pytest
import validate
from validate import (
    MAX_BODY_LINES,
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    MAX_SHORT_DESCRIPTION_CHARS,
    Violation,
    check_external_declaration,
    check_manifest_drift,
    check_marketplace_shape,
    validate_repository,
    validate_skill,
)

DEFAULT_NAME = "sample-skill"
DEFAULT_VERSION = "1.0.0"
DEFAULT_DESCRIPTION = "サンプルスキルの検証用説明。"

#: Project version written to ``VERSION`` by the manifest fixtures. Kept
#: different from :data:`DEFAULT_VERSION` so that a test comparing the plugin
#: entry against ``VERSION`` cannot pass by accidentally matching a skill version.
DEFAULT_PROJECT_VERSION = "0.1.0"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _check_ids(violations: list[Violation]) -> set[str]:
    """Return the set of check identifiers present in ``violations``."""
    return {violation.check for violation in violations}


def _harness_description(*display_names: str) -> str:
    """Return a description opening with the preamble that V16 requires.

    Args:
        *display_names: Harness display names, in the order the skill's
            ``compatibility`` value lists the matching keys.

    Returns:
        ``"<A / B> 専用。"`` followed by the default description text.
    """
    return f"{' / '.join(display_names)} 専用。{DEFAULT_DESCRIPTION}"


def _build_frontmatter(
    *,
    name: str | None,
    description: str | None,
    quote_description: bool,
    license_value: str | None,
    compatibility: str | None,
    compatibility_raw: str | None,
    version: str | None,
    quote_version: bool,
    metadata_raw: str | None,
    extra_lines: Sequence[str],
) -> str:
    """Assemble a ``SKILL.md`` frontmatter block, including the ``---`` markers."""
    lines = ["---"]
    if name is not None:
        lines.append(f"name: {name}")
    if description is not None:
        if quote_description:
            lines.append(f'description: "{description}"')
        else:
            lines.append(f"description: {description}")
    if license_value is not None:
        lines.append(f"license: {license_value}")
    if compatibility_raw is not None:
        lines.append(compatibility_raw)
    elif compatibility is not None:
        lines.append(f'compatibility: "{compatibility}"')
    if metadata_raw is not None:
        lines.append(metadata_raw)
    elif version is not None:
        lines.append("metadata:")
        if quote_version:
            lines.append(f'  version: "{version}"')
        else:
            lines.append(f"  version: {version}")
    lines.extend(extra_lines)
    lines.append("---")
    return "\n".join(lines) + "\n"


def _build_body(
    *,
    name: str,
    version: str | None,
    marker_version: str | None,
    marker_count: int,
    declare_usage: bool,
    declare_version: str | None,
    denylist_word: str | None,
    extra_lines: Sequence[str],
) -> str:
    """Assemble a skill body with a version marker and a usage declaration."""
    lines = [f"# {name}: サンプルスキル", ""]
    marker_value = marker_version if marker_version is not None else version
    for _ in range(marker_count):
        lines.append(f"> **skill version**: {marker_value}")
        lines.append("")
    if declare_usage:
        decl_value = declare_version if declare_version is not None else version
        lines.append("セッション内で初めて本スキルを使用するときは")
        lines.append(f"「{name} スキル v{decl_value} を使用します」と宣言する。")
        lines.append("")
    lines.append("## 手順")
    lines.append("")
    lines.append("本文がここに続く。")
    if denylist_word is not None:
        lines.append("")
        lines.append(denylist_word)
    lines.extend(extra_lines)
    return "\n".join(lines) + "\n"


def _default_openai_yaml(name: str) -> str:
    """Return a well-formed ``agents/openai.yaml`` body for ``name``."""
    return (
        "interface:\n"
        '  display_name: "サンプル"\n'
        '  short_description: "検証用の短い説明"\n'
        f'  default_prompt: "${name} を使ってください。"\n'
    )


def write_skill(
    tmp_path: Path,
    *,
    name: str | None = DEFAULT_NAME,
    dir_name: str | None = None,
    description: str | None = DEFAULT_DESCRIPTION,
    quote_description: bool = True,
    license_value: str | None = "MIT",
    compatibility: str | None = None,
    compatibility_raw: str | None = None,
    version: str | None = DEFAULT_VERSION,
    quote_version: bool = True,
    metadata_raw: str | None = None,
    extra_frontmatter_lines: Sequence[str] = (),
    body: str | None = None,
    marker_version: str | None = None,
    marker_count: int = 1,
    declare_usage: bool = True,
    declare_version: str | None = None,
    denylist_word: str | None = None,
    extra_body_lines: Sequence[str] = (),
    raw_content: str | None = None,
    write_openai_yaml: bool = True,
    openai_yaml_content: str | None = None,
    extra_files: Mapping[str, str] | None = None,
    parent: str = "skills",
) -> Path:
    """Materialise one skill folder under ``tmp_path/skills`` for a test.

    Every keyword argument defaults to a value that produces a fully
    compliant skill (see the module-level ``DEFAULT_*`` constants). Callers
    should override exactly the aspect under test, so that each test reads
    as "break one thing in an otherwise valid skill".

    Args:
        tmp_path: Pytest's per-test temporary directory.
        name: Frontmatter ``name`` value. ``None`` omits the key entirely.
        dir_name: Folder name to use, defaulting to ``name`` (or
            :data:`DEFAULT_NAME` when ``name`` is ``None``). Set this to a
            different value to simulate a name/folder mismatch.
        description: Frontmatter ``description`` value. ``None`` omits it.
        quote_description: Whether the raw source line double-quotes the
            description value.
        license_value: Frontmatter ``license`` value. ``None`` omits it.
        compatibility: Frontmatter ``compatibility`` value, written as a
            double-quoted string. ``None`` omits the key, which is what a
            skill common to every harness looks like; the defaults therefore
            keep producing exactly the frontmatter they produced before this
            argument existed.
        compatibility_raw: When given, used verbatim as the ``compatibility``
            line(s) instead of the quoted string (for example to make the
            value a YAML list rather than a string).
        version: ``metadata.version`` value, and the default source for the
            body's version marker and usage declaration. ``None`` omits the
            ``metadata`` key entirely.
        quote_version: Whether the raw source quotes the version value.
        metadata_raw: When given, used verbatim as the ``metadata`` line(s)
            instead of the usual nested mapping (for example to make
            ``metadata`` a plain string rather than a mapping).
        extra_frontmatter_lines: Additional raw lines appended to the
            frontmatter block, useful for injecting keys outside the
            standard set.
        body: Full body text override. When given, all other body-shaping
            arguments below are ignored.
        marker_version: Version embedded in the body's version marker line,
            defaulting to ``version``. Use this to simulate a mismatch.
        marker_count: Number of version marker lines to emit.
        declare_usage: Whether to emit the usage-declaration sentence.
        declare_version: Version embedded in the usage declaration,
            defaulting to ``version``. Use this to simulate a mismatch.
        denylist_word: Extra line appended to the body, typically a string
            drawn from (or excluded from) the denylist.
        extra_body_lines: Additional raw lines appended to the body.
        raw_content: When given, used verbatim as the whole ``SKILL.md``
            content, bypassing every other frontmatter/body argument. Used
            for malformed-frontmatter scenarios that the structured
            arguments cannot express.
        write_openai_yaml: Whether to write ``agents/openai.yaml`` at all.
        openai_yaml_content: Raw content for ``agents/openai.yaml``,
            defaulting to a well-formed stub referencing ``name``.
        extra_files: Additional files to write into the skill folder, mapping
            a path relative to the folder to its text content. Missing parent
            directories are created.
        parent: Folder to create the skill folder in, relative to
            ``tmp_path``. :func:`write_variant` points it at ``variants/``.

    Returns:
        The skill directory path, suitable for :func:`validate.validate_skill`.
    """
    effective_name = name if name is not None else DEFAULT_NAME
    skill_dir = tmp_path / parent / (dir_name if dir_name is not None else effective_name)
    skill_dir.mkdir(parents=True, exist_ok=True)

    if raw_content is not None:
        content = raw_content
    else:
        frontmatter = _build_frontmatter(
            name=name,
            description=description,
            quote_description=quote_description,
            license_value=license_value,
            compatibility=compatibility,
            compatibility_raw=compatibility_raw,
            version=version,
            quote_version=quote_version,
            metadata_raw=metadata_raw,
            extra_lines=extra_frontmatter_lines,
        )
        body_text = (
            body
            if body is not None
            else _build_body(
                name=effective_name,
                version=version,
                marker_version=marker_version,
                marker_count=marker_count,
                declare_usage=declare_usage,
                declare_version=declare_version,
                denylist_word=denylist_word,
                extra_lines=extra_body_lines,
            )
        )
        content = frontmatter + "\n" + body_text

    (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")

    if write_openai_yaml:
        agents_dir = skill_dir / "agents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        yaml_text = (
            openai_yaml_content
            if openai_yaml_content is not None
            else _default_openai_yaml(effective_name)
        )
        (agents_dir / "openai.yaml").write_text(yaml_text, encoding="utf-8")

    for relative_path, file_content in (extra_files or {}).items():
        extra_path = skill_dir / relative_path
        extra_path.parent.mkdir(parents=True, exist_ok=True)
        extra_path.write_text(file_content, encoding="utf-8")

    return skill_dir


#: Declaration of a common skill that leaves ``antigravity`` to a variant.
ALL_BUT_ANTIGRAVITY = "claude-code, codex, opencode"


def write_variant(tmp_path: Path, harness: str = "antigravity", **overrides: Any) -> Path:
    """Materialise one compliant variant under ``tmp_path/variants/<harness>``.

    Args:
        tmp_path: Pytest's per-test temporary directory.
        harness: Name of the harness folder. A name that is not a known key
            gets no ``compatibility``, because V15 would refuse it.
        **overrides: Passed on to :func:`write_skill`. By default the variant
            declares ``harness``, opens its description with the matching
            preamble and has no ``agents/openai.yaml``.

    Returns:
        The variant's folder.
    """
    arguments: dict[str, Any] = {"write_openai_yaml": False}
    if harness in validate.KNOWN_HARNESSES:
        arguments["compatibility"] = harness
        arguments["description"] = _harness_description(validate.KNOWN_HARNESSES[harness])
    arguments.update(overrides)
    return write_skill(tmp_path, parent=f"variants/{harness}", **arguments)


# --------------------------------------------------------------------------- #
# V01: SKILL.md exists
# --------------------------------------------------------------------------- #


def test_v01_skill_md_present_is_valid(tmp_path: Path) -> None:
    """A skill folder that has a ``SKILL.md`` does not trigger V01."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V01" not in _check_ids(violations)


def test_v01_skill_md_missing_is_violation(tmp_path: Path) -> None:
    """An empty skill folder (no ``SKILL.md``) is reported as V01."""
    skill_dir = tmp_path / "skills" / DEFAULT_NAME
    skill_dir.mkdir(parents=True)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V01" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V02: frontmatter starts with "---" and parses to a mapping
# --------------------------------------------------------------------------- #


def test_v02_frontmatter_parses_as_mapping_is_valid(tmp_path: Path) -> None:
    """A well-formed frontmatter block does not trigger V02."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V02" not in _check_ids(violations)


def test_v02_missing_leading_marker_is_violation(tmp_path: Path) -> None:
    """A file whose first line is not ``---`` has no recognised frontmatter."""
    skill_dir = write_skill(
        tmp_path,
        raw_content="# タイトル\n\n本文だけのファイルで、フロントマターがない。\n",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V02" in _check_ids(violations)


def test_v02_malformed_yaml_is_violation(tmp_path: Path) -> None:
    """A frontmatter block that is not valid YAML is reported as V02."""
    skill_dir = write_skill(
        tmp_path,
        raw_content="---\nname: [unclosed\n---\n\n# 本文\n",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V02" in _check_ids(violations)


def test_v02_frontmatter_not_a_mapping_is_violation(tmp_path: Path) -> None:
    """A frontmatter block that parses to a list rather than a mapping is V02."""
    skill_dir = write_skill(
        tmp_path,
        raw_content=("---\n- name: sample-skill\n- description: not-a-mapping\n---\n\n# 本文\n"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V02" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V03: frontmatter keys are a subset of ALLOWED_FRONTMATTER_KEYS
# --------------------------------------------------------------------------- #


def test_v03_frontmatter_keys_allowed_is_valid(tmp_path: Path) -> None:
    """A frontmatter using only the standard keys does not trigger V03."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V03" not in _check_ids(violations)


def test_v03_unknown_top_level_key_is_violation(tmp_path: Path) -> None:
    """A stray top-level key (e.g. ``version:``) outside the standard set is V03."""
    skill_dir = write_skill(tmp_path, extra_frontmatter_lines=['version: "1.0.0"'])
    violations = validate_skill(skill_dir, tmp_path)
    assert "V03" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V04: name is required, well formed, short enough and matches the folder
# --------------------------------------------------------------------------- #


def test_v04_name_matches_directory_is_valid(tmp_path: Path) -> None:
    """A name that matches the folder and the naming pattern does not trigger V04."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V04" not in _check_ids(violations)


def test_v04_name_missing_is_violation(tmp_path: Path) -> None:
    """A frontmatter without a ``name`` key is reported as V04."""
    skill_dir = write_skill(tmp_path, name=None, dir_name=DEFAULT_NAME)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V04" in _check_ids(violations)


@pytest.mark.parametrize(
    "bad_name",
    ["Sample-Skill", "sample_skill", "sample--skill"],
    ids=["uppercase", "underscore", "double-hyphen"],
)
def test_v04_name_pattern_violation(tmp_path: Path, bad_name: str) -> None:
    """Names must be lowercase alphanumerics joined by single hyphens."""
    skill_dir = write_skill(tmp_path, name=bad_name, dir_name=bad_name)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V04" in _check_ids(violations)


def test_v04_name_too_long_is_violation(tmp_path: Path) -> None:
    """A pattern-valid name longer than MAX_NAME_CHARS is reported as V04."""
    long_name = "a" * (MAX_NAME_CHARS + 1)
    skill_dir = write_skill(tmp_path, name=long_name, dir_name=long_name)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V04" in _check_ids(violations)


def test_v04_name_mismatched_directory_is_violation(tmp_path: Path) -> None:
    """A name that does not match its parent directory is reported as V04."""
    skill_dir = write_skill(tmp_path, name="sample-skill", dir_name="different-folder")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V04" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V05: description is required, within budget and double-quoted in source
# --------------------------------------------------------------------------- #


def test_v05_description_within_budget_is_valid(tmp_path: Path) -> None:
    """A short, quoted description does not trigger V05."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V05" not in _check_ids(violations)


def test_v05_description_missing_is_violation(tmp_path: Path) -> None:
    """A frontmatter without a ``description`` key is reported as V05."""
    skill_dir = write_skill(tmp_path, description=None)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V05" in _check_ids(violations)


def test_v05_description_empty_is_violation(tmp_path: Path) -> None:
    """An empty ``description`` string is reported as V05."""
    skill_dir = write_skill(tmp_path, description="")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V05" in _check_ids(violations)


def test_v05_description_too_long_is_violation(tmp_path: Path) -> None:
    """A description longer than MAX_DESCRIPTION_CHARS is reported as V05."""
    long_description = "あ" * (MAX_DESCRIPTION_CHARS + 1)
    skill_dir = write_skill(tmp_path, description=long_description)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V05" in _check_ids(violations)


def test_v05_description_not_quoted_in_source_is_violation(tmp_path: Path) -> None:
    """A description whose raw source line is unquoted is reported as V05."""
    skill_dir = write_skill(tmp_path, quote_description=False)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V05" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V06: license must be MIT
# --------------------------------------------------------------------------- #


def test_v06_license_mit_is_valid(tmp_path: Path) -> None:
    """``license: MIT`` does not trigger V06."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V06" not in _check_ids(violations)


def test_v06_license_missing_is_violation(tmp_path: Path) -> None:
    """A frontmatter without a ``license`` key is reported as V06."""
    skill_dir = write_skill(tmp_path, license_value=None)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V06" in _check_ids(violations)


def test_v06_license_wrong_value_is_violation(tmp_path: Path) -> None:
    """A license other than MIT is reported as V06."""
    skill_dir = write_skill(tmp_path, license_value="Apache-2.0")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V06" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V07: metadata.version is required, a string, and matches VERSION_PATTERN
# --------------------------------------------------------------------------- #


def test_v07_version_valid(tmp_path: Path) -> None:
    """A quoted semver string in ``metadata.version`` does not trigger V07."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V07" not in _check_ids(violations)


def test_v07_metadata_missing_is_violation(tmp_path: Path) -> None:
    """A frontmatter without a ``metadata`` key is reported as V07."""
    skill_dir = write_skill(tmp_path, version=None, marker_count=0, declare_usage=False)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V07" in _check_ids(violations)


def test_v07_metadata_not_a_mapping_is_violation(tmp_path: Path) -> None:
    """A ``metadata`` value that is not a mapping is reported as V07."""
    skill_dir = write_skill(tmp_path, metadata_raw='metadata: "1.0.0"', version=DEFAULT_VERSION)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V07" in _check_ids(violations)


def test_v07_version_not_a_string_is_violation(tmp_path: Path) -> None:
    """An unquoted version (parsed as a float by YAML) is reported as V07."""
    skill_dir = write_skill(tmp_path, version="1.0", quote_version=False)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V07" in _check_ids(violations)


def test_v07_version_pattern_mismatch_is_violation(tmp_path: Path) -> None:
    """A quoted version string that is not ``x.y.z`` is reported as V07."""
    skill_dir = write_skill(tmp_path, version="1.0", quote_version=True)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V07" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V08: body stays within MAX_BODY_LINES
# --------------------------------------------------------------------------- #


def test_v08_body_within_line_budget_is_valid(tmp_path: Path) -> None:
    """A short body does not trigger V08."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V08" not in _check_ids(violations)


def test_v08_body_exceeds_line_budget_is_violation(tmp_path: Path) -> None:
    """A body longer than MAX_BODY_LINES lines is reported as V08."""
    filler = "\n".join(f"本文行 {i}。" for i in range(MAX_BODY_LINES + 10))
    body = (
        f"> **skill version**: {DEFAULT_VERSION}\n"
        "\n"
        "セッション内で初めて本スキルを使用するときは\n"
        f"「{DEFAULT_NAME} スキル v{DEFAULT_VERSION} を使用します」と宣言する。\n"
        "\n"
        f"{filler}\n"
    )
    skill_dir = write_skill(tmp_path, body=body)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V08" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V09: exactly one version marker, agreeing with metadata.version
# --------------------------------------------------------------------------- #


def test_v09_single_matching_marker_is_valid(tmp_path: Path) -> None:
    """Exactly one marker matching ``metadata.version`` does not trigger V09."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V09" not in _check_ids(violations)


def test_v09_missing_marker_is_violation(tmp_path: Path) -> None:
    """A body without any version marker is reported as V09."""
    skill_dir = write_skill(tmp_path, marker_count=0)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V09" in _check_ids(violations)


def test_v09_duplicate_marker_is_violation(tmp_path: Path) -> None:
    """A body with two version marker lines is reported as V09."""
    skill_dir = write_skill(tmp_path, marker_count=2)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V09" in _check_ids(violations)


def test_v09_marker_version_mismatch_is_violation(tmp_path: Path) -> None:
    """A marker whose value disagrees with ``metadata.version`` is V09."""
    skill_dir = write_skill(tmp_path, marker_version="9.9.9")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V09" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V10: usage declaration names the skill and its version
# --------------------------------------------------------------------------- #


def test_v10_usage_declaration_present_is_valid(tmp_path: Path) -> None:
    """A correct usage declaration does not trigger V10."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V10" not in _check_ids(violations)


def test_v10_usage_declaration_missing_is_violation(tmp_path: Path) -> None:
    """A body without any usage declaration is reported as V10."""
    skill_dir = write_skill(tmp_path, declare_usage=False)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V10" in _check_ids(violations)


def test_v10_usage_declaration_version_mismatch_is_violation(tmp_path: Path) -> None:
    """A declared version that disagrees with ``metadata.version`` is V10."""
    skill_dir = write_skill(tmp_path, declare_version="2.0.0")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V10" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V11: no denylisted proper noun, path or product-flavoured phrase remains
# --------------------------------------------------------------------------- #


def test_v11_body_without_denylisted_terms_is_valid(tmp_path: Path) -> None:
    """A body free of denylisted terms does not trigger V11."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" not in _check_ids(violations)


def test_v11_subagent_name_is_violation(tmp_path: Path) -> None:
    """A subagent proper name (e.g. ``code-implementer``) is reported as V11."""
    skill_dir = write_skill(tmp_path, denylist_word="code-implementer サブエージェントを呼び出す。")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_claude_agents_config_path_is_violation(tmp_path: Path) -> None:
    """The agent-specific config path ``.claude/agents`` is reported as V11."""
    skill_dir = write_skill(tmp_path, denylist_word=".claude/agents 配下の定義を参照する。")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_personal_home_path_is_violation(tmp_path: Path) -> None:
    """A personal filesystem path (``/Users/``) is reported as V11."""
    skill_dir = write_skill(tmp_path, denylist_word="/Users/example/project を参照する。")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_product_flavoured_declaration_is_violation(tmp_path: Path) -> None:
    """A leftover product-flavoured phrase (``OpenCode用``) is reported as V11."""
    skill_dir = write_skill(tmp_path, denylist_word="OpenCode用の指示に従う。")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_claude_md_and_agents_md_are_not_denylisted(tmp_path: Path) -> None:
    """Regression guard: CLAUDE.md and AGENTS.md are deliberately allowed."""
    skill_dir = write_skill(
        tmp_path,
        denylist_word="CLAUDE.md と AGENTS.md の両方を参照して整合させる。",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" not in _check_ids(violations)


def test_v11_harness_denylist_terms_are_drawn_from_the_denylist() -> None:
    """The exemptible phrases are exactly the denylisted ones, one per harness."""
    assert validate.HARNESS_DENYLIST_TERMS == {
        "claude-code": "Claude用",
        "codex": "Codex用",
        "opencode": "OpenCode用",
        "antigravity": "Antigravity用",
    }
    assert set(validate.HARNESS_DENYLIST_TERMS) == set(validate.KNOWN_HARNESSES)
    assert all(term in validate.DENYLIST for term in validate.HARNESS_DENYLIST_TERMS.values())


def test_v11_declared_harness_phrase_is_valid(tmp_path: Path) -> None:
    """A skill that declares a harness may use that harness's phrase in its body."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        denylist_word="OpenCode用の手順に従う。",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" not in _check_ids(violations)


def test_v11_every_declared_harness_phrase_is_valid(tmp_path: Path) -> None:
    """Declaring two harnesses exempts the phrase belonging to each of them."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="codex, opencode",
        description=_harness_description("Codex", "OpenCode"),
        denylist_word="Codex用 と OpenCode用 の手順に従う。",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" not in _check_ids(violations)


def test_v11_undeclared_harness_phrase_is_violation(tmp_path: Path) -> None:
    """The exemption is per harness: an undeclared harness's phrase still fails."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        denylist_word="Claude用の手順に従う。",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_harness_phrase_without_compatibility_is_violation(tmp_path: Path) -> None:
    """Regression guard: a skill declaring nothing keeps the original strict behaviour."""
    skill_dir = write_skill(tmp_path, denylist_word="OpenCode用の手順に従う。")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_subagent_name_with_compatibility_is_violation(tmp_path: Path) -> None:
    """``compatibility`` never exempts a subagent proper name."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        denylist_word="code-implementer サブエージェントを呼び出す。",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


def test_v11_personal_home_path_with_compatibility_is_violation(tmp_path: Path) -> None:
    """``compatibility`` never exempts a personal filesystem path."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        denylist_word="/Users/example/project を参照する。",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V11" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V12: agents/openai.yaml exists and carries usable interface fields
# --------------------------------------------------------------------------- #


def test_v12_openai_yaml_valid(tmp_path: Path) -> None:
    """A well-formed ``agents/openai.yaml`` does not trigger V12."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V12" not in _check_ids(violations)


def test_v12_openai_yaml_missing_is_violation(tmp_path: Path) -> None:
    """A skill without ``agents/openai.yaml`` is reported as V12."""
    skill_dir = write_skill(tmp_path, write_openai_yaml=False)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V12" in _check_ids(violations)


def test_v12_openai_yaml_missing_interface_key_is_violation(tmp_path: Path) -> None:
    """Interface fields written outside the ``interface:`` mapping are V12."""
    yaml_text = (
        'display_name: "サンプル"\n'
        'short_description: "検証用の短い説明"\n'
        f'default_prompt: "${DEFAULT_NAME} を使ってください。"\n'
    )
    skill_dir = write_skill(tmp_path, openai_yaml_content=yaml_text)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V12" in _check_ids(violations)


def test_v12_default_prompt_missing_name_token_is_violation(tmp_path: Path) -> None:
    """A ``default_prompt`` without ``$<name>`` is reported as V12."""
    yaml_text = (
        "interface:\n"
        '  display_name: "サンプル"\n'
        '  short_description: "検証用の短い説明"\n'
        '  default_prompt: "スキルを使ってください。"\n'
    )
    skill_dir = write_skill(tmp_path, openai_yaml_content=yaml_text)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V12" in _check_ids(violations)


def test_v12_short_description_too_long_is_violation(tmp_path: Path) -> None:
    """A ``short_description`` longer than MAX_SHORT_DESCRIPTION_CHARS is V12."""
    long_short_description = "あ" * (MAX_SHORT_DESCRIPTION_CHARS + 1)
    yaml_text = (
        "interface:\n"
        '  display_name: "サンプル"\n'
        f'  short_description: "{long_short_description}"\n'
        f'  default_prompt: "${DEFAULT_NAME} を使ってください。"\n'
    )
    skill_dir = write_skill(tmp_path, openai_yaml_content=yaml_text)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V12" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V15: compatibility lists known harnesses, each exactly once
# --------------------------------------------------------------------------- #


def test_v15_known_harnesses_map_each_key_to_its_display_name() -> None:
    """The harness table is the single source of accepted keys and their spelling."""
    assert validate.KNOWN_HARNESSES == {
        "claude-code": "Claude Code",
        "codex": "Codex",
        "opencode": "OpenCode",
        "antigravity": "Antigravity",
    }


def test_v15_no_compatibility_key_is_valid(tmp_path: Path) -> None:
    """A skill that omits ``compatibility`` is common to every harness, not a violation."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" not in _check_ids(violations)


@pytest.mark.parametrize(
    ("harness", "display_name"),
    [("claude-code", "Claude Code"), ("codex", "Codex"), ("opencode", "OpenCode")],
    ids=["claude-code", "codex", "opencode"],
)
def test_v15_single_known_harness_is_valid(tmp_path: Path, harness: str, display_name: str) -> None:
    """Every key of the harness table is accepted, and such a skill is otherwise clean."""
    skill_dir = write_skill(
        tmp_path,
        compatibility=harness,
        description=_harness_description(display_name),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert violations == []


def test_v15_two_known_harnesses_is_valid(tmp_path: Path) -> None:
    """A comma-separated pair of known keys is accepted."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="codex, opencode",
        description=_harness_description("Codex", "OpenCode"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" not in _check_ids(violations)


def test_v15_extra_whitespace_around_keys_is_valid(tmp_path: Path) -> None:
    """Elements are stripped before being matched, so the spacing is free."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="  codex ,  opencode  ",
        description=_harness_description("Codex", "OpenCode"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" not in _check_ids(violations)


@pytest.mark.parametrize(
    "unknown_value",
    ["OpenCode", "opencode-cli", "unknown-harness", "opencode, claude"],
    ids=["display-name", "suffixed", "unrelated", "unknown-among-known"],
)
def test_v15_unknown_harness_is_violation(tmp_path: Path, unknown_value: str) -> None:
    """A word outside the harness table is not a declaration an installer can act on."""
    skill_dir = write_skill(tmp_path, compatibility=unknown_value)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" in _check_ids(violations)


@pytest.mark.parametrize(
    "empty_element_value",
    ["opencode, ", ",opencode", "opencode,,codex", ""],
    ids=["trailing-comma", "leading-comma", "double-comma", "empty-string"],
)
def test_v15_empty_element_is_violation(tmp_path: Path, empty_element_value: str) -> None:
    """An empty element means the list itself is malformed."""
    skill_dir = write_skill(tmp_path, compatibility=empty_element_value)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" in _check_ids(violations)


def test_v15_duplicate_harness_is_violation(tmp_path: Path) -> None:
    """Naming the same harness twice is a copy/paste slip rather than a declaration."""
    skill_dir = write_skill(tmp_path, compatibility="opencode, opencode")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" in _check_ids(violations)


@pytest.mark.parametrize(
    "raw_block",
    [
        "compatibility:\n  - opencode",
        "compatibility: 3",
        "compatibility:\n  opencode: true",
    ],
    ids=["list", "number", "mapping"],
)
def test_v15_non_string_value_is_violation(tmp_path: Path, raw_block: str) -> None:
    """``compatibility`` carries a comma-separated string, never a YAML structure."""
    skill_dir = write_skill(tmp_path, compatibility_raw=raw_block)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V15" in _check_ids(violations)


# --------------------------------------------------------------------------- #
# V16: description opens with the preamble naming the declared harnesses
# --------------------------------------------------------------------------- #


def test_v16_no_compatibility_key_is_valid(tmp_path: Path) -> None:
    """Without a ``compatibility`` declaration there is no preamble to require."""
    skill_dir = write_skill(tmp_path)
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" not in _check_ids(violations)


def test_v16_single_harness_preamble_is_valid(tmp_path: Path) -> None:
    """One declared harness asks for its display name followed by ``専用。``."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" not in _check_ids(violations)


def test_v16_two_harness_preamble_is_valid(tmp_path: Path) -> None:
    """Two declared harnesses are joined with ``' / '`` in the preamble."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="codex, opencode",
        description=_harness_description("Codex", "OpenCode"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" not in _check_ids(violations)


def test_v16_preamble_in_the_declared_order_is_valid(tmp_path: Path) -> None:
    """The display names follow the order the ``compatibility`` value lists them in."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode, codex",
        description=_harness_description("OpenCode", "Codex"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" not in _check_ids(violations)


def test_v16_missing_preamble_is_violation(tmp_path: Path) -> None:
    """A harness-specific skill whose description never says so is reported as V16."""
    skill_dir = write_skill(tmp_path, compatibility="opencode")
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


def test_v16_preamble_naming_another_harness_is_violation(tmp_path: Path) -> None:
    """The preamble must name the declared harness, not a different one."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("Codex"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


def test_v16_preamble_with_a_missing_display_name_is_violation(tmp_path: Path) -> None:
    """Every declared harness has to appear in the preamble, not just the first one."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="codex, opencode",
        description=_harness_description("Codex"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


def test_v16_preamble_in_the_wrong_order_is_violation(tmp_path: Path) -> None:
    """Display names in an order the ``compatibility`` value does not use is V16."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="codex, opencode",
        description=_harness_description("OpenCode", "Codex"),
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


def test_v16_preamble_not_at_the_start_is_violation(tmp_path: Path) -> None:
    """The preamble opens the description so a truncated listing still shows it."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=f"サンプル。{_harness_description('OpenCode')}",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


def test_v16_misspelled_display_name_is_violation(tmp_path: Path) -> None:
    """The display name is compared verbatim, so a casing slip is a violation."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=f"Opencode 専用。{DEFAULT_DESCRIPTION}",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


def test_v16_preamble_without_the_separator_spaces_is_violation(tmp_path: Path) -> None:
    """The join is ``' / '``, so ``'Codex/OpenCode 専用。'`` does not match."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="codex, opencode",
        description=f"Codex/OpenCode 専用。{DEFAULT_DESCRIPTION}",
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert "V16" in _check_ids(violations)


@pytest.mark.parametrize(
    "invalid_value",
    ["OpenCode", "opencode-cli", "opencode, ", "opencode,,codex", "opencode, opencode"],
    ids=["display-name", "suffixed", "trailing-comma", "double-comma", "duplicate"],
)
def test_v16_invalid_compatibility_is_not_double_reported(
    tmp_path: Path, invalid_value: str
) -> None:
    """A value V15 already rejects has no expected preamble, so V16 stays silent."""
    skill_dir = write_skill(tmp_path, compatibility=invalid_value)
    check_ids = _check_ids(validate_skill(skill_dir, tmp_path))
    assert "V15" in check_ids
    assert "V16" not in check_ids


def test_v16_non_string_compatibility_is_not_double_reported(tmp_path: Path) -> None:
    """A non-string value is reported once, by V15 alone."""
    skill_dir = write_skill(tmp_path, compatibility_raw="compatibility:\n  - opencode")
    check_ids = _check_ids(validate_skill(skill_dir, tmp_path))
    assert "V15" in check_ids
    assert "V16" not in check_ids


# --------------------------------------------------------------------------- #
# V17: external.json is a valid declaration and no external/ content is committed
# --------------------------------------------------------------------------- #

EXTERNAL_DIR_RELPATH = f"skills/{DEFAULT_NAME}/external"
EXTERNAL_JSON_RELPATH = f"skills/{DEFAULT_NAME}/external.json"


#: Sentinel meaning "leave this key out"; ``None`` is a real JSON ``null``.
_OMIT: Any = object()


def _entry(**overrides: Any) -> dict[str, Any]:
    """Return a minimal valid ``externals`` element with ``overrides`` applied.

    A value of :data:`_OMIT` removes the key, so a test can express "the key is
    missing" as well as "the key has a wrong value".
    """
    entry: dict[str, Any] = {
        "name": "ref-docs",
        "origin": "https://example.com/org/repo.git",
        "path": "docs",
    }
    entry.update(overrides)
    return {key: value for key, value in entry.items() if value is not _OMIT}


def _declaration(*entries: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """Return a valid declaration holding ``entries`` (one default entry if none).

    ``overrides`` replace top-level keys; :data:`_OMIT` removes one.
    """
    document: dict[str, Any] = {
        "format": 1,
        "externals": list(entries) if entries else [_entry()],
    }
    document.update(overrides)
    return {key: value for key, value in document.items() if value is not _OMIT}


def _write_declared_skill(tmp_path: Path, document: Any) -> Path:
    """Write a compliant skill whose ``external.json`` is ``document`` as JSON."""
    return write_skill(tmp_path, extra_files={"external.json": json.dumps(document)})


def _external_violations(tmp_path: Path, skill_dir: Path) -> list[Violation]:
    """Run V17 alone against ``skill_dir``."""
    return check_external_declaration(skill_dir, tmp_path)


def _assert_declaration_violation(violations: list[Violation]) -> None:
    """Assert there is at least one violation, all V17 against ``external.json``."""
    assert violations
    assert {(v.check, v.path, v.line) for v in violations} == {("V17", EXTERNAL_JSON_RELPATH, None)}


def test_v17_constants_have_the_specified_values() -> None:
    """The names and values other code and the spec refer to are fixed."""
    assert validate.EXTERNAL_DECLARATION_FILENAME == "external.json"
    assert validate.EXTERNAL_CONTENT_DIRNAME == "external"
    assert validate.EXTERNAL_DECLARATION_FORMAT == 1


def test_v17_no_declaration_and_no_external_dir_is_valid(tmp_path: Path) -> None:
    """A skill with neither the declaration nor ``external/`` is not affected."""
    skill_dir = write_skill(tmp_path)
    assert check_external_declaration(skill_dir, tmp_path) == []
    assert "V17" not in _check_ids(validate_skill(skill_dir, tmp_path))


def test_v17_minimal_declaration_is_valid(tmp_path: Path) -> None:
    """The smallest well-formed declaration passes, through the full pipeline too."""
    skill_dir = _write_declared_skill(tmp_path, _declaration())
    assert check_external_declaration(skill_dir, tmp_path) == []
    assert validate_skill(skill_dir, tmp_path) == []


def test_v17_ref_include_and_unknown_keys_are_valid(tmp_path: Path) -> None:
    """``ref``, ``include`` and unknown keys (top level and per element) are allowed."""
    document = _declaration(
        _entry(
            ref="v1.2.3",
            include=["docs/", "README.md", "src/a.py"],
            note="free-form",
        ),
        _entry(name="second-1", ref="main"),
        comment="top-level unknown key",
    )
    skill_dir = _write_declared_skill(tmp_path, document)
    assert check_external_declaration(skill_dir, tmp_path) == []


@pytest.mark.parametrize(
    "path_value",
    [".", "docs", "docs/guide", "a/b/c.md", "docs/"],
    ids=["dot", "single", "nested", "file", "trailing-slash"],
)
def test_v17_relative_path_is_valid(tmp_path: Path, path_value: str) -> None:
    """``path`` may be ``.`` (the repository root) or any relative path."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(path=path_value)))
    assert check_external_declaration(skill_dir, tmp_path) == []


def test_v17_name_at_the_length_limit_is_valid(tmp_path: Path) -> None:
    """A name of exactly ``MAX_NAME_CHARS`` characters passes."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(name="a" * MAX_NAME_CHARS)))
    assert check_external_declaration(skill_dir, tmp_path) == []


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com/org/repo",
        "https://example.com/org/repo.git",
        "https://example.com:8443/org/repo",
        "https://example.com",
    ],
    ids=["plain", "git-suffix", "port", "host-only"],
)
def test_v17_https_origin_is_valid(tmp_path: Path, origin: str) -> None:
    """An ``https://`` URL with a host and no credentials passes."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(origin=origin)))
    assert check_external_declaration(skill_dir, tmp_path) == []


def test_v17_external_dir_alone_is_violation(tmp_path: Path) -> None:
    """A fetched ``external/`` folder is reported even with no declaration."""
    skill_dir = write_skill(tmp_path, extra_files={"external/ref-docs/a.md": "x"})
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path, v.line) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH, None)]


def test_v17_empty_external_dir_is_violation(tmp_path: Path) -> None:
    """An empty ``external/`` directory is still a committed ``external/``."""
    skill_dir = write_skill(tmp_path)
    (skill_dir / "external").mkdir()
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH)]


def test_v17_external_file_is_violation(tmp_path: Path) -> None:
    """A plain file named ``external`` is rejected like the directory."""
    skill_dir = write_skill(tmp_path, extra_files={"external": "x"})
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH)]


def test_v17_external_symlink_is_violation(tmp_path: Path) -> None:
    """A symlink named ``external`` is rejected."""
    skill_dir = write_skill(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", skill_dir / "external")
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH)]


def test_v17_dangling_external_symlink_is_violation(tmp_path: Path) -> None:
    """A symlink named ``external`` is rejected even when its target is missing."""
    skill_dir = write_skill(tmp_path)
    os.symlink(tmp_path / "does-not-exist", skill_dir / "external")
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH)]


def test_v17_declaration_and_external_dir_both_are_reported(tmp_path: Path) -> None:
    """A valid declaration does not excuse a committed ``external/``."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={
            "external.json": json.dumps(_declaration()),
            "external/ref-docs/a.md": "x",
        },
    )
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH)]


def test_v17_external_dir_and_bad_declaration_are_both_reported(tmp_path: Path) -> None:
    """Both problems are returned together, ``external/`` first."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={
            "external.json": json.dumps(_declaration(format=2)),
            "external/ref-docs/a.md": "x",
        },
    )
    violations = check_external_declaration(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [
        ("V17", EXTERNAL_DIR_RELPATH),
        ("V17", EXTERNAL_JSON_RELPATH),
    ]


def test_v17_declaration_that_is_a_directory_is_violation(tmp_path: Path) -> None:
    """``external.json`` must be a regular file."""
    skill_dir = write_skill(tmp_path)
    (skill_dir / "external.json").mkdir()
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "raw_text",
    ["", "{", "not json", "{'format': 1}", '{"format": 1,}', "NaN", "Infinity", "-Infinity"],
    ids=[
        "empty",
        "truncated",
        "prose",
        "single-quotes",
        "trailing-comma",
        "nan",
        "infinity",
        "negative-infinity",
    ],
)
def test_v17_not_json_is_single_violation(tmp_path: Path, raw_text: str) -> None:
    """Text that is not strict JSON yields exactly one violation."""
    skill_dir = write_skill(tmp_path, extra_files={"external.json": raw_text})
    violations = check_external_declaration(skill_dir, tmp_path)
    _assert_declaration_violation(violations)
    assert len(violations) == 1


def test_v17_json_constant_inside_an_object_is_violation(tmp_path: Path) -> None:
    """``NaN`` nested in an otherwise valid object is rejected too."""
    raw_text = '{"format": 1, "externals": [{"name": "a", "origin": "https://h/x", "path": ".",'
    raw_text += ' "score": NaN}]}'
    skill_dir = write_skill(tmp_path, extra_files={"external.json": raw_text})
    violations = check_external_declaration(skill_dir, tmp_path)
    _assert_declaration_violation(violations)
    assert len(violations) == 1


def test_v17_non_utf8_declaration_is_single_violation(tmp_path: Path) -> None:
    """Bytes that are not UTF-8 are reported rather than raising."""
    skill_dir = write_skill(tmp_path)
    (skill_dir / "external.json").write_bytes(b'{"format": 1, "x": "\xff\xfe"}')
    violations = check_external_declaration(skill_dir, tmp_path)
    _assert_declaration_violation(violations)
    assert len(violations) == 1


@pytest.mark.parametrize(
    "document",
    [[], [_entry()], "text", 1, None, True],
    ids=["empty-array", "array-of-entries", "string", "number", "null", "boolean"],
)
def test_v17_top_level_not_an_object_is_single_violation(tmp_path: Path, document: Any) -> None:
    """A top level that is not an object yields exactly one violation."""
    skill_dir = _write_declared_skill(tmp_path, document)
    violations = check_external_declaration(skill_dir, tmp_path)
    _assert_declaration_violation(violations)
    assert len(violations) == 1


@pytest.mark.parametrize(
    "raw_value",
    ["2", "0", '"1"', "true", "1.0", "null", "[1]", "-1"],
    ids=["two", "zero", "string-one", "true", "float-one", "null", "array", "negative"],
)
def test_v17_format_not_integer_one_is_violation(tmp_path: Path, raw_value: str) -> None:
    """``format`` must be the integer ``1``; ``true``, ``1.0`` and ``"1"`` are not."""
    raw_text = (
        '{"format": ' + raw_value + ', "externals": '
        '[{"name": "a", "origin": "https://h/x", "path": "."}]}'
    )
    skill_dir = write_skill(tmp_path, extra_files={"external.json": raw_text})
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


def test_v17_format_missing_is_violation(tmp_path: Path) -> None:
    """A declaration without ``format`` is rejected."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(format=_OMIT))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "externals",
    [_OMIT, [], None, {}, {"name": "a"}, "text", 1],
    ids=["missing", "empty", "null", "empty-object", "object", "string", "number"],
)
def test_v17_externals_not_a_nonempty_array_is_violation(tmp_path: Path, externals: Any) -> None:
    """``externals`` must be an array of at least one element."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(externals=externals))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "element",
    ["text", 1, None, ["name"], True],
    ids=["string", "number", "null", "array", "boolean"],
)
def test_v17_element_not_an_object_is_violation(tmp_path: Path, element: Any) -> None:
    """Every element of ``externals`` must be an object."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(externals=[element]))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize("missing_key", ["name", "origin", "path"])
def test_v17_required_key_missing_is_violation(tmp_path: Path, missing_key: str) -> None:
    """``name``, ``origin`` and ``path`` are each required."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(**{missing_key: _OMIT})))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "bad_name",
    ["Ref-Docs", "ref_docs", "ref docs", "-ref", "ref-", "ref--docs", "", "a" * 65, 1, None, ["a"]],
    ids=[
        "uppercase",
        "underscore",
        "space",
        "leading-hyphen",
        "trailing-hyphen",
        "double-hyphen",
        "empty",
        "too-long",
        "number",
        "null",
        "array",
    ],
)
def test_v17_bad_name_is_violation(tmp_path: Path, bad_name: Any) -> None:
    """``name`` is a string matching the skill-name pattern within the length limit."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(name=bad_name)))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


def test_v17_duplicate_name_is_violation(tmp_path: Path) -> None:
    """Two elements may not share a ``name``."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(path="a"), _entry(path="b")))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "bad_origin",
    [
        "http://example.com/org/repo",
        "ssh://git@example.com/org/repo",
        "git@example.com:org/repo.git",
        "git://example.com/org/repo",
        "file:///srv/repo",
        "../repo",
        "/srv/repo",
        "example.com/org/repo",
        "https://user:pw@example.com/x",
        "https://token@example.com/x",
        "https://:pw@example.com/x",
        "https://",
        "https:///org/repo",
        "https://[::1/x",
        "",
        1,
        None,
        ["https://example.com/x"],
    ],
    ids=[
        "http",
        "ssh",
        "scp-style",
        "git-scheme",
        "file",
        "relative-path",
        "absolute-path",
        "no-scheme",
        "user-and-password",
        "token-only",
        "password-only",
        "no-host",
        "empty-host",
        "broken-netloc",
        "empty",
        "number",
        "null",
        "array",
    ],
)
def test_v17_bad_origin_is_violation(tmp_path: Path, bad_origin: Any) -> None:
    """``origin`` is an ``https://`` URL with a host and no credentials."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(origin=bad_origin)))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "bad_path",
    ["/docs", "/", "../docs", "docs/../x", "docs/..", "..", "docs\\guide", "\\docs", "", 1, None],
    ids=[
        "absolute",
        "root",
        "leading-parent",
        "middle-parent",
        "trailing-parent",
        "only-parent",
        "backslash",
        "leading-backslash",
        "empty",
        "number",
        "null",
    ],
)
def test_v17_bad_path_is_violation(tmp_path: Path, bad_path: Any) -> None:
    """``path`` is a non-empty relative path with no ``..`` part and no backslash."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(path=bad_path)))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


@pytest.mark.parametrize(
    "ref",
    ["main", "v1.2.3", "0123abcd", "feature/x"],
    ids=["branch", "tag", "commit", "slash"],
)
def test_v17_ref_string_is_valid(tmp_path: Path, ref: str) -> None:
    """Any non-empty string is accepted as ``ref``."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(ref=ref)))
    assert check_external_declaration(skill_dir, tmp_path) == []


@pytest.mark.parametrize(
    "bad_ref",
    ["", 1, None, True, ["main"], {"name": "main"}],
    ids=["empty", "number", "null", "boolean", "array", "object"],
)
def test_v17_bad_ref_is_violation(tmp_path: Path, bad_ref: Any) -> None:
    """``ref``, when present, is a non-empty string."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(ref=bad_ref)))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


def test_v17_include_with_directory_and_file_entries_is_valid(tmp_path: Path) -> None:
    """``include`` entries may end in ``/`` to take a whole directory."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(include=["docs/", "a.md"])))
    assert check_external_declaration(skill_dir, tmp_path) == []


@pytest.mark.parametrize(
    "bad_include",
    [
        "docs/",
        {},
        None,
        1,
        [],
        ["../x"],
        ["docs/../x"],
        ["docs/.."],
        ["/etc/passwd"],
        ["docs\\x"],
        [""],
        [1],
        [None],
        ["docs/", ["x"]],
        ["ok.md", "../x"],
    ],
    ids=[
        "string",
        "object",
        "null",
        "number",
        "empty-array",
        "parent",
        "middle-parent",
        "trailing-parent",
        "absolute",
        "backslash",
        "empty-string",
        "number-element",
        "null-element",
        "array-element",
        "one-bad-among-good",
    ],
)
def test_v17_bad_include_is_violation(tmp_path: Path, bad_include: Any) -> None:
    """``include``, when present, is a non-empty array of safe relative paths."""
    skill_dir = _write_declared_skill(tmp_path, _declaration(_entry(include=bad_include)))
    _assert_declaration_violation(check_external_declaration(skill_dir, tmp_path))


def test_v17_independent_faults_are_all_reported(tmp_path: Path) -> None:
    """Faults in different elements and levels are returned together, not first-only."""
    document = _declaration(
        _entry(name="Bad_Name"),
        _entry(name="second", origin="http://example.com/x"),
        _entry(name="third", path="../x"),
        format=2,
    )
    skill_dir = _write_declared_skill(tmp_path, document)
    violations = check_external_declaration(skill_dir, tmp_path)
    _assert_declaration_violation(violations)
    assert len(violations) >= 4
    assert len({v.message for v in violations}) == len(violations)


def test_v17_runs_inside_validate_skill_after_other_checks(tmp_path: Path) -> None:
    """V17 reaches ``validate_skill`` and is listed after every other check."""
    skill_dir = write_skill(
        tmp_path,
        license_value="Apache-2.0",
        compatibility="opencode",
        extra_files={"external/ref-docs/a.md": "x", "external.json": json.dumps(_declaration())},
    )
    checks = [v.check for v in validate_skill(skill_dir, tmp_path)]
    assert "V06" in checks
    assert "V16" in checks
    assert checks[-1] == "V17"
    assert checks.count("V17") == 1


def test_v17_runs_when_skill_md_is_missing(tmp_path: Path) -> None:
    """A missing ``SKILL.md`` does not hide a committed ``external/`` (V01 then V17)."""
    skill_dir = tmp_path / "skills" / DEFAULT_NAME
    (skill_dir / "external" / "ref-docs").mkdir(parents=True)
    (skill_dir / "external" / "ref-docs" / "a.md").write_text("x", encoding="utf-8")
    violations = validate_skill(skill_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [
        ("V01", f"skills/{DEFAULT_NAME}/SKILL.md"),
        ("V17", EXTERNAL_DIR_RELPATH),
    ]


def test_v17_runs_when_frontmatter_is_broken(tmp_path: Path) -> None:
    """A SKILL.md that fails V02 does not hide a bad declaration either."""
    skill_dir = write_skill(
        tmp_path,
        raw_content="no frontmatter here\n",
        extra_files={"external.json": json.dumps(_declaration(format=2))},
    )
    checks = [v.check for v in validate_skill(skill_dir, tmp_path)]
    assert checks == ["V02", "V17"]


def test_v17_surfaces_through_validate_repository(tmp_path: Path) -> None:
    """The repository-level entry point reports V17 for a skill that has ``external/``."""
    write_skill(tmp_path, extra_files={"external/ref-docs/a.md": "x"})
    violations = validate_repository(tmp_path, min_skills=1)
    assert [(v.check, v.path) for v in violations] == [("V17", EXTERNAL_DIR_RELPATH)]


# --------------------------------------------------------------------------- #
# V18: passages that claim to be the same text are identical
# --------------------------------------------------------------------------- #

V18_HEADING = "## 共有の節"


def _write_skills_file(tmp_path: Path, rel_path: str, text: str) -> None:
    """Write ``text`` to ``tmp_path/skills/<rel_path>``, creating parent folders."""
    path = tmp_path / "skills" / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _files_group(*paths: str, name: str = "shared-file") -> Any:
    """Return a one-group table comparing the whole files at ``paths``."""
    return (validate.SharedTextGroup.files(name, *paths),)


def _sections_group(*paths: str, heading: str = V18_HEADING, name: str = "shared-section") -> Any:
    """Return a one-group table comparing the ``heading`` section of each file."""
    return (validate.SharedTextGroup.sections(name, heading, *paths),)


def _shared_text_violations(tmp_path: Path, groups: Any) -> list[Violation]:
    """Run V18 alone against the repository at ``tmp_path`` with ``groups``."""
    return validate.check_shared_text(tmp_path, groups)


def _document(*, before: Sequence[str], section: Sequence[str], after: Sequence[str]) -> str:
    """Join three runs of lines into one Markdown document ending in a newline."""
    return "\n".join([*before, *section, *after]) + "\n"


SHARED_SECTION = (
    V18_HEADING,
    "",
    "共有される本文。",
    "",
    "### 下位の見出し",
    "",
    "下位の節の本文。",
)


def test_v18_identical_whole_files_is_valid(tmp_path: Path) -> None:
    """Two byte-identical files registered as a whole-file group are clean."""
    _write_skills_file(tmp_path, "a/references/x.md", "# 表題\n\n本文。\n")
    _write_skills_file(tmp_path, "b/references/x.md", "# 表題\n\n本文。\n")
    groups = _files_group("a/references/x.md", "b/references/x.md")
    assert _shared_text_violations(tmp_path, groups) == []


def test_v18_whole_files_differing_is_violation(tmp_path: Path) -> None:
    """A changed line is reported with the group name, both line numbers and both lines."""
    _write_skills_file(tmp_path, "a/references/x.md", "# 表題\n\n本文その一。\n末尾。\n")
    _write_skills_file(tmp_path, "b/references/x.md", "# 表題\n\n本文その二。\n末尾。\n")
    groups = _files_group("a/references/x.md", "b/references/x.md", name="reference-x")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [
        ("V18", "skills/b/references/x.md", 3)
    ]
    message = violations[0].message
    assert "reference-x" in message
    assert "skills/a/references/x.md" in message
    assert "line 3" in message
    assert repr("本文その一。") in message
    assert repr("本文その二。") in message


def test_v18_identical_sections_at_different_positions_is_valid(tmp_path: Path) -> None:
    """Only the section is compared: the text around it and its position may differ."""
    _write_skills_file(
        tmp_path,
        "a/SKILL.md",
        _document(before=["# a", "", "前置き。", ""], section=SHARED_SECTION, after=["", "## 後"]),
    )
    _write_skills_file(
        tmp_path,
        "b/SKILL.md",
        _document(before=["# b", ""], section=SHARED_SECTION, after=["", "## 別の後", "違う。"]),
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    assert _shared_text_violations(tmp_path, groups) == []


def test_v18_sections_differing_is_violation(tmp_path: Path) -> None:
    """Line numbers in the report are file line numbers, one per target."""
    changed = list(SHARED_SECTION)
    changed[2] = "書き換えた本文。"
    _write_skills_file(
        tmp_path,
        "a/SKILL.md",
        _document(before=["# a", "", "前置き。", ""], section=SHARED_SECTION, after=[]),
    )
    _write_skills_file(
        tmp_path, "b/SKILL.md", _document(before=["# b", ""], section=changed, after=[])
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md", name="section-group")
    violations = _shared_text_violations(tmp_path, groups)
    # The changed line is the section's third line: line 7 in a (four lines of
    # preamble) and line 5 in b (two lines of preamble).
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", 5)]
    message = violations[0].message
    assert "section-group" in message
    assert "line 7" in message
    assert "line 5" in message
    assert repr("共有される本文。") in message
    assert repr("書き換えた本文。") in message


def test_v18_section_cut_short_is_violation(tmp_path: Path) -> None:
    """A section that is a strict prefix of the other still fails, at its end."""
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=[])
    )
    _write_skills_file(
        tmp_path, "b/SKILL.md", _document(before=[], section=SHARED_SECTION[:3], after=[])
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", 4)]
    assert repr("") in violations[0].message


def test_v18_every_differing_target_is_reported(tmp_path: Path) -> None:
    """With three targets, each one that differs from the first is reported."""
    _write_skills_file(tmp_path, "a/x.md", "同じ。\n")
    _write_skills_file(tmp_path, "b/x.md", "違う一。\n")
    _write_skills_file(tmp_path, "c/x.md", "違う二。\n")
    groups = _files_group("a/x.md", "b/x.md", "c/x.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [
        ("V18", "skills/b/x.md", 1),
        ("V18", "skills/c/x.md", 1),
    ]


def test_v18_line_endings_and_trailing_blank_lines_are_ignored_is_valid(tmp_path: Path) -> None:
    """CRLF line endings and trailing blank lines do not count as differences."""
    _write_skills_file(tmp_path, "a/x.md", "一行目。\n二行目。\n")
    (tmp_path / "skills" / "b").mkdir(parents=True)
    (tmp_path / "skills" / "b" / "x.md").write_bytes("一行目。\r\n二行目。\r\n\r\n\r\n".encode())
    groups = _files_group("a/x.md", "b/x.md")
    assert _shared_text_violations(tmp_path, groups) == []


def test_v18_trailing_blank_lines_before_the_next_heading_are_ignored_is_valid(
    tmp_path: Path,
) -> None:
    """A section followed by more blank lines in one file than the other is still equal."""
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=["", "## 次"])
    )
    _write_skills_file(
        tmp_path, "b/SKILL.md", _document(before=[], section=SHARED_SECTION, after=["## 次"])
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    assert _shared_text_violations(tmp_path, groups) == []


def test_v18_section_includes_lower_level_headings_is_violation(tmp_path: Path) -> None:
    """A difference under a ``###`` subheading belongs to the ``##`` section."""
    changed = list(SHARED_SECTION)
    changed[-1] = "下位の節の別の本文。"
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=[])
    )
    _write_skills_file(tmp_path, "b/SKILL.md", _document(before=[], section=changed, after=[]))
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", 7)]


@pytest.mark.parametrize("next_heading", ["## 次の節", "# 上位の見出し"], ids=["same", "higher"])
def test_v18_section_ends_at_same_or_higher_level_heading_is_valid(
    tmp_path: Path, next_heading: str
) -> None:
    """Text after the next heading of the same or a higher level is not compared."""
    _write_skills_file(
        tmp_path,
        "a/SKILL.md",
        _document(before=[], section=SHARED_SECTION, after=[next_heading, "a だけの本文。"]),
    )
    _write_skills_file(
        tmp_path,
        "b/SKILL.md",
        _document(before=[], section=SHARED_SECTION, after=[next_heading, "b だけの本文。"]),
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    assert _shared_text_violations(tmp_path, groups) == []


@pytest.mark.parametrize("fence", ["```", "~~~"], ids=["backticks", "tildes"])
def test_v18_hash_line_inside_code_block_does_not_end_the_section_is_violation(
    tmp_path: Path, fence: str
) -> None:
    """A ``#`` line in a code block is not a heading, so text after it is still compared."""
    code_block = [fence, "## コード中の行", fence]
    _write_skills_file(
        tmp_path,
        "a/SKILL.md",
        _document(before=[], section=[*SHARED_SECTION, *code_block, "後続の本文。"], after=[]),
    )
    _write_skills_file(
        tmp_path,
        "b/SKILL.md",
        _document(before=[], section=[*SHARED_SECTION, *code_block, "別の後続。"], after=[]),
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", 11)]


def test_v18_heading_inside_code_block_is_not_found_is_violation(tmp_path: Path) -> None:
    """The heading text quoted inside a code block does not count as the heading."""
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=[])
    )
    _write_skills_file(
        tmp_path,
        "b/SKILL.md",
        _document(before=["```"], section=SHARED_SECTION, after=["```"]),
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", None)]
    assert V18_HEADING in violations[0].message


def test_v18_missing_file_is_violation(tmp_path: Path) -> None:
    """A registered file that does not exist is reported rather than skipped."""
    _write_skills_file(tmp_path, "a/x.md", "本文。\n")
    groups = _files_group("a/x.md", "b/x.md", name="renamed-file")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/x.md", None)]
    assert "renamed-file" in violations[0].message


def test_v18_missing_heading_is_violation(tmp_path: Path) -> None:
    """A registered heading that is absent (e.g. renamed) is reported rather than skipped."""
    renamed = [V18_HEADING + "(改題)", *SHARED_SECTION[1:]]
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=[])
    )
    _write_skills_file(tmp_path, "b/SKILL.md", _document(before=[], section=renamed, after=[]))
    groups = _sections_group("a/SKILL.md", "b/SKILL.md", name="renamed-heading")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", None)]
    assert "renamed-heading" in violations[0].message
    assert V18_HEADING in violations[0].message


def test_v18_heading_appearing_twice_is_violation(tmp_path: Path) -> None:
    """A heading that occurs twice is ambiguous, so it is reported instead of guessed."""
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=[])
    )
    _write_skills_file(
        tmp_path,
        "b/SKILL.md",
        _document(before=[], section=SHARED_SECTION, after=list(SHARED_SECTION)),
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path) for v in violations] == [("V18", "skills/b/SKILL.md")]


def test_v18_lower_level_heading_with_the_same_text_is_not_the_section(tmp_path: Path) -> None:
    """``### 共有の節`` does not match the registered ``## 共有の節``."""
    _write_skills_file(
        tmp_path, "a/SKILL.md", _document(before=[], section=SHARED_SECTION, after=[])
    )
    _write_skills_file(
        tmp_path,
        "b/SKILL.md",
        _document(before=[], section=["#" + V18_HEADING, *SHARED_SECTION[1:]], after=[]),
    )
    groups = _sections_group("a/SKILL.md", "b/SKILL.md")
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.check, v.path, v.line) for v in violations] == [("V18", "skills/b/SKILL.md", None)]


@pytest.mark.parametrize(
    "build",
    [
        lambda: validate.SharedTextGroup.files("one", "a/x.md"),
        lambda: validate.SharedTextGroup.sections("one", V18_HEADING, "a/SKILL.md"),
        lambda: validate.SharedTextGroup.sections("bad", "共有の節", "a/x.md", "b/x.md"),
        lambda: validate.SharedTextGroup.files("bad", "/abs/x.md", "b/x.md"),
        lambda: validate.SharedTextGroup.files("bad", "a/../x.md", "b/x.md"),
    ],
    ids=["one-file", "one-section", "not-a-heading", "absolute-path", "parent-part"],
)
def test_v18_malformed_group_is_rejected(build: Any) -> None:
    """A table entry that could never be checked is refused when it is built."""
    with pytest.raises(ValueError, match="SharedText"):
        build()


def test_v18_registered_groups_cover_the_shared_passages() -> None:
    """The default table registers the passages the skills share."""
    version_skills = (
        "version-start/SKILL.md",
        "version-implement/SKILL.md",
        "version-release/SKILL.md",
    )
    expected = {
        frozenset(("## 版の状態の見分け方", path) for path in version_skills),
        frozenset(("## 申し送りの扱い", path) for path in version_skills),
        frozenset(("## 非公開ファイルの扱い", path) for path in version_skills),
        frozenset(
            (None, path.replace("SKILL.md", "references/private-files.md"))
            for path in version_skills
        ),
        frozenset(
            (None, f"{skill}/references/audit.md")
            for skill in ("skill-sync", "register-external-skill")
        ),
        frozenset(
            (None, f"{skill}/references/contents.md")
            for skill in ("skill-sync", "register-external-skill")
        ),
        frozenset(
            ("### キャッシュの場所", f"{skill}/SKILL.md")
            for skill in ("plugin-update-check", "plugin-update-apply")
        ),
        frozenset(
            ("### OpenCode の版の見分け方", f"{skill}/SKILL.md")
            for skill in ("plugin-update-check", "plugin-update-apply")
        ),
    }
    registered = {
        frozenset((target.heading, target.path) for target in group.targets)
        for group in validate.SHARED_TEXT_GROUPS
    }
    assert expected <= registered
    names = [group.name for group in validate.SHARED_TEXT_GROUPS]
    assert len(set(names)) == len(names)


def test_v18_check_defaults_to_the_registered_groups(tmp_path: Path) -> None:
    """Called without a table, V18 checks :data:`validate.SHARED_TEXT_GROUPS`."""
    violations = validate.check_shared_text(tmp_path)
    expected_paths = {
        target.label for group in validate.SHARED_TEXT_GROUPS for target in group.targets
    }
    assert {v.path for v in violations} == expected_paths
    assert _check_ids(violations) == {"V18"}


def test_v18_is_off_in_validate_repository_by_default(tmp_path: Path) -> None:
    """Like the manifest checks, V18 is opt-in for library callers."""
    write_skill(tmp_path, name="alpha-skill")
    assert validate_repository(tmp_path, min_skills=1) == []


def test_v18_surfaces_through_validate_repository(tmp_path: Path) -> None:
    """With the flag on, V18 runs after the per-skill checks and before the manifests."""
    write_skill(tmp_path, name="alpha-skill", license_value="Apache-2.0")
    write_project_version(tmp_path)
    manifests.write_manifests(tmp_path)
    (tmp_path / manifests.INDEX_RELPATH).unlink()
    violations = validate_repository(
        tmp_path, min_skills=1, verify_manifests=True, verify_shared_text=True
    )
    checks = [violation.check for violation in violations]
    assert "V18" in checks
    assert checks.index("V06") < checks.index("V18")
    assert checks[-1] == "V13"
    assert max(i for i, check in enumerate(checks) if check == "V18") < checks.index("V13")


# --------------------------------------------------------------------------- #
# V19: no denylisted term in a skill's files other than SKILL.md
# --------------------------------------------------------------------------- #

V19_RELPATH = f"skills/{DEFAULT_NAME}/references/notes.md"


def _v19(violations: list[Violation]) -> list[tuple[str, int | None]]:
    """Return ``(path, line)`` for each V19 violation, in report order."""
    return [(v.path, v.line) for v in violations if v.check == "V19"]


def test_v19_clean_auxiliary_files_is_valid(tmp_path: Path) -> None:
    """Auxiliary files free of denylisted terms do not trigger V19."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={
            "references/notes.md": "# 補足\n\nCLAUDE.md と AGENTS.md を参照する。\n",
            "scripts/run.sh": "#!/bin/sh\necho ok\n",
        },
    )
    assert _v19(validate_skill(skill_dir, tmp_path)) == []


def test_v19_denylisted_term_in_auxiliary_file_is_violation(tmp_path: Path) -> None:
    """The report names the file and the line the term is on."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={"references/notes.md": "# 補足\n\ncode-implementer を呼ぶ。\n"},
    )
    violations = validate_skill(skill_dir, tmp_path)
    assert _v19(violations) == [(V19_RELPATH, 3)]
    message = next(v.message for v in violations if v.check == "V19")
    assert "code-implementer" in message


@pytest.mark.parametrize("extension", [".md", ".json", ".yaml", ".yml", ".txt", ".py", ".sh"])
def test_v19_every_scanned_extension_is_violation(tmp_path: Path, extension: str) -> None:
    """Every text extension in the scanned set is checked."""
    rel = f"scripts/data{extension}"
    skill_dir = write_skill(tmp_path, extra_files={rel: "/Users/example/project\n"})
    assert _v19(validate_skill(skill_dir, tmp_path)) == [(f"skills/{DEFAULT_NAME}/{rel}", 1)]


def test_v19_openai_yaml_is_scanned_is_violation(tmp_path: Path) -> None:
    """``agents/openai.yaml`` is an auxiliary file like any other."""
    yaml_text = _default_openai_yaml(DEFAULT_NAME) + "# Claude用の設定\n"
    skill_dir = write_skill(tmp_path, openai_yaml_content=yaml_text)
    violations = validate_skill(skill_dir, tmp_path)
    assert _v19(violations) == [(f"skills/{DEFAULT_NAME}/agents/openai.yaml", 5)]
    assert "V12" not in _check_ids(violations)


def test_v19_nested_folders_are_scanned_is_violation(tmp_path: Path) -> None:
    """Files in nested sub-folders are scanned too, including a nested ``SKILL.md``."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={
            "scripts/lib/helper.py": "# Explore を使う\n",
            "references/inner/SKILL.md": "test-runner\n",
        },
    )
    assert sorted(_v19(validate_skill(skill_dir, tmp_path))) == [
        (f"skills/{DEFAULT_NAME}/references/inner/SKILL.md", 1),
        (f"skills/{DEFAULT_NAME}/scripts/lib/helper.py", 1),
    ]


@pytest.mark.parametrize(
    "rel_path",
    ["references/page.html", "data/table.csv", "scripts/run", "references/notes.MD.bak"],
    ids=["html", "csv", "no-extension", "backup"],
)
def test_v19_unscanned_extension_is_ignored(tmp_path: Path, rel_path: str) -> None:
    """Files outside the scanned extensions are not read at all."""
    skill_dir = write_skill(tmp_path, extra_files={rel_path: "code-implementer\n"})
    assert _v19(validate_skill(skill_dir, tmp_path)) == []


def test_v19_skill_md_is_left_to_v11(tmp_path: Path) -> None:
    """The top-level ``SKILL.md`` is V11's job, so it is not reported twice."""
    skill_dir = write_skill(tmp_path, denylist_word="code-implementer を呼ぶ。")
    checks = _check_ids(validate_skill(skill_dir, tmp_path))
    assert "V11" in checks
    assert "V19" not in checks


def test_v19_external_dir_is_ignored(tmp_path: Path) -> None:
    """Fetched ``external/`` content is V17's concern, not V19's."""
    skill_dir = write_skill(tmp_path, extra_files={"external/ref-docs/a.md": "code-implementer\n"})
    checks = _check_ids(validate_skill(skill_dir, tmp_path))
    assert "V17" in checks
    assert "V19" not in checks


@pytest.mark.parametrize(
    "cache_dir", ["__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"]
)
def test_v19_cache_dirs_are_ignored(tmp_path: Path, cache_dir: str) -> None:
    """Local tool caches, which may record absolute paths, are not scanned."""
    skill_dir = write_skill(
        tmp_path, extra_files={f"scripts/{cache_dir}/state.json": '{"p": "/Users/x"}\n'}
    )
    assert _v19(validate_skill(skill_dir, tmp_path)) == []


def test_v19_non_utf8_file_is_ignored(tmp_path: Path) -> None:
    """A file that is not UTF-8 text is treated as binary and skipped."""
    skill_dir = write_skill(tmp_path)
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "blob.txt").write_bytes(b"\xff\xfe/Users/x\n")
    assert _v19(validate_skill(skill_dir, tmp_path)) == []


def test_v19_declared_harness_phrase_is_valid(tmp_path: Path) -> None:
    """The ``compatibility`` exemption of V11 applies to auxiliary files as well."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        extra_files={"references/notes.md": "OpenCode用の手順。\n"},
    )
    assert _v19(validate_skill(skill_dir, tmp_path)) == []


def test_v19_undeclared_harness_phrase_is_violation(tmp_path: Path) -> None:
    """The exemption stays per harness in auxiliary files."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        extra_files={"references/notes.md": "前置き。\nClaude用の手順。\n"},
    )
    assert _v19(validate_skill(skill_dir, tmp_path)) == [(V19_RELPATH, 2)]


def test_v19_harness_phrase_without_compatibility_is_violation(tmp_path: Path) -> None:
    """A skill declaring nothing exempts nothing in its auxiliary files."""
    skill_dir = write_skill(tmp_path, extra_files={"references/notes.md": "OpenCode用の手順。\n"})
    assert _v19(validate_skill(skill_dir, tmp_path)) == [(V19_RELPATH, 1)]


def test_v19_subagent_name_with_compatibility_is_violation(tmp_path: Path) -> None:
    """``compatibility`` never exempts a subagent proper name in auxiliary files."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="opencode",
        description=_harness_description("OpenCode"),
        extra_files={"references/notes.md": "doc-reader を呼ぶ。\n"},
    )
    assert _v19(validate_skill(skill_dir, tmp_path)) == [(V19_RELPATH, 1)]


def test_v19_each_term_is_reported_once_per_file_at_its_first_line(tmp_path: Path) -> None:
    """Like V11, one violation per term and file, at the first line it appears on."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={"references/notes.md": "a\ntest-runner\ntest-runner\n/home/x\n"},
    )
    violations = [v for v in validate_skill(skill_dir, tmp_path) if v.check == "V19"]
    assert sorted((v.line, v.message) for v in violations) == [
        (2, "Denylisted term 'test-runner' found."),
        (4, "Denylisted term '/home/' found."),
    ]


def test_v19_line_numbers_count_crlf_lines(tmp_path: Path) -> None:
    """CRLF line endings do not shift the reported line number."""
    skill_dir = write_skill(tmp_path)
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "notes.md").write_bytes(b"one\r\ntwo\r\nExplore\r\n")
    assert _v19(validate_skill(skill_dir, tmp_path)) == [(V19_RELPATH, 3)]


def test_v19_is_reported_before_v17(tmp_path: Path) -> None:
    """V19 runs among the per-skill checks, ahead of V17 which stays last."""
    skill_dir = write_skill(
        tmp_path,
        extra_files={"references/notes.md": "Explore\n", "external/ref-docs/a.md": "x"},
    )
    checks = [v.check for v in validate_skill(skill_dir, tmp_path)]
    assert checks == ["V19", "V17"]


# --------------------------------------------------------------------------- #
# Variants: discovery, and the per-skill checks applied to them
# --------------------------------------------------------------------------- #


def test_discover_variant_dirs_without_variants_is_empty(tmp_path: Path) -> None:
    """A repository without ``variants/`` has no variant."""
    write_skill(tmp_path)
    assert validate.discover_variant_dirs(tmp_path) == []


def test_discover_variant_dirs_orders_by_harness_then_name(tmp_path: Path) -> None:
    """The order is fixed by the folder names, not by when they were created."""
    for rel_path in ("codex/alpha", "antigravity/zeta", "antigravity/beta"):
        (tmp_path / "variants" / rel_path).mkdir(parents=True)
    found = [
        path.relative_to(tmp_path).as_posix() for path in validate.discover_variant_dirs(tmp_path)
    ]
    assert found == [
        "variants/antigravity/beta",
        "variants/antigravity/zeta",
        "variants/codex/alpha",
    ]


def test_discover_variant_dirs_ignores_files_and_keeps_hidden_folders(tmp_path: Path) -> None:
    """Loose files are skipped at both levels; hidden folders count, as in ``skills/``."""
    (tmp_path / "variants" / "antigravity" / ".hidden").mkdir(parents=True)
    (tmp_path / "variants" / "antigravity" / "index.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "variants" / "notes.md").write_text("x\n", encoding="utf-8")
    assert validate.discover_variant_dirs(tmp_path) == [
        tmp_path / "variants" / "antigravity" / ".hidden"
    ]


def test_variant_harnesses_maps_each_name_to_its_harnesses(tmp_path: Path) -> None:
    """Names come in order, each with the sorted harness folders that hold it."""
    for rel_path in ("codex/beta", "antigravity/beta", "codex/alpha"):
        (tmp_path / "variants" / rel_path).mkdir(parents=True)
    found = validate.variant_harnesses(tmp_path)
    assert list(found.items()) == [("alpha", ["codex"]), ("beta", ["antigravity", "codex"])]


def test_variant_harnesses_without_variants_is_empty(tmp_path: Path) -> None:
    """A repository without ``variants/`` maps nothing."""
    assert validate.variant_harnesses(tmp_path) == {}


@pytest.mark.parametrize(
    ("check", "overrides"),
    [
        ("V02", {"raw_content": "no frontmatter\n"}),
        ("V03", {"extra_frontmatter_lines": ["model: large"]}),
        ("V04", {"dir_name": "sample-skill", "name": "Sample_Skill"}),
        ("V05", {"quote_description": False}),
        ("V06", {"license_value": "Apache-2.0"}),
        ("V07", {"quote_version": False, "version": "1.0"}),
        ("V08", {"extra_body_lines": ["x"] * (MAX_BODY_LINES + 1)}),
        ("V09", {"marker_version": "9.9.9"}),
        ("V10", {"declare_usage": False}),
        ("V11", {"denylist_word": "Codex用の手順"}),
        ("V15", {"compatibility": "antigravity, antigravity"}),
        ("V16", {"description": DEFAULT_DESCRIPTION}),
    ],
    ids=["V02", "V03", "V04", "V05", "V06", "V07", "V08", "V09", "V10", "V11", "V15", "V16"],
)
def test_variant_gets_the_per_skill_checks(
    tmp_path: Path, check: str, overrides: dict[str, Any]
) -> None:
    """Breaking a variant is reported under its path from the repository root."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path, **overrides)
    violations = validate_repository(tmp_path)
    found = {(v.check, v.path) for v in violations}
    assert (check, "variants/antigravity/sample-skill/SKILL.md") in found


def test_v01_variant_without_skill_md_is_a_single_violation(tmp_path: Path) -> None:
    """A stray folder is one fault: V21 does not add that ``skills/`` lacks the name."""
    write_skill(tmp_path)
    (tmp_path / "variants" / "antigravity" / "stray").mkdir(parents=True)
    violations = validate_repository(tmp_path)
    assert [(v.check, v.path) for v in violations] == [
        ("V01", "variants/antigravity/stray/SKILL.md")
    ]


def test_v17_and_v19_cover_the_other_files_of_a_variant(tmp_path: Path) -> None:
    """The auxiliary files and ``external/`` of a variant are inspected too."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(
        tmp_path,
        extra_files={"references/a.md": "Claude用\nAntigravity用\n", "external/x.md": "x\n"},
    )
    violations = validate_repository(tmp_path)
    assert [(v.check, v.path, v.line) for v in violations] == [
        ("V19", "variants/antigravity/sample-skill/references/a.md", 1),
        ("V17", "variants/antigravity/sample-skill/external", None),
    ]


def test_v12_variant_for_codex_without_openai_yaml_is_violation(tmp_path: Path) -> None:
    """A Codex variant is a Codex skill, so it needs the Codex metadata."""
    variant_dir = write_variant(tmp_path, "codex")
    violations = validate_skill(variant_dir, tmp_path)
    assert [(v.check, v.path) for v in violations] == [
        ("V12", "variants/codex/sample-skill/agents/openai.yaml")
    ]


def test_v12_variant_for_another_harness_without_openai_yaml_is_valid(tmp_path: Path) -> None:
    """Codex never reads a variant for another harness, so the file is not required."""
    variant_dir = write_variant(tmp_path)
    assert validate_skill(variant_dir, tmp_path) == []


def test_v12_malformed_openai_yaml_in_any_variant_is_violation(tmp_path: Path) -> None:
    """A file that is there still has to be usable."""
    variant_dir = write_variant(tmp_path, write_openai_yaml=True, openai_yaml_content="other: 1\n")
    assert [v.check for v in validate_skill(variant_dir, tmp_path)] == ["V12"]


def test_v16_common_skill_with_a_variant_needs_no_preamble(tmp_path: Path) -> None:
    """Serving several harnesses is not "only for" them, so the preamble is not asked for."""
    skill_dir = write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path)
    assert validate_skill(skill_dir, tmp_path) == []


def test_v16_variant_of_another_skill_exempts_nothing(tmp_path: Path) -> None:
    """Only a variant of the same name lifts the preamble."""
    skill_dir = write_skill(tmp_path, name="other-skill", compatibility=ALL_BUT_ANTIGRAVITY)
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path)
    assert [v.check for v in validate_skill(skill_dir, tmp_path)] == ["V16"]
    assert [(v.check, v.path) for v in validate_repository(tmp_path)] == [
        ("V16", "skills/other-skill/SKILL.md")
    ]


# --------------------------------------------------------------------------- #
# V21: exactly one skill of a given name serves each harness
# --------------------------------------------------------------------------- #


def _v21(tmp_path: Path) -> list[tuple[str, str]]:
    """Return the path and message of every violation, all of which must be V21."""
    violations = validate_repository(tmp_path)
    assert {v.check for v in violations} <= {"V21"}, violations
    return [(v.path, v.message) for v in violations]


COMMON_PATH = "skills/sample-skill/SKILL.md"
VARIANT_PATH = "variants/antigravity/sample-skill/SKILL.md"


def test_v21_without_variants_is_valid(tmp_path: Path) -> None:
    """Without ``variants/`` there is nothing to compare, restricted skills included."""
    write_skill(tmp_path, compatibility="opencode", description=_harness_description("OpenCode"))
    assert validate.check_variants(tmp_path) == []


def test_v21_common_skill_and_variant_covering_every_harness_is_valid(tmp_path: Path) -> None:
    """The common skill and its variant share out the harnesses without overlap."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path)
    assert validate.check_variants(tmp_path) == []
    assert validate_repository(tmp_path, min_variants=1) == []


def test_v21_two_variants_covering_every_harness_is_valid(tmp_path: Path) -> None:
    """Any number of variants may take harnesses away from the common skill."""
    write_skill(tmp_path, compatibility="claude-code, opencode")
    write_variant(tmp_path)
    write_variant(tmp_path, "codex", write_openai_yaml=True)
    assert validate.check_variants(tmp_path) == []
    assert validate_repository(tmp_path, min_variants=2) == []


def test_v21_unknown_harness_folder_is_a_single_violation(tmp_path: Path) -> None:
    """A misspelt folder is reported once, not again as a harness nobody serves."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path).parent.rename(tmp_path / "variants" / "antigravty")
    ((path, message),) = _v21(tmp_path)
    assert path == "variants/antigravty"
    assert "'antigravty'" in message
    assert "'antigravity'" in message


def test_v21_empty_unknown_harness_folder_is_violation(tmp_path: Path) -> None:
    """The folder name is judged even when the folder holds no variant."""
    write_skill(tmp_path)
    (tmp_path / "variants" / "misc").mkdir(parents=True)
    assert [path for path, _ in _v21(tmp_path)] == ["variants/misc"]


@pytest.mark.parametrize(
    ("declared", "display_names"),
    [
        (None, ()),
        ("codex", ("Codex",)),
        ("antigravity, codex", ("Antigravity", "Codex")),
    ],
    ids=["undeclared", "another-harness", "one-too-many"],
)
def test_v21_variant_declaring_other_than_its_folder_is_a_single_violation(
    tmp_path: Path, declared: str | None, display_names: tuple[str, ...]
) -> None:
    """A variant must declare exactly the harness of the folder it sits in."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(
        tmp_path,
        compatibility=declared,
        description=_harness_description(*display_names) if display_names else DEFAULT_DESCRIPTION,
    )
    ((path, message),) = _v21(tmp_path)
    assert path == VARIANT_PATH
    assert "exactly 'antigravity'" in message


def test_v21_variant_in_the_wrong_folder_is_a_single_violation(tmp_path: Path) -> None:
    """Neither the overlap nor the gap that the misplacement causes is reported on top."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(
        tmp_path,
        "codex",
        compatibility="antigravity",
        description=_harness_description("Antigravity"),
        write_openai_yaml=True,
    )
    ((path, message),) = _v21(tmp_path)
    assert path == "variants/codex/sample-skill/SKILL.md"
    assert "exactly 'codex'" in message


def test_v21_variant_without_a_common_skill_is_a_single_violation(tmp_path: Path) -> None:
    """Two variants lacking the same common skill have one cause between them."""
    write_skill(tmp_path, name="other-skill")
    write_variant(tmp_path)
    write_variant(tmp_path, "codex", write_openai_yaml=True)
    ((path, message),) = _v21(tmp_path)
    assert path == VARIANT_PATH
    assert "'skills/sample-skill'" in message


def test_v21_misnamed_variant_is_left_to_v04(tmp_path: Path) -> None:
    """A folder whose name is wrong is not also reported as lacking a common skill."""
    write_skill(tmp_path, name="other-skill")
    write_variant(tmp_path, dir_name="sampel-skill")
    violations = validate_repository(tmp_path)
    assert [(v.check, v.path) for v in violations] == [
        ("V04", "variants/antigravity/sampel-skill/SKILL.md")
    ]


def test_v21_common_skill_without_compatibility_is_a_single_violation(tmp_path: Path) -> None:
    """An undeclared common skill claims every harness, the variant's included."""
    write_skill(tmp_path)
    write_variant(tmp_path)
    ((path, message),) = _v21(tmp_path)
    assert path == COMMON_PATH
    assert "declares no 'compatibility'" in message
    assert "'antigravity'" in message


def test_v21_common_skill_naming_the_variant_harness_is_a_single_violation(
    tmp_path: Path,
) -> None:
    """Two skills of one name for the same harness leave the choice to chance."""
    write_skill(tmp_path, compatibility=f"{ALL_BUT_ANTIGRAVITY}, antigravity")
    write_variant(tmp_path)
    (violation,) = validate_repository(tmp_path)
    assert (violation.check, violation.path, violation.line) == ("V21", COMMON_PATH, 5)
    assert "['antigravity']" in violation.message


def test_v21_harness_served_by_nobody_is_a_single_violation(tmp_path: Path) -> None:
    """Every uncovered harness is listed in one report on the common skill."""
    write_skill(tmp_path, compatibility="claude-code")
    write_variant(tmp_path)
    (violation,) = validate_repository(tmp_path)
    assert (violation.check, violation.path, violation.line) == ("V21", COMMON_PATH, 5)
    assert "['codex', 'opencode']" in violation.message


def test_v21_messages_tell_the_faults_apart(tmp_path: Path) -> None:
    """Independent faults in several skills are all reported, each in its own words."""
    write_skill(tmp_path, name="a-undeclared")
    write_variant(tmp_path, name="a-undeclared")
    write_skill(tmp_path, name="b-gap", compatibility="claude-code, codex")
    write_variant(tmp_path, name="b-gap")
    write_skill(tmp_path, name="c-overlap", compatibility=", ".join(validate.KNOWN_HARNESSES))
    write_variant(tmp_path, name="c-overlap")
    write_skill(tmp_path, name="d-mismatch", compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(
        tmp_path,
        name="d-mismatch",
        compatibility=None,
        description=DEFAULT_DESCRIPTION,
    )
    write_variant(tmp_path, name="e-alone")
    (tmp_path / "variants" / "misc").mkdir()
    found = _v21(tmp_path)
    assert [path for path, _ in found] == [
        "variants/misc",
        "skills/a-undeclared/SKILL.md",
        "skills/b-gap/SKILL.md",
        "skills/c-overlap/SKILL.md",
        "variants/antigravity/d-mismatch/SKILL.md",
        "variants/antigravity/e-alone/SKILL.md",
    ]
    assert len({message for _, message in found}) == 6


@pytest.mark.parametrize("broken_side", ["common", "variant"])
def test_v21_malformed_compatibility_is_left_to_v15(tmp_path: Path, broken_side: str) -> None:
    """A declaration V15 rejects is not reported a second time as V21."""
    malformed = "antigravity, unknown-harness"
    write_skill(
        tmp_path, compatibility=malformed if broken_side == "common" else ALL_BUT_ANTIGRAVITY
    )
    write_variant(tmp_path, compatibility=malformed if broken_side == "variant" else "antigravity")
    violations = validate_repository(tmp_path)
    expected_path = COMMON_PATH if broken_side == "common" else VARIANT_PATH
    assert [(v.check, v.path) for v in violations] == [("V15", expected_path)]


@pytest.mark.parametrize("broken_side", ["common", "variant"])
def test_v21_unparseable_skill_is_left_to_v02(tmp_path: Path, broken_side: str) -> None:
    """A ``SKILL.md`` that cannot be read declares nothing V21 could judge."""
    broken = {"raw_content": "no frontmatter\n"}
    write_skill(
        tmp_path,
        compatibility=ALL_BUT_ANTIGRAVITY,
        **(broken if broken_side == "common" else {}),
    )
    write_variant(tmp_path, **(broken if broken_side == "variant" else {}))
    violations = validate_repository(tmp_path)
    expected_path = COMMON_PATH if broken_side == "common" else VARIANT_PATH
    assert [(v.check, v.path) for v in violations] == [("V02", expected_path)]


# --------------------------------------------------------------------------- #
# V18: targets under variants/
# --------------------------------------------------------------------------- #


def test_v18_variant_target_is_read_from_the_repository_root(tmp_path: Path) -> None:
    """A path starting with ``variants/`` is not looked up below ``skills/``."""
    _write_skills_file(tmp_path, "a/references/x.md", "# 表題\n")
    _write_skills_file(tmp_path, "../variants/antigravity/a/references/x.md", "# 表題\n")
    groups = _files_group("a/references/x.md", "variants/antigravity/a/references/x.md")
    assert _shared_text_violations(tmp_path, groups) == []


def test_v18_differing_variant_target_is_reported_by_its_own_path(tmp_path: Path) -> None:
    """The label is the path from the repository root, for a missing file as well."""
    _write_skills_file(tmp_path, "a/references/x.md", "# 表題\n")
    _write_skills_file(tmp_path, "../variants/codex/a/references/x.md", "# 別の表題\n")
    groups = _files_group(
        "a/references/x.md",
        "variants/antigravity/a/references/x.md",
        "variants/codex/a/references/x.md",
    )
    violations = _shared_text_violations(tmp_path, groups)
    assert [(v.path, v.line) for v in violations] == [
        ("variants/antigravity/a/references/x.md", None),
        ("variants/codex/a/references/x.md", 1),
    ]


def test_v18_skill_whose_name_starts_like_the_variants_folder_stays_under_skills() -> None:
    """Only the whole path part ``variants`` selects the other root."""
    assert validate.SharedTextTarget("variants-tool/SKILL.md").label == (
        "skills/variants-tool/SKILL.md"
    )
    assert validate.SharedTextTarget("variants/codex/a/SKILL.md").label == (
        "variants/codex/a/SKILL.md"
    )


# --------------------------------------------------------------------------- #
# V00: the repository holds at least the expected number of skills
# --------------------------------------------------------------------------- #


def test_v00_repository_with_enough_skills_is_valid(tmp_path: Path) -> None:
    """A repository holding at least ``min_skills`` compliant skills is clean."""
    write_skill(tmp_path, name="alpha-skill")
    write_skill(tmp_path, name="beta-skill")
    violations = validate_repository(tmp_path, min_skills=2)
    assert violations == []


def test_v00_too_few_skills_is_violation(tmp_path: Path) -> None:
    """Fewer skill folders than ``min_skills`` is reported as V00."""
    write_skill(tmp_path, name="alpha-skill")
    violations = validate_repository(tmp_path, min_skills=2)
    assert "V00" in _check_ids(violations)


def test_v00_missing_skills_directory_is_violation(tmp_path: Path) -> None:
    """A repository without a ``skills/`` directory at all is reported as V00."""
    violations = validate_repository(tmp_path, min_skills=1)
    assert "V00" in _check_ids(violations)


def test_v00_too_few_variants_is_violation(tmp_path: Path) -> None:
    """Fewer variants than ``min_variants`` is reported against ``variants``."""
    write_skill(tmp_path)
    violations = validate_repository(tmp_path, min_variants=1)
    assert [(v.check, v.path) for v in violations] == [("V00", "variants")]
    assert "at least 1" in violations[0].message


def test_v00_variants_do_not_count_as_skills(tmp_path: Path) -> None:
    """``min_skills`` keeps counting ``skills/`` alone."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path)
    violations = validate_repository(tmp_path, min_skills=2, min_variants=1)
    assert [(v.check, v.path) for v in violations] == [("V00", "skills")]


def test_main_min_variants_reaches_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command-line option turns a missing variant into a V00 failure."""
    build_manifest_repo(tmp_path)
    monkeypatch.setattr(validate, "__file__", str(tmp_path / "tools" / "validate.py"))
    # The registered groups name files of the real repository.
    monkeypatch.setattr(validate, "check_shared_text", lambda repo_root: [])

    assert validate.main([]) == 0
    capsys.readouterr()
    assert validate.main(["--min-variants", "1"]) == 1
    assert capsys.readouterr().out.startswith("variants:-: V00: ")


def test_validate_repository_reports_violations_from_every_skill(tmp_path: Path) -> None:
    """Per-skill violations from more than one skill are all collected."""
    write_skill(tmp_path, name="alpha-skill", license_value="Apache-2.0")
    write_skill(tmp_path, name="beta-skill", declare_usage=False)
    violations = validate_repository(tmp_path, min_skills=2)
    paths = {violation.path for violation in violations}
    assert any("alpha-skill" in path for path in paths)
    assert any("beta-skill" in path for path in paths)


def test_validate_repository_ignores_loose_files_in_skills_dir(tmp_path: Path) -> None:
    """A stray file such as a generated manifest is not treated as a skill."""
    write_skill(tmp_path, name="alpha-skill")
    (tmp_path / "skills" / "index.json").write_text("{}\n", encoding="utf-8")
    violations = validate_repository(tmp_path, min_skills=1)
    assert violations == []


# --------------------------------------------------------------------------- #
# Manifest helpers (V13/V14)
# --------------------------------------------------------------------------- #


def write_project_version(repo_root: Path, version: str = DEFAULT_PROJECT_VERSION) -> None:
    """Write the top-level ``VERSION`` file that the manifests are built from."""
    (repo_root / "VERSION").write_text(f"{version}\n", encoding="utf-8")


def build_manifest_repo(
    tmp_path: Path,
    *,
    project_version: str = DEFAULT_PROJECT_VERSION,
    skill_names: Sequence[str] = ("alpha-skill",),
) -> Path:
    """Materialise a synthetic repository whose manifests are freshly generated.

    The result is what a correctly maintained checkout looks like: compliant
    skills, a ``VERSION`` file and the two manifests exactly as the generator
    writes them. Tests then break one aspect of it.

    Args:
        tmp_path: Pytest's per-test temporary directory, used as the repository
            root so that no test touches a real checkout.
        project_version: Content of the ``VERSION`` file.
        skill_names: Names of the skill folders to create.

    Returns:
        The repository root (``tmp_path``), for readability at the call site.
    """
    for skill_name in skill_names:
        write_skill(tmp_path, name=skill_name)
    write_project_version(tmp_path, project_version)
    manifests.write_manifests(tmp_path)
    return tmp_path


def read_marketplace(repo_root: Path) -> dict[str, Any]:
    """Return the committed marketplace manifest as a Python mapping."""
    text = (repo_root / manifests.MARKETPLACE_RELPATH).read_text(encoding="utf-8")
    return json.loads(text)


def write_marketplace(repo_root: Path, document: Any) -> None:
    """Overwrite the committed marketplace manifest with ``document``."""
    path = repo_root / manifests.MARKETPLACE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# V13: skills/index.json matches the generator's output
# --------------------------------------------------------------------------- #


def test_v13_freshly_generated_manifests_are_valid(tmp_path: Path) -> None:
    """A repository whose manifests were just generated reports no violation."""
    build_manifest_repo(tmp_path, skill_names=("alpha-skill", "beta-skill"))
    violations = validate_repository(tmp_path, min_skills=2, verify_manifests=True)
    assert violations == []


def test_v13_edited_index_json_is_violation(tmp_path: Path) -> None:
    """A hand-edited ``skills/index.json`` is reported as V13."""
    build_manifest_repo(tmp_path)
    index_path = tmp_path / manifests.INDEX_RELPATH
    index_path.write_text('{"skills": []}\n', encoding="utf-8")
    violations = validate_repository(tmp_path, min_skills=1, verify_manifests=True)
    assert "V13" in _check_ids(violations)


def test_v13_index_json_whitespace_only_change_is_violation(tmp_path: Path) -> None:
    """Byte comparison catches a reformatting that leaves the JSON equivalent."""
    build_manifest_repo(tmp_path)
    index_path = tmp_path / manifests.INDEX_RELPATH
    document = json.loads(index_path.read_text(encoding="utf-8"))
    index_path.write_text(json.dumps(document, indent=4) + "\n", encoding="utf-8")
    violations = check_manifest_drift(tmp_path)
    assert [violation.check for violation in violations] == ["V13"]


def test_v13_missing_index_json_is_violation(tmp_path: Path) -> None:
    """A repository with no ``skills/index.json`` at all is reported as V13."""
    build_manifest_repo(tmp_path)
    (tmp_path / manifests.INDEX_RELPATH).unlink()
    violations = validate_repository(tmp_path, min_skills=1, verify_manifests=True)
    assert "V13" in _check_ids(violations)


def test_v13_reports_the_manifest_relative_path(tmp_path: Path) -> None:
    """The reported path is the manifest's own repository-relative path."""
    build_manifest_repo(tmp_path)
    (tmp_path / manifests.INDEX_RELPATH).unlink()
    violations = check_manifest_drift(tmp_path)
    assert [violation.path for violation in violations] == [str(manifests.INDEX_RELPATH)]
    assert violations[0].line is None


def test_v13_ungeneratable_manifests_are_a_single_violation(tmp_path: Path) -> None:
    """When generation itself fails, one V13 violation carries the reason."""
    build_manifest_repo(tmp_path)
    (tmp_path / "VERSION").unlink()
    violations = check_manifest_drift(tmp_path)
    assert [violation.check for violation in violations] == ["V13"]
    assert "VERSION" in violations[0].message


def test_v13_ungeneratable_manifests_surface_through_validate_repository(tmp_path: Path) -> None:
    """The generation failure also reaches the repository-level entry point."""
    build_manifest_repo(tmp_path)
    (tmp_path / "VERSION").unlink()
    violations = validate_repository(tmp_path, min_skills=1, verify_manifests=True)
    assert "V13" in _check_ids(violations)


def _build_variant_manifest_repo(tmp_path: Path) -> Path:
    """Materialise a skill with an Antigravity variant and fresh manifests."""
    write_skill(tmp_path, compatibility=ALL_BUT_ANTIGRAVITY)
    write_variant(tmp_path)
    write_project_version(tmp_path)
    manifests.write_manifests(tmp_path)
    return tmp_path / "variants" / "antigravity" / "index.json"


def test_v13_freshly_generated_variant_index_is_valid(tmp_path: Path) -> None:
    """Generating the manifests covers the variant index too."""
    index_path = _build_variant_manifest_repo(tmp_path)
    assert index_path.is_file()
    assert validate_repository(tmp_path, min_variants=1, verify_manifests=True) == []


@pytest.mark.parametrize("damage", ["edited", "missing"])
def test_v13_variant_index_out_of_date_is_violation(tmp_path: Path, damage: str) -> None:
    """A hand-edited or missing variant index is V13, like ``skills/index.json``."""
    index_path = _build_variant_manifest_repo(tmp_path)
    if damage == "edited":
        index_path.write_text('{"skills": []}\n', encoding="utf-8")
    else:
        index_path.unlink()
    violations = validate_repository(tmp_path, verify_manifests=True)
    assert [(v.check, v.path) for v in violations] == [("V13", "variants/antigravity/index.json")]


def test_v13_variant_index_without_variants_is_violation(tmp_path: Path) -> None:
    """An index left behind by a removed variant would still be served."""
    build_manifest_repo(tmp_path)
    index_path = tmp_path / "variants" / "antigravity" / "index.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text('{\n  "skills": []\n}\n', encoding="utf-8")
    violations = validate_repository(tmp_path, verify_manifests=True)
    assert [(v.check, v.path) for v in violations] == [("V13", "variants/antigravity/index.json")]


def test_v13_misspelt_harness_folder_is_left_to_v21(tmp_path: Path) -> None:
    """The index inside a misspelt folder is not a second fault."""
    index_path = _build_variant_manifest_repo(tmp_path)
    index_path.parent.rename(tmp_path / "variants" / "antigravty")
    violations = validate_repository(tmp_path, verify_manifests=True)
    assert [(v.check, v.path) for v in violations] == [("V21", "variants/antigravty")]


# --------------------------------------------------------------------------- #
# V14: .claude-plugin/marketplace.json matches and keeps its shape
# --------------------------------------------------------------------------- #


def test_v14_generated_marketplace_is_valid(tmp_path: Path) -> None:
    """The generated marketplace manifest passes the structural checks."""
    build_manifest_repo(tmp_path)
    assert check_marketplace_shape(tmp_path) == []


def test_v14_edited_marketplace_json_is_violation(tmp_path: Path) -> None:
    """A hand-edited ``.claude-plugin/marketplace.json`` is reported as V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["description"] = "hand written"
    write_marketplace(tmp_path, document)
    violations = validate_repository(tmp_path, min_skills=1, verify_manifests=True)
    assert "V14" in _check_ids(violations)


def test_v14_missing_marketplace_json_is_violation(tmp_path: Path) -> None:
    """A missing marketplace manifest is reported as V14 by the shape check too."""
    build_manifest_repo(tmp_path)
    (tmp_path / manifests.MARKETPLACE_RELPATH).unlink()
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_malformed_marketplace_json_is_violation(tmp_path: Path) -> None:
    """A marketplace manifest that is not valid JSON is reported as V14."""
    build_manifest_repo(tmp_path)
    (tmp_path / manifests.MARKETPLACE_RELPATH).write_text("{not json", encoding="utf-8")
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_plugin_json_present_is_violation(tmp_path: Path) -> None:
    """A committed ``.claude-plugin/plugin.json`` is reported as V14."""
    build_manifest_repo(tmp_path)
    plugin_json_path = tmp_path / manifests.PLUGIN_JSON_RELPATH
    plugin_json_path.write_text('{"name": "agent-skills"}\n', encoding="utf-8")
    violations = validate_repository(tmp_path, min_skills=1, verify_manifests=True)
    assert "V14" in _check_ids(violations)


def test_v14_owner_as_string_is_violation(tmp_path: Path) -> None:
    """A string ``owner`` parses as JSON but breaks the schema, so it is V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["owner"] = manifests.MARKETPLACE_OWNER
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_owner_without_name_is_violation(tmp_path: Path) -> None:
    """An ``owner`` mapping lacking the mandatory ``name`` key is V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["owner"] = {"url": "https://example.invalid"}
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_two_plugin_entries_is_violation(tmp_path: Path) -> None:
    """More than one plugin entry is V14: this repository ships exactly one."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"] = [document["plugins"][0], dict(document["plugins"][0])]
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_plugins_not_a_list_is_violation(tmp_path: Path) -> None:
    """A ``plugins`` value that is not a list is V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"] = {"name": "agent-skills"}
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_unexpected_plugin_source_is_violation(tmp_path: Path) -> None:
    """A ``source`` other than the marketplace root is V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"][0]["source"] = "./plugins/agent-skills"
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_plugin_skills_key_is_violation(tmp_path: Path) -> None:
    """A ``skills`` key replaces Claude Code's default scan, so it is V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"][0]["skills"] = ["./skills/alpha-skill"]
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]
    assert "skills" in violations[0].message


def test_v14_plugin_skills_key_surfaces_through_validate_repository(tmp_path: Path) -> None:
    """The most important structural check also reaches the entry point."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"][0]["skills"] = ["./skills/alpha-skill"]
    write_marketplace(tmp_path, document)
    violations = validate_repository(tmp_path, min_skills=1, verify_manifests=True)
    assert "V14" in _check_ids(violations)


def test_v14_plugin_version_mismatch_is_violation(tmp_path: Path) -> None:
    """A plugin ``version`` disagreeing with ``VERSION`` is V14."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"][0]["version"] = "9.9.9"
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


def test_v14_shape_check_survives_an_empty_plugins_list(tmp_path: Path) -> None:
    """An empty ``plugins`` list is reported rather than raising IndexError."""
    build_manifest_repo(tmp_path)
    document = read_marketplace(tmp_path)
    document["plugins"] = []
    write_marketplace(tmp_path, document)
    violations = check_marketplace_shape(tmp_path)
    assert [violation.check for violation in violations] == ["V14"]


# --------------------------------------------------------------------------- #
# validate_repository wiring for the manifest checks
# --------------------------------------------------------------------------- #


def test_validate_repository_skips_manifest_checks_by_default(tmp_path: Path) -> None:
    """Regression guard: a repository with no manifests at all stays clean.

    Every pre-existing test builds a synthetic repository that has neither a
    ``VERSION`` file nor a manifest, so the manifest checks must stay opt-in.
    """
    write_skill(tmp_path, name="alpha-skill")
    assert validate_repository(tmp_path, min_skills=1) == []


def test_validate_repository_reports_manifest_violations_last(tmp_path: Path) -> None:
    """Manifest violations are appended after V00 and the per-skill ones."""
    write_skill(tmp_path, name="alpha-skill", license_value="Apache-2.0")
    write_project_version(tmp_path)
    manifests.write_manifests(tmp_path)
    (tmp_path / manifests.INDEX_RELPATH).unlink()
    violations = validate_repository(tmp_path, min_skills=2, verify_manifests=True)
    checks = [violation.check for violation in violations]
    assert checks[0] == "V00"
    assert checks[-1] == "V13"
    assert checks.index("V06") < checks.index("V13")


# --------------------------------------------------------------------------- #
# V20: files fit in one Antigravity read
# --------------------------------------------------------------------------- #


def _v20(violations: Sequence[Violation]) -> list[str]:
    """Return the paths of the V20 violations, in report order."""
    return [violation.path for violation in violations if violation.check == "V20"]


def _pad_to(path: Path, size: int) -> None:
    """Append ASCII to the file until it is exactly ``size`` bytes long."""
    missing = size - path.stat().st_size
    assert missing >= 0
    with path.open("ab") as file:
        file.write(b"x" * missing)


@pytest.mark.parametrize(("extra", "expected"), [(0, []), (1, [f"skills/{DEFAULT_NAME}/SKILL.md"])])
def test_v20_skill_md_byte_limit_is_inclusive(
    tmp_path: Path, extra: int, expected: list[str]
) -> None:
    """Exactly 46,080 bytes still fit; one more does not."""
    skill_dir = write_skill(tmp_path)
    _pad_to(skill_dir / "SKILL.md", 46_080 + extra)
    assert _v20(validate_skill(skill_dir, tmp_path)) == expected


def test_v20_counts_bytes_not_characters(tmp_path: Path) -> None:
    """Japanese text takes three bytes a character, and bytes are what is capped."""
    skill_dir = write_skill(tmp_path, extra_files={"references/a.md": "あ" * 16_000})
    assert _v20(validate_skill(skill_dir, tmp_path)) == [f"skills/{DEFAULT_NAME}/references/a.md"]


@pytest.mark.parametrize(("lines", "is_reported"), [(800, False), (801, True)])
def test_v20_reference_line_limit_is_inclusive(
    tmp_path: Path, lines: int, is_reported: bool
) -> None:
    """The line limit holds for small files too, nested ones included."""
    skill_dir = write_skill(tmp_path, extra_files={"references/deep/a.md": "x\n" * lines})
    reported = _v20(validate_skill(skill_dir, tmp_path))
    assert reported == ([f"skills/{DEFAULT_NAME}/references/deep/a.md"] if is_reported else [])


def test_v20_other_folders_are_not_checked(tmp_path: Path) -> None:
    """A script is run, not read as instructions."""
    skill_dir = write_skill(tmp_path, extra_files={"scripts/a.py": "x = 1\n" * 900})
    assert _v20(validate_skill(skill_dir, tmp_path)) == []


@pytest.mark.parametrize(
    ("compatibility", "is_checked"),
    [("claude-code, codex, opencode", False), ("codex, antigravity", True)],
)
def test_v20_follows_the_declared_harnesses(
    tmp_path: Path, compatibility: str, is_checked: bool
) -> None:
    """Only a skill that Antigravity can load has to respect its limits."""
    skill_dir = write_skill(
        tmp_path, compatibility=compatibility, extra_files={"references/a.md": "x" * 46_081}
    )
    assert bool(_v20(validate_skill(skill_dir, tmp_path))) is is_checked


def test_v20_applies_to_variants(tmp_path: Path) -> None:
    """A variant for Antigravity is checked like a skill."""
    skill_dir = write_skill(
        tmp_path,
        compatibility="antigravity",
        parent="variants/antigravity",
        extra_files={"references/a.md": "x" * 46_081},
    )
    expected = [f"variants/antigravity/{DEFAULT_NAME}/references/a.md"]
    assert _v20(validate_skill(skill_dir, tmp_path)) == expected
