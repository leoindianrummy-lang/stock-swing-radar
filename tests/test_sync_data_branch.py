"""Tests for single-commit orphan data-branch sync and Pages deploy gating."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from scripts.sync_data_branch import (
    main as sync_main,
    publish_to_data_branch,
    restore_from_data_branch,
    should_deploy_pages,
    stamp_pages_assets,
)


def _git(args: list[str], cwd: Path) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    bare.mkdir()
    _git(["init", "--bare"], cwd=bare)
    _git(["symbolic-ref", "HEAD", "refs/heads/main"], cwd=bare)

    work = tmp_path / "work"
    work.mkdir()
    _git(["init", "-b", "main"], cwd=work)
    _git(["config", "user.name", "Test User"], cwd=work)
    _git(["config", "user.email", "test@example.com"], cwd=work)
    _git(["remote", "add", "origin", str(bare)], cwd=work)

    # Seed minimal watchlists, baseline public/data, and state on main.
    (work / "markets/us").mkdir(parents=True)
    (work / "markets/hk").mkdir(parents=True)
    (work / "markets/us/watchlist.json").write_text(
        json.dumps({"benchmarks": [], "stocks": [{"ticker": "NVDA"}]}), encoding="utf-8"
    )
    (work / "markets/hk/watchlist.json").write_text(
        json.dumps({"benchmarks": [], "stocks": [{"ticker": "0700.HK"}]}), encoding="utf-8"
    )
    (work / "public/data/charts/us").mkdir(parents=True)
    (work / "public/data/charts/hk").mkdir(parents=True)
    (work / "state").mkdir(parents=True)

    (work / "public/data/us.json").write_text('{"as_of": "2026-12-23"}\n', encoding="utf-8")
    (work / "public/data/charts/us/NVDA.json").write_text('[{"time":"2026-12-23"}]\n', encoding="utf-8")
    (work / "public/data/hk.json").write_text('{"as_of": "2026-12-23"}\n', encoding="utf-8")
    (work / "public/data/charts/hk/0700.HK.json").write_text('[{"time":"2026-12-23"}]\n', encoding="utf-8")
    (work / "state/us_notify_state.json").write_text("{}\n", encoding="utf-8")
    (work / "state/hk_notify_state.json").write_text("{}\n", encoding="utf-8")

    _git(["add", "-A"], cwd=work)
    _git(["commit", "-m", "init"], cwd=work)
    _git(["push", "-u", "origin", "main"], cwd=work)
    return work, bare


def test_orphan_data_branch_bootstrap_update_state_only_and_deploy_gate(tmp_path: Path) -> None:
    work, bare = _init_repo_with_bare_remote(tmp_path)

    # Before data branch exists, restore is a safe no-op and workflow_run skips deploy.
    assert restore_from_data_branch(work) is False
    dep_missing, _ = should_deploy_pages(work, event_name="workflow_run", run_id="1000")
    assert dep_missing is False

    # 1) First publish bootstraps orphan `data` branch with BOTH markets and 1 commit.
    (work / "public/data/us.json").write_text('{"as_of": "2026-12-24"}\n', encoding="utf-8")
    (work / "public/data/charts/us/STALE.json").write_text("[]\n", encoding="utf-8")
    r1 = publish_to_data_branch(work, market="us", run_id="1001")
    assert r1["published"] is True
    assert r1["public_data_changed"] is True
    assert _git(["rev-list", "--count", "refs/heads/data"], cwd=bare) == "1"

    # Stale chart not in watchlist is excluded; HK baseline was preserved.
    files_on_data = _git(["ls-tree", "-r", "--name-only", "refs/heads/data"], cwd=bare).splitlines()
    assert "public/data/us.json" in files_on_data
    assert "public/data/hk.json" in files_on_data
    assert "public/data/charts/hk/0700.HK.json" in files_on_data
    assert "public/data/charts/us/STALE.json" not in files_on_data

    # 2) Identical re-publish produces no push.
    r2 = publish_to_data_branch(work, market="us", run_id="1002")
    assert r2["published"] is False
    assert r2["public_data_changed"] is False

    # 3) State-only update on HK (e.g. notification retry) keeps public-data-changed=false
    #    and preserves last-public-data-run-id="1001" so run 1001 deploy isn't lost!
    (work / "state/hk_notify_state.json").write_text(
        '{"0700.HK": {"last_notified_date": "2026-12-24"}}\n', encoding="utf-8"
    )
    r3 = publish_to_data_branch(work, market="hk", run_id="1003")
    assert r3["published"] is True
    assert r3["public_data_changed"] is False
    # Orphan branch STILL has strictly 1 commit!
    assert _git(["rev-list", "--count", "refs/heads/data"], cwd=bare) == "1"

    # Deploy gating checks:
    dep_1001, _ = should_deploy_pages(work, event_name="workflow_run", run_id="1001")
    dep_1003, _ = should_deploy_pages(work, event_name="workflow_run", run_id="1003")
    dep_skip, _ = should_deploy_pages(work, event_name="workflow_run", run_id="9999")
    dep_push, _ = should_deploy_pages(work, event_name="push", run_id=None)
    assert dep_1001 is True
    assert dep_1003 is False
    assert dep_skip is False
    assert dep_push is True

    # 4) Restore into a clean checkout recovers latest us.json + hk_notify_state.json and removes stale files.
    work2 = tmp_path / "work2"
    _git(["clone", str(bare), str(work2)], cwd=tmp_path)
    assert json.loads((work2 / "public/data/us.json").read_text(encoding="utf-8"))["as_of"] == "2026-12-23"
    assert restore_from_data_branch(work2, include_state=True) is True
    assert json.loads((work2 / "public/data/us.json").read_text(encoding="utf-8"))["as_of"] == "2026-12-24"
    assert json.loads((work2 / "state/hk_notify_state.json").read_text(encoding="utf-8"))["0700.HK"]["last_notified_date"] == "2026-12-24"
    assert not (work2 / "public/data/charts/us/STALE.json").exists()

    # 5) Cross-clone non-fast-forward orphan update: work2 force-pushes new orphan commit, then work
    #    (which already holds older refs/remotes/origin/data) MUST force-fetch cleanly with '+' refspec!
    (work2 / "public/data/hk.json").write_text('{"as_of": "2026-12-25"}\n', encoding="utf-8")
    (work2 / "public/data/charts/hk/0700.HK.json").write_text(
        '[{"time":"2026-12-25","close":101}]\n', encoding="utf-8"
    )
    r4 = publish_to_data_branch(work2, market="hk", run_id="1004")
    assert r4["published"] is True
    assert r4["public_data_changed"] is True
    assert _git(["rev-list", "--count", "refs/heads/data"], cwd=bare) == "1"

    # 5b) 3-way divergence regression: HEAD (main) has vA, data branch has vB, and fresh scan in
    #     working tree writes vC for the same chart file. `git rm --cached -f` MUST succeed without
    #     touching working tree files!
    (work / "public/data/hk.json").write_text('{"as_of": "2026-12-26"}\n', encoding="utf-8")
    (work / "public/data/charts/hk/0700.HK.json").write_text(
        '[{"time":"2026-12-26","close":102}]\n', encoding="utf-8"
    )
    r5 = publish_to_data_branch(work, market="hk", run_id="1005")
    assert r5["published"] is True
    assert r5["public_data_changed"] is True
    assert (work / "public/data/charts/hk/0700.HK.json").is_file()
    assert json.loads((work / "public/data/charts/hk/0700.HK.json").read_text(encoding="utf-8"))[0]["close"] == 102

    dep_1005, _ = should_deploy_pages(
        work, event_name="workflow_run", run_id="1005", restore_public_data=True
    )
    assert dep_1005 is True
    assert json.loads((work / "public/data/hk.json").read_text(encoding="utf-8"))["as_of"] == "2026-12-26"
    assert json.loads((work / "public/data/charts/hk/0700.HK.json").read_text(encoding="utf-8"))[0]["close"] == 102

    # 6) Real git/remote failure MUST raise RuntimeError (never silently misclassified as missing branch).
    with pytest.raises(RuntimeError, match="git ls-remote failed"):
        restore_from_data_branch(work, remote="nonexistent-remote", branch="data")


def test_stamp_pages_assets_rewrites_version_and_rejects_bad_input(tmp_path: Path) -> None:
    html = tmp_path / "index.html"
    html.write_text(
        '<!doctype html><html><head>'
        '<link rel="stylesheet" href="./assets/styles.css" />'
        '<script src="./assets/lightweight-charts.standalone.production.js?v=4.2.1"></script>'
        '</head><body><script src="./assets/app.js"></script></body></html>',
        encoding="utf-8",
    )

    assert stamp_pages_assets(html, "1.2.0") is True
    content1 = html.read_text(encoding="utf-8")
    assert 'href="./assets/styles.css?v=1.2.0"' in content1
    assert 'src="./assets/app.js?v=1.2.0"' in content1
    assert 'lightweight-charts.standalone.production.js?v=4.2.1' in content1

    # Idempotent when already stamped with the same version.
    assert stamp_pages_assets(html, "1.2.0") is False

    # CLI subcommand replaces existing ?v=1.2.0 cleanly without duplicating query string.
    rc = sync_main(["stamp-assets", "--html", str(html), "--version", "abc12345"])
    assert rc == 0
    content2 = html.read_text(encoding="utf-8")
    assert 'href="./assets/styles.css?v=abc12345"' in content2
    assert 'src="./assets/app.js?v=abc12345"' in content2
    assert "?v=1.2.0" not in content2

    with pytest.raises(ValueError):
        stamp_pages_assets(html, '1.2.0" onclick="x')
    with pytest.raises(ValueError):
        stamp_pages_assets(html, "")

    empty_html = tmp_path / "empty.html"
    empty_html.write_text("<html><body>hello</body></html>", encoding="utf-8")
    with pytest.raises(RuntimeError):
        stamp_pages_assets(empty_html, "abc12345")

    partial_html = tmp_path / "partial.html"
    partial_html.write_text(
        '<html><head><link rel="stylesheet" href="./assets/styles.css" /></head></html>',
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="app.js"):
        stamp_pages_assets(partial_html, "abc12345")


def test_restore_from_data_branch_preserves_new_market_baseline_until_published(tmp_path: Path) -> None:
    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git(["init", "--bare", str(bare)], cwd=tmp_path)
    _git(["clone", str(bare), str(work)], cwd=tmp_path)
    _git(["config", "user.name", "Tester"], cwd=work)
    _git(["config", "user.email", "tester@example.com"], cwd=work)

    # Seed main with legacy US + HK data only, then publish US to orphan data branch (so data branch lacks CN).
    (work / "public/data/charts/us").mkdir(parents=True)
    (work / "public/data/charts/hk").mkdir(parents=True)
    (work / "state").mkdir(parents=True)
    (work / "public/data/us.json").write_text('{"as_of":"2026-12-24","v":1}', encoding="utf-8")
    (work / "public/data/charts/us/NVDA.json").write_text('[{"time":"2026-12-24"}]', encoding="utf-8")
    (work / "public/data/hk.json").write_text('{"as_of":"2026-12-24","v":1}', encoding="utf-8")
    (work / "public/data/charts/hk/0700.HK.json").write_text('[{"time":"2026-12-24"}]', encoding="utf-8")
    (work / "state/us_notify_state.json").write_text("{}", encoding="utf-8")
    (work / "state/hk_notify_state.json").write_text("{}", encoding="utf-8")
    _git(["add", "-A"], cwd=work)
    _git(["commit", "-m", "seed"], cwd=work)
    _git(["push", "origin", "HEAD"], cwd=work)

    # Publish US v2 into data branch (data branch now has US & HK, but NO CN).
    (work / "public/data/us.json").write_text('{"as_of":"2026-12-25","v":2}', encoding="utf-8")
    pub_us = publish_to_data_branch(work, market="us", remote="origin", branch="data", run_id="101")
    assert pub_us["published"] is True

    # Now simulate main adding brand-new CN baseline files before first Scan CN Market run.
    (work / "public/data/us.json").write_text('{"as_of":"2026-12-24","v":1}', encoding="utf-8")
    (work / "public/data/charts/cn").mkdir(parents=True)
    (work / "public/data/cn.json").write_text('{"as_of":"2026-12-25","market":"CN"}', encoding="utf-8")
    (work / "public/data/charts/cn/600900.SS.json").write_text('[{"time":"2026-12-25"}]', encoding="utf-8")
    (work / "state/cn_notify_state.json").write_text("{}", encoding="utf-8")

    # Restoring from data branch overlays US v2 while PRESERVING main's CN baseline!
    assert restore_from_data_branch(work, remote="origin", branch="data", include_state=True) is True
    assert json.loads((work / "public/data/us.json").read_text(encoding="utf-8"))["v"] == 2
    assert (work / "public/data/cn.json").exists()
    assert (work / "public/data/charts/cn/600900.SS.json").exists()
    assert (work / "state/cn_notify_state.json").exists()

    # Once CN is published to data branch, restore overlays CN from data branch too.
    (work / "public/data/cn.json").write_text('{"as_of":"2026-12-26","market":"CN"}', encoding="utf-8")
    pub_cn = publish_to_data_branch(work, market="cn", remote="origin", branch="data", run_id="102")
    assert pub_cn["published"] is True
    (work / "public/data/cn.json").unlink()
    assert restore_from_data_branch(work, remote="origin", branch="data", include_state=True) is True
    assert json.loads((work / "public/data/cn.json").read_text(encoding="utf-8"))["as_of"] == "2026-12-26"


def test_publish_to_data_branch_retries_on_concurrent_cas_conflict_without_losing_other_market(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import scripts.sync_data_branch as sdb

    bare = tmp_path / "origin.git"
    work_us = tmp_path / "work_us"
    work_hk = tmp_path / "work_hk"
    _git(["init", "--bare", str(bare)], cwd=tmp_path)
    _git(["clone", str(bare), str(work_us)], cwd=tmp_path)
    _git(["config", "user.name", "Tester"], cwd=work_us)
    _git(["config", "user.email", "tester@example.com"], cwd=work_us)

    # Seed main & initial data branch with both US and HK v1.
    for sub in ("public/data/charts/us", "public/data/charts/hk", "state"):
        (work_us / sub).mkdir(parents=True)
    (work_us / "public/data/us.json").write_text('{"v":1,"m":"us"}', encoding="utf-8")
    (work_us / "public/data/charts/us/NVDA.json").write_text('[{"t":1}]', encoding="utf-8")
    (work_us / "public/data/hk.json").write_text('{"v":1,"m":"hk"}', encoding="utf-8")
    (work_us / "public/data/charts/hk/0700.HK.json").write_text('[{"t":1}]', encoding="utf-8")
    (work_us / "state/us_notify_state.json").write_text("{}", encoding="utf-8")
    (work_us / "state/hk_notify_state.json").write_text("{}", encoding="utf-8")
    _git(["add", "-A"], cwd=work_us)
    _git(["commit", "-m", "seed"], cwd=work_us)
    _git(["push", "origin", "HEAD"], cwd=work_us)

    # Bootstrap data branch.
    pub0 = publish_to_data_branch(work_us, market="us", remote="origin", branch="data", run_id="1")
    assert pub0["published"] is True

    # Clone a second runner for HK simultaneously.
    _git(["clone", str(bare), str(work_hk)], cwd=tmp_path)
    _git(["config", "user.name", "Tester"], cwd=work_hk)
    _git(["config", "user.email", "tester@example.com"], cwd=work_hk)

    # Both runners prepare fresh scans concurrently.
    (work_us / "public/data/us.json").write_text('{"v":2,"m":"us"}', encoding="utf-8")
    (work_hk / "public/data/hk.json").write_text('{"v":2,"m":"hk"}', encoding="utf-8")

    # Intercept HK's FIRST `git push` call to simulate US landing a concurrent push right before HK pushes!
    real_run_git = sdb._run_git
    injected = {"done": False}

    def _racy_run_git(args: list[str], **kwargs):  # type: ignore[no-untyped-def]
        if (
            not injected["done"]
            and args
            and args[0] == "push"
            and kwargs.get("cwd") == work_hk
        ):
            injected["done"] = True
            # US pushes v2 to origin/data while HK still holds v1 lease!
            pub_us = publish_to_data_branch(
                work_us,
                market="us",
                remote="origin",
                branch="data",
                run_id="200",
                retry_backoff_base=0.0,
            )
            assert pub_us["published"] is True
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(sdb, "_run_git", _racy_run_git)

    # HK must hit --force-with-lease conflict on attempt 1, re-fetch US v2, merge HK v2, and succeed on attempt 2!
    pub_hk = publish_to_data_branch(
        work_hk,
        market="hk",
        remote="origin",
        branch="data",
        run_id="201",
        max_push_retries=3,
        retry_backoff_base=0.0,
    )
    assert injected["done"] is True
    assert pub_hk["published"] is True
    assert pub_hk["attempts"] == 2

    # Verify final single orphan commit on origin/data contains BOTH US v2 and HK v2,
    # with valid trailers and check-deploy emitting the exact public_data_tree!
    verify_clone = tmp_path / "verify"
    _git(["clone", str(bare), str(verify_clone)], cwd=tmp_path)
    assert restore_from_data_branch(verify_clone, remote="origin", branch="data", include_state=True) is True
    assert json.loads((verify_clone / "public/data/us.json").read_text(encoding="utf-8"))["v"] == 2
    assert json.loads((verify_clone / "public/data/hk.json").read_text(encoding="utf-8"))["v"] == 2
    log_count = _git(["rev-list", "--count", "origin/data"], cwd=verify_clone)
    assert log_count == "1"
    msg = _git(["show", "-s", "--format=%B", "origin/data"], cwd=verify_clone)
    trailers = sdb.parse_commit_trailers(msg)
    assert trailers["last-public-data-run-id"] == "201"
    assert trailers["public-data-changed"] == "true"

    gh_out = tmp_path / "gh_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    assert (
        sync_main(
            [
                "check-deploy",
                "--event-name",
                "workflow_run",
                "--run-id",
                "201",
                "--repo-root",
                str(verify_clone),
            ]
        )
        == 0
    )
    out_text = gh_out.read_text(encoding="utf-8")
    assert "should_deploy=true" in out_text
    assert f"public_data_tree={trailers['public-data-tree']}" in out_text

    # Edge case 1: State-only update colliding with concurrent public/data push preserves
    # public_data_changed=False AND adopts the winning commit's last-public-data-run-id.
    (work_us / "public/data/us.json").write_text('{"v":3,"m":"us"}', encoding="utf-8")
    (work_hk / "state/hk_notify_state.json").write_text('{"0700.HK":{"last_seen_date":"2026-12-27"}}', encoding="utf-8")
    state_race_done = {"done": False}

    def _state_racy_git(args: list[str], **kwargs):  # type: ignore[no-untyped-def]
        if (
            not state_race_done["done"]
            and args
            and args[0] == "push"
            and kwargs.get("cwd") == work_hk
        ):
            state_race_done["done"] = True
            publish_to_data_branch(
                work_us,
                market="us",
                remote="origin",
                branch="data",
                run_id="300",
                retry_backoff_base=0.0,
            )
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(sdb, "_run_git", _state_racy_git)
    pub_hk_state = publish_to_data_branch(
        work_hk,
        market="hk",
        remote="origin",
        branch="data",
        run_id="301",
        max_push_retries=3,
        retry_backoff_base=0.0,
    )
    assert pub_hk_state["published"] is True
    assert pub_hk_state["public_data_changed"] is False
    assert pub_hk_state["attempts"] == 2
    _git(["fetch", "--depth=1", "origin", "data"], cwd=verify_clone)
    trailers_state = sdb.parse_commit_trailers(_git(["show", "-s", "--format=%B", "FETCH_HEAD"], cwd=verify_clone))
    assert trailers_state["last-public-data-run-id"] == "300"
    assert trailers_state["public-data-changed"] == "false"

    # Edge case 2: Non-retryable [remote rejected] fails fast on attempt #1 without retrying.
    (work_hk / "public/data/hk.json").write_text('{"v":4,"m":"hk"}', encoding="utf-8")
    push_calls = {"n": 0}

    def _remote_rejected_git(args: list[str], **kwargs):  # type: ignore[no-untyped-def]
        if args and args[0] == "push":
            push_calls["n"] += 1
            return subprocess.CompletedProcess(
                ["git", *args],
                1,
                stdout="",
                stderr=" ! [remote rejected] abc -> data (protected branch hook declined)\nerror: failed to push some refs to 'origin'\n",
            )
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(sdb, "_run_git", _remote_rejected_git)
    with pytest.raises(subprocess.CalledProcessError):
        publish_to_data_branch(
            work_hk,
            market="hk",
            remote="origin",
            branch="data",
            run_id="400",
            max_push_retries=4,
            retry_backoff_base=0.0,
        )
    assert push_calls["n"] == 1

    # Edge case 3: Exhausting retries on persistent [rejected] raises CalledProcessError after max_push_retries.
    retry_calls = {"n": 0}

    def _always_conflict_git(args: list[str], **kwargs):  # type: ignore[no-untyped-def]
        if args and args[0] == "push":
            retry_calls["n"] += 1
            return subprocess.CompletedProcess(
                ["git", *args],
                1,
                stdout="",
                stderr=" ! [rejected] abc -> data (stale info)\n",
            )
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(sdb, "_run_git", _always_conflict_git)
    with pytest.raises(subprocess.CalledProcessError):
        publish_to_data_branch(
            work_hk,
            market="hk",
            remote="origin",
            branch="data",
            run_id="401",
            max_push_retries=3,
            retry_backoff_base=0.0,
        )
    assert retry_calls["n"] == 3


def test_publish_to_data_branch_concurrent_first_bootstrap_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import scripts.sync_data_branch as sdb

    bare = tmp_path / "origin_boot.git"
    w1 = tmp_path / "w1"
    w2 = tmp_path / "w2"
    _git(["init", "--bare", str(bare)], cwd=tmp_path)
    _git(["clone", str(bare), str(w1)], cwd=tmp_path)
    _git(["config", "user.name", "Tester"], cwd=w1)
    _git(["config", "user.email", "tester@example.com"], cwd=w1)
    for sub in ("public/data/charts/us", "public/data/charts/cn", "state"):
        (w1 / sub).mkdir(parents=True)
    (w1 / "public/data/us.json").write_text('{"v":1}', encoding="utf-8")
    (w1 / "public/data/cn.json").write_text('{"v":1}', encoding="utf-8")
    (w1 / "state/us_notify_state.json").write_text("{}", encoding="utf-8")
    (w1 / "state/cn_notify_state.json").write_text("{}", encoding="utf-8")
    _git(["add", "-A"], cwd=w1)
    _git(["commit", "-m", "seed"], cwd=w1)
    _git(["push", "origin", "HEAD"], cwd=w1)

    _git(["clone", str(bare), str(w2)], cwd=tmp_path)
    _git(["config", "user.name", "Tester"], cwd=w2)
    _git(["config", "user.email", "tester@example.com"], cwd=w2)
    (w1 / "public/data/us.json").write_text('{"v":2,"m":"us"}', encoding="utf-8")
    (w2 / "public/data/cn.json").write_text('{"v":2,"m":"cn"}', encoding="utf-8")

    real_run_git = sdb._run_git
    raced = {"done": False}

    def _boot_race(args: list[str], **kwargs):  # type: ignore[no-untyped-def]
        if not raced["done"] and args and args[0] == "push" and kwargs.get("cwd") == w2:
            raced["done"] = True
            publish_to_data_branch(w1, market="us", remote="origin", branch="data", run_id="10", retry_backoff_base=0.0)
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(sdb, "_run_git", _boot_race)
    res2 = publish_to_data_branch(w2, market="cn", remote="origin", branch="data", run_id="11", max_push_retries=3, retry_backoff_base=0.0)
    assert raced["done"] is True
    assert res2["published"] is True
    assert res2["attempts"] == 2

    v = tmp_path / "v"
    _git(["clone", str(bare), str(v)], cwd=tmp_path)
    assert restore_from_data_branch(v, remote="origin", branch="data", include_state=True) is True
    assert json.loads((v / "public/data/us.json").read_text(encoding="utf-8"))["v"] == 2
    assert json.loads((v / "public/data/cn.json").read_text(encoding="utf-8"))["v"] == 2
