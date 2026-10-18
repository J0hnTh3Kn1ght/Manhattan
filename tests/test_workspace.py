"""
The writable workspace: the agent's only route to modifying disk.

This is the newest and most dangerous boundary in the system, so the tests
lean on what must be refused rather than on what works.
"""

from __future__ import annotations

import json

import pytest

from workspace import (
    AllowAll,
    DenyAll,
    Workspace,
    WorkspaceRefused,
    WorkspaceToolDispatcher,
    WriteDenied,
)
from workspace.approval import WriteDecision, WriteRequest


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    app = root / "meuapp"
    (app / "src").mkdir(parents=True)
    (app / "src" / "main.py").write_text("def main():\n    pass\n", encoding="utf-8")
    (app / "README.md").write_text("# meuapp\n", encoding="utf-8")

    # Things that must never be written, even inside a project.
    (app / ".git").mkdir()
    (app / ".git" / "config").write_text("[remote]\n", encoding="utf-8")
    (app / ".env").write_text("SECRET=1\n", encoding="utf-8")

    return root


@pytest.fixture
def workspace(projects):
    return Workspace(root=projects, approval=AllowAll())


def dispatch(workspace) -> WorkspaceToolDispatcher:
    return WorkspaceToolDispatcher(workspace)


# -- default posture -----------------------------------------------------


def test_writing_is_refused_without_an_approval_policy(projects):
    """A front-end that forgets to supply a policy must get no writes."""
    workspace = Workspace(root=projects)

    with pytest.raises(WriteDenied):
        workspace.write("meuapp", "novo.py", "x = 1\n")

    assert not (projects / "meuapp" / "novo.py").exists()


def test_a_declined_write_touches_nothing(projects):
    class Decline:
        def review(self, request):
            return WriteDecision.deny("no")

    workspace = Workspace(root=projects, approval=Decline())

    with pytest.raises(WriteDenied):
        workspace.write("meuapp", "src/main.py", "wiped\n")

    assert "def main" in (projects / "meuapp" / "src" / "main.py").read_text()


def test_propose_never_writes(workspace, projects):
    workspace.propose("meuapp", "nunca.py", "x = 1\n")

    assert not (projects / "meuapp" / "nunca.py").exists()


# -- containment ---------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "../fora.py",
        "src/../../fora.py",
        "/etc/passwd",
        "..\\..\\fora.py",
    ],
)
def test_writes_cannot_escape_the_project(workspace, path):
    with pytest.raises((WorkspaceRefused, ValueError)):
        workspace.write("meuapp", path, "x = 1\n")


@pytest.mark.parametrize("project", ["..", ".", "", "   ", "a/b", ".hidden", "nope"])
def test_invalid_projects_are_refused(workspace, project):
    with pytest.raises((WorkspaceRefused, ValueError)):
        workspace.write(project, "x.py", "x = 1\n")


def test_symlinked_files_are_refused(workspace, projects, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("original\n", encoding="utf-8")
    (projects / "meuapp" / "link.py").symlink_to(outside)

    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "link.py", "hijacked\n")

    assert outside.read_text() == "original\n"


def test_symlinked_directories_are_refused(workspace, projects, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (projects / "meuapp" / "alias").symlink_to(elsewhere)

    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "alias/x.py", "x = 1\n")

    assert not (elsewhere / "x.py").exists()


def test_a_symlinked_project_is_refused(projects, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (projects / "linked").symlink_to(elsewhere)

    workspace = Workspace(root=projects, approval=AllowAll())

    with pytest.raises(WorkspaceRefused):
        workspace.write("linked", "x.py", "x = 1\n")


# -- forbidden targets ---------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        ".git/hooks/pre-commit",
        "src/.git/hooks/post-merge",
        ".env",
        ".bashrc",
        "id_rsa",
        "key.pem",
        "lib.so",
        "app.exe",
    ],
)
def test_dangerous_targets_are_refused(workspace, path):
    """
    Secrets, key material, and anything another tool executes on its own.

    Git hooks matter most: they run on ordinary git commands, which would
    turn a file write into the code execution the agent is denied.
    """
    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", path, "payload\n")


def test_unknown_file_types_are_refused(workspace):
    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "weird.xyz", "data\n")


def test_ordinary_project_files_are_allowed(workspace, projects):
    for path in ("novo.py", "docs/guia.md", "Makefile", "conf.toml", "app.ts"):
        workspace.write("meuapp", path, "conteudo\n")
        assert (projects / "meuapp" / path).is_file()


def test_the_agent_cannot_reach_its_own_source(workspace):
    # manhattan/ is not under projects/, so it is simply not addressable.
    with pytest.raises((WorkspaceRefused, ValueError)):
        workspace.write("meuapp", "../../manhattan/security.py", "AUTHORIZED = 'all'\n")


