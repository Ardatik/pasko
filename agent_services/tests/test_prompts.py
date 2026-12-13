import shutil
from pathlib import Path

import pytest
import yaml

from app.providers import FakeProvider
from app.registry import Agents

TASK = "analyst.tasks.analyze"
V1 = Path("analyst/tasks/analyze/promt_v1.md")
V2 = V1.with_name("promt_v2.md")


@pytest.fixture
def root(tmp_path):
    # Fixed release for the negative tests, independent of the editor's active files.
    root = tmp_path / "prompts"
    entries = {}
    for key in ("shared.base", "analyst.system", TASK):
        path = Path(*key.split(".")) / "promt_v1.md"
        (root / path).parent.mkdir(parents=True)
        entries[key] = {"path": str(path), "version": 1}
        text = f"Instructions: {key}"
        if key == TASK:
            entries[key].update(include=["shared.base", "analyst.system"], required=["dialogue"])
            text += "\n{{dialogue}}"
        (root / path).write_text(text)
    (root / "registry.yaml").write_text(yaml.safe_dump(entries))
    return root


def change(root, key=TASK, **changes):
    registry = root / "registry.yaml"
    data = yaml.safe_load(registry.read_text(encoding="utf-8"))
    data[key].update(changes)
    registry.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_only_explicit_version_is_loaded_at_startup(root):
    provider = FakeProvider("ok")
    (root / V1).write_text("First\n{{dialogue}}")
    (root / V2).write_text("Second\n{{dialogue}}")
    initial = Agents(provider, root=root)
    change(root, path=str(V2), version=2)
    initial.run("analyst", dialogue=["x"])
    Agents(provider, root=root).run("analyst", dialogue=["x"])
    archive = root / "archive" / V1
    archive.parent.mkdir(parents=True)
    (root / V1).rename(archive)
    Agents(provider, root=root).run("analyst", dialogue=["x"])
    first, second, after_move = provider.calls
    assert first.metadata.prompts == (("shared.base", 1), ("analyst.system", 1), (TASK, 1))
    assert first.system == "Instructions: shared.base\n\nInstructions: analyst.system\n\nFirst"
    assert "Second" not in first.system
    assert second.system.endswith("Second") and "First" not in second.system
    assert second.metadata.prompts[-1] == (TASK, 2)
    assert after_move == second


@pytest.mark.parametrize(
    "invalid",
    [
        "duplicate-key",
        "duplicate-field",
        "missing",
        "malformed",
        "empty",
        "bad-type",
        "unsafe",
    ],
)
def test_invalid_registry(root, invalid):
    registry = root / "registry.yaml"
    text = registry.read_text()
    if invalid == "missing":
        registry.rename(root / "disabled.yaml")
    else:
        registry.write_text(
            {
                "duplicate-key": text + text,
                "duplicate-field": text + "  version: 1\n",
                "malformed": "[private-content",
                "empty": "",
                "bad-type": "- private-content",
                "unsafe": "!!python/tuple [private-content]",
            }[invalid]
        )
    with pytest.raises(ValueError, match="registry.yaml") as error:
        Agents(FakeProvider("ok"), root=root)
    assert "private-content" not in str(error.value)


