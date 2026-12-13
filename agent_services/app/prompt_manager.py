import re
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import yaml

from .text import is_visible_text

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


@dataclass(frozen=True)
class Prompt:
    system: str = field(repr=False)
    versions: tuple[tuple[str, int], ...]
    required: tuple[str, ...]

    def bind(self, values: dict[str, object]) -> tuple[str, ...]:
        dialogue = values.get("dialogue")
        if (
            values.keys() != set(self.required)
            or not isinstance(dialogue, list)
            or not dialogue
            or not all(is_visible_text(line) for line in dialogue)
        ):
            raise ValueError(f"{self.versions[-1][0]}: invalid dialogue")
        return tuple(dialogue)


class _RegistryLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value) or not all(isinstance(k, str) for k in mapping):
            raise ValueError("registry.yaml: duplicate or non-string key")
        return mapping


def _read(root: Path, relative: str, key: str) -> str:
    # Only the fixed registry name or a path derived from validated identifiers.
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"{key}: symlink not allowed")
    try:
        if not path.is_file():
            raise ValueError(f"{key}: missing file")
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise ValueError(f"{key}: unreadable file") from None


def _read_registry(root: Path) -> dict:
    if root.is_symlink():
        raise ValueError("registry.yaml: symlink root not allowed")
    text = _read(root, "registry.yaml", "registry.yaml")
    try:
        entries = yaml.load(text, Loader=_RegistryLoader)
    except yaml.YAMLError:
        raise ValueError("registry.yaml: cannot load registry") from None
    if not isinstance(entries, dict) or not entries:
        raise ValueError("registry.yaml: expected nonempty mapping")
    for key in entries:
        parts = key.split(".")
        if "archive" in parts or not all(re.fullmatch(r"[a-z][a-z0-9_]*", p) for p in parts):
            raise ValueError("registry.yaml: forbidden fragment name")
    return entries


def _read_fragment(root: Path, key: str, spec: dict) -> str:
    version = spec.get("version")
    path = spec.get("path")
    if type(version) is not int or version < 1:
        raise ValueError(f"{key}: invalid version")
    expected = f"{key.replace('.', '/')}/promt_v{version}.md"
    if path != expected:
        raise ValueError(f"{key}: path/version mismatch")
    text = _read(root, expected, key)
    required = spec.get("required", [])
    if required not in ([], ["dialogue"]):
        raise ValueError(f"{key}: unsupported variables")
    # A data slot is not interpolation: only the instruction lines go to system.
    lines = text.splitlines()
    if required:
        if lines.count("{{dialogue}}") != 1:
            raise ValueError(f"{key}: expected one dialogue slot")
        lines.remove("{{dialogue}}")
    system = "\n".join(lines).strip()
    if not is_visible_text(system) or any(token in system for token in ("{{", "}}", "{%", "%}")):
        raise ValueError(f"{key}: empty instructions or invalid template")
    return system


def load_prompts(root: Path) -> dict[str, Prompt]:
    entries = _read_registry(root)
    dependencies = {}
    for key, spec in entries.items():
        if not isinstance(spec, dict) or spec.keys() - {"include", "required", "path", "version"}:
            raise ValueError(f"{key}: invalid registry entry")
        names = spec.get("include", [])
        if not isinstance(names, list) or not all(
            isinstance(n, str) and n in entries for n in names
        ):
            raise ValueError(f"{key}: invalid include")
        dependencies[key] = names
    try:
        order = list(TopologicalSorter(dependencies).static_order())
    except CycleError as exc:
        raise ValueError(f"include cycle: {' -> '.join(exc.args[1])}") from None

    prompts: dict[str, Prompt] = {}
    for key in order:
        spec = entries[key]
        parts = [prompts[name] for name in dependencies[key]]
        for part in parts:
            if part.required:
                raise ValueError(f"{key}: cannot include data slot from {part.versions[-1][0]}")
        system = _read_fragment(root, key, spec)
        versions = [item for part in parts for item in part.versions]
        if len(set(versions)) != len(versions):
            raise ValueError(f"{key}: duplicate include")
        prompts[key] = Prompt(
            "\n\n".join([part.system for part in parts] + [system]),
            (*versions, (key, spec["version"])),
            tuple(spec.get("required", [])),
        )
    return prompts