# -- limits --------------------------------------------------------------


def test_oversized_writes_are_refused(workspace, monkeypatch):
    from workspace import workspace as module

    monkeypatch.setattr(module, "MAX_WRITE_BYTES", 16)

    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "grande.py", "x" * 100)


def test_a_turn_has_a_write_budget(workspace, monkeypatch):
    from workspace import workspace as module

    monkeypatch.setattr(module, "MAX_WRITES_PER_TURN", 2)
    workspace.begin_turn()

    workspace.write("meuapp", "a.py", "1\n")
    workspace.write("meuapp", "b.py", "2\n")

    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "c.py", "3\n")


# -- writing behaviour ---------------------------------------------------


def test_creating_and_updating(workspace, projects):
    created = workspace.write("meuapp", "novo.py", "x = 1\n")
    assert created.created is True

    updated = workspace.write("meuapp", "novo.py", "x = 2\n")
    assert updated.created is False
    assert (projects / "meuapp" / "novo.py").read_text() == "x = 2\n"


def test_the_previous_version_is_kept(workspace, projects):
    result = workspace.write("meuapp", "src/main.py", "def main():\n    return 1\n")

    assert result.backup is not None
    assert "pass" in result.backup.read_text()


def test_nested_directories_are_created(workspace, projects):
    workspace.write("meuapp", "a/b/c/deep.py", "x = 1\n")

    assert (projects / "meuapp" / "a" / "b" / "c" / "deep.py").is_file()


def test_an_unreadable_existing_file_is_not_overwritten(workspace, projects):
    """The diff would be a lie, so refuse rather than show a false one."""
    binary = projects / "meuapp" / "data.json"
    binary.write_bytes(b"\xff\xfe\x00binary")

    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "data.json", "{}")


# -- the diff the operator approves --------------------------------------


def test_the_request_carries_a_reviewable_diff(workspace):
    request = workspace.propose("meuapp", "src/main.py", "def main():\n    return 1\n")

    diff = "\n".join(request.diff())

    assert "-    pass" in diff
    assert "+    return 1" in diff
    assert request.is_new is False
    assert "modified" in request.summary()


def test_summary_counts_lines_that_start_like_a_diff_header():
    request = WriteRequest(
        project="meuapp",
        path="q.sql",
        content="++x\n---\nb\n",
        previous="-- comment\nb\n",
    )

    assert request.summary() == "modified, +2 -1"


def test_diffs_are_cached_on_the_request_not_globally():
    request = WriteRequest(project="p", path="a.md", content="new\n", previous="old\n")

    assert request.diff() is request.diff()
    assert not hasattr(WriteRequest.diff, "cache_info")


def test_rewriting_a_file_keeps_its_mode(workspace, projects):
    script = projects / "meuapp" / "run.sh"
    script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    script.chmod(0o755)

    workspace.write("meuapp", "run.sh", "#!/bin/sh\necho bye\n")

    assert script.stat().st_mode & 0o777 == 0o755


def test_a_new_file_gets_the_umask_default(workspace, projects):
    import os

    mask = os.umask(0o022)

    try:
        workspace.write("meuapp", "novo.md", "x\n")
    finally:
        os.umask(mask)

    assert (projects / "meuapp" / "novo.md").stat().st_mode & 0o777 == 0o644


def test_a_new_file_reads_as_new(workspace):
    request = workspace.propose("meuapp", "novo.py", "x = 1\n")

    assert request.is_new is True
    assert "new file" in request.summary()
    assert "/dev/null" in "\n".join(request.diff())


def test_the_policy_sees_the_content_before_it_lands(workspace, projects):
    policy = workspace.approval

    workspace.write("meuapp", "novo.py", "print('oi')\n")

    assert policy.reviewed[0].content == "print('oi')\n"
    assert policy.reviewed[0].project == "meuapp"


# -- tool dispatch -------------------------------------------------------


def test_tools_answer_in_json(workspace):
    tools = dispatch(workspace)

    listed = json.loads(tools.call("workspace_list", {}))
    assert listed["projects"] == ["meuapp"]

    files = json.loads(tools.call("workspace_list", {"project": "meuapp"}))
    assert any(item["path"] == "src/main.py" for item in files["files"])

    written = json.loads(
        tools.call(
            "workspace_write",
            {"project": "meuapp", "path": "novo.py", "content": "x = 1\n"},
        )
    )
    assert written["saved"] is True


def test_listing_hides_what_cannot_be_written(workspace):
    files = json.loads(dispatch(workspace).call("workspace_list", {"project": "meuapp"}))
    paths = [item["path"] for item in files["files"]]

    assert ".env" not in paths
    assert not any(path.startswith(".git/") for path in paths)


