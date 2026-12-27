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