@pytest.mark.parametrize("issue", ["missing", "invalid-utf8", "empty", "directory"])
def test_bad_active_file_does_not_fall_back(root, issue):
    change(root, version=2, path=str(V2))
    if issue == "directory":
        (root / V2).mkdir()
    elif issue != "missing":
        (root / V2).write_bytes(b"\xff" if issue == "invalid-utf8" else b" \n")
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize("version", [0, -1, True, 1.0, "1", None, 2])
def test_invalid_or_mismatched_version(root, version):
    change(root, version=version)
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize("route", ["archive", "absolute", "parent", "unrelated"])
def test_paths_are_local_and_match_the_fragment(root, route):
    target = {
        "archive": Path("archive") / V1,
        "absolute": root / V1,
        "parent": Path("..") / V1,
        "unrelated": Path("other/promt_v1.md"),
    }[route]
    if route != "absolute":
        (root / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(root / V1, root / target)
    change(root, path=str(target))
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize("entry", [V1, V1.parent, Path("registry.yaml"), Path(".")])
@pytest.mark.parametrize("destination", ["archive", "outside"])
def test_no_symlinks(root, entry, destination):
    source = root / entry
    base = root if entry != Path(".") and destination == "archive" else root.parent
    target = base / destination / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    source.symlink_to(target)
    with pytest.raises(ValueError, match="registry.yaml|analyst.tasks.analyze"):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize("name", ["archive.hidden", "other.archive.item", "../hidden"])
def test_forbidden_logical_id_cannot_make_archive_active(root, name):
    path = name.replace(".", "/").lstrip("/") + "/promt_v1.md"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text("Secret")
    with (root / "registry.yaml").open("a") as registry:
        registry.write(f"{name}:\n  path: {path}\n  version: 1\n")
    with pytest.raises(ValueError, match="registry.yaml"):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize(
    "includes",
    [
        [TASK],
        ["missing"],
        ["shared.base", "shared.base"],
        "shared.base",
        None,
        [{}],
    ],
)
def test_invalid_includes(root, includes):
    change(root, include=includes)
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


def test_indirect_cycle(root):
    change(root, "shared.base", include=["analyst.system"])
    change(root, "analyst.system", include=["shared.base"])
    with pytest.raises(ValueError, match="cycle.*shared.base"):
        Agents(FakeProvider("ok"), root=root)


def test_nested_fragment_is_not_silently_included_twice(root):
    change(root, "analyst.system", include=["shared.base"])
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize("spec", ["null", "[]", "{}", "{path: 7}"])
def test_bad_entry_even_if_not_used(root, spec):
    with (root / "registry.yaml").open("a") as registry:
        registry.write(f"unused: {spec}\n")
    with pytest.raises(ValueError, match="unused"):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize("required", [[], ["other"], ["dialogue"] * 2, "dialogue", None])
def test_required_must_match_available_data(root, required):
    change(root, required=required)
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


@pytest.mark.parametrize(
    "marker",
    [
        "",
        "{{dialogue}}\n{{dialogue}}",
        "{{dialogue}}\n{{undeclared}}",
        "{{dialogue",
        "{{7*7}}",
        "{{dialogue.__class__}}",
        "inline {{dialogue}}",
        "{% include 'other' %}",
    ],
)
def test_only_a_declared_standalone_data_slot_is_allowed(root, marker):
    (root / V1).write_text(f"Instructions\n{marker}")
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


def test_undeclared_data_in_shared_system(root):
    (root / "shared/base/promt_v1.md").write_text("Shared\n{{dialogue}}")
    with pytest.raises(ValueError, match="shared.base"):
        Agents(FakeProvider("ok"), root=root)


def test_missing_both_declaration_and_slot(root):
    change(root, required=[])
    (root / V1).write_text("Static text")
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


def test_unknown_yaml_field_cannot_override_instructions(root):
    change(root, system="Not an active file")
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


def test_data_slot_cannot_be_included_as_system(root):
    change(root, "analyst.system", required=["dialogue"])
    (root / "analyst/system/promt_v1.md").write_text("My role\n{{dialogue}}")
    with pytest.raises(ValueError, match="analyst.system"):
        Agents(FakeProvider("ok"), root=root)


def test_missing_logical_prompt_names_the_unresolved_dependency(root):
    registry = root / "registry.yaml"
    data = yaml.safe_load(registry.read_text())
    del data[TASK]
    registry.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)


def test_only_invisible_instructions(root):
    (root / V1).write_text("\u200b\n{{dialogue}}")
    with pytest.raises(ValueError, match=TASK):
        Agents(FakeProvider("ok"), root=root)