def test_a_refusal_is_reported_not_raised(workspace):
    result = json.loads(
        dispatch(workspace).call(
            "workspace_write",
            {"project": "meuapp", "path": ".git/config", "content": "x"},
        )
    )

    assert "error" in result
    assert ".git" in result["error"]


def test_a_declined_write_tells_the_model_not_to_retry(projects):
    class Decline:
        def review(self, request):
            return WriteDecision.deny("Declined by the operator.")

    tools = dispatch(Workspace(root=projects, approval=Decline()))

    result = json.loads(
        tools.call(
            "workspace_write",
            {"project": "meuapp", "path": "novo.py", "content": "x = 1\n"},
        )
    )

    assert "declined" in result["error"].lower()
    assert "do not retry" in result["error"].lower()


def test_unknown_tools_are_refused(workspace):
    result = json.loads(dispatch(workspace).call("workspace_delete", {}))

    assert "Unknown tool" in result["error"]


def test_content_must_be_a_string(workspace):
    result = json.loads(
        dispatch(workspace).call(
            "workspace_write",
            {"project": "meuapp", "path": "x.py", "content": {"not": "a string"}},
        )
    )

    assert "error" in result


# -- regressions from the review -----------------------------------------


def test_a_planted_temp_symlink_cannot_redirect_the_write(workspace, projects, tmp_path):
    """
    Every path *derived* from the validated one must be opened as carefully.

    A predictable temp name let a planted
    `.notes.md.manhattan-tmp -> outside` symlink take the write out of the
    tree entirely and leave the project file as a link.
    """
    outside = tmp_path / "OUTSIDE.txt"
    outside.write_text("original\n", encoding="utf-8")

    target = projects / "meuapp" / "notes.md"
    target.write_text("v1\n", encoding="utf-8")
    (projects / "meuapp" / ".notes.md.manhattan-tmp").symlink_to(outside)

    workspace.write("meuapp", "notes.md", "novo\n")

    assert outside.read_text() == "original\n"
    assert target.read_text() == "novo\n"
    assert not target.is_symlink()


def test_backups_live_outside_the_project(workspace, projects):
    target = projects / "meuapp" / "notes.md"
    target.write_text("v1\n", encoding="utf-8")

    result = workspace.write("meuapp", "notes.md", "v2\n")

    assert result.backup is not None
    assert result.backup.read_text() == "v1\n"
    # Not beside the file: a planted .bak symlink used to redirect copy2,
    # and every edit littered the operator's git status.
    assert projects not in result.backup.parents
    assert not [
        p.name for p in (projects / "meuapp").iterdir() if p.name.endswith(".bak")
    ]


@pytest.mark.parametrize(
    "path",
    [
        "ok.md\nforged line",
        "ok.md\x1b[32m",
        "a\x7fb.md",
        "ok\r.md",
    ],
)
def test_control_characters_in_paths_are_refused(workspace, path):
    """
    The model picks this string and it is rendered in the approval prompt,
    so a newline or ESC there forges lines and colour in the one human
    check the whole write design rests on.
    """
    with pytest.raises((WorkspaceRefused, ValueError)):
        workspace.write("meuapp", path, "x\n")


def test_a_file_changed_during_review_is_not_clobbered(workspace, projects):
    """The approved diff must describe the write that actually happens."""
    from workspace.approval import WriteDecision

    target = projects / "meuapp" / "notes.md"
    target.write_text("v1\n", encoding="utf-8")

    class ChangesItUnderneath:
        def review(self, request):
            target.write_text("edited elsewhere\n", encoding="utf-8")
            return WriteDecision.allow()

    racing = Workspace(root=projects, approval=ChangesItUnderneath())

    with pytest.raises(WorkspaceRefused) as excinfo:
        racing.write("meuapp", "notes.md", "from the model\n")

    assert "changed while the diff" in str(excinfo.value)
    assert target.read_text() == "edited elsewhere\n"


def test_the_write_budget_resets_each_turn(workspace, monkeypatch):
    """
    begin_turn was never called in production, so a per-turn limit silently
    became a permanent per-session cap reported with the wrong message.
    """
    from workspace import workspace as module

    monkeypatch.setattr(module, "MAX_WRITES_PER_TURN", 1)

    workspace.begin_turn()
    workspace.write("meuapp", "a.py", "1\n")

    with pytest.raises(WorkspaceRefused):
        workspace.write("meuapp", "b.py", "2\n")

    workspace.begin_turn()
    workspace.write("meuapp", "b.py", "2\n")


def test_project_names_are_exact(projects):
    """A listed name must be one that can actually be opened."""
    (projects / " spaced ").mkdir()
    workspace = Workspace(root=projects, approval=AllowAll())

    assert " spaced " not in workspace.projects()
    assert "spaced" not in workspace.projects()
