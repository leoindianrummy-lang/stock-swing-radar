"""Manage a single-commit orphan `data` branch for automated market snapshots and notify state.

Decouples daily ~16 MB chart JSON commits from the `main` code branch so repository history
stays lightweight forever while keeping US/HK/CN snapshots and cooldown state atomic and consistent.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Sequence

SUPPORTED_MARKETS = ("us", "hk", "cn")
DEFAULT_BOT_NAME = "github-actions[bot]"
DEFAULT_BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_STAMP_ASSET_RE = re.compile(r'(\./assets/(?:styles\.css|app\.js))(?:\?v=[^"\']*)?')


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=run_env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    if check and res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip()
        raise RuntimeError(
            f"git {' '.join(args)} failed (exit {res.returncode}): {detail}"
        )
    return res


def _fetch_remote_branch(repo_root: Path, remote: str, branch: str) -> str | None:
    """Force-fetch remote orphan branch into refs/remotes/<remote>/<branch>.

    Returns commit SHA if the branch exists on remote, None ONLY when remote explicitly
    reports the branch does not exist (git ls-remote exit code 2). Any network, auth,
    or git error raises RuntimeError so CI never silently falls back to stale data.
    """
    probe = _run_git(
        ["ls-remote", "--exit-code", "--heads", remote, branch],
        cwd=repo_root,
        check=False,
    )
    if probe.returncode == 2:
        return None
    if probe.returncode != 0:
        err = (probe.stderr or probe.stdout).strip()
        raise RuntimeError(
            f"git ls-remote failed for {remote}/{branch} (exit {probe.returncode}): {err}"
        )

    ref_target = f"refs/remotes/{remote}/{branch}"
    # Leading '+' is mandatory because the single-commit orphan `data` branch is always non-fast-forward.
    fetch_res = _run_git(
        ["fetch", "--depth=1", remote, f"+refs/heads/{branch}:{ref_target}"],
        cwd=repo_root,
        check=False,
    )
    if fetch_res.returncode != 0:
        err = (fetch_res.stderr or fetch_res.stdout).strip()
        raise RuntimeError(
            f"git fetch failed for {remote}/{branch} (exit {fetch_res.returncode}): {err}"
        )
    rev = _run_git(["rev-parse", "--verify", ref_target], cwd=repo_root, check=True)
    return rev.stdout.strip() or None


def _get_tree_sha(repo_root: Path, spec: str) -> str | None:
    res = _run_git(["rev-parse", "--verify", spec], cwd=repo_root, check=False)
    if res.returncode != 0:
        return None
    return res.stdout.strip() or None


def _extract_tree_path(repo_root: Path, commit_ref: str, rel_dir: str, dest_dir: Path) -> bool:
    """Replace dest_dir contents with files from commit_ref:rel_dir if present in tree."""
    tree_sha = _get_tree_sha(repo_root, f"{commit_ref}:{rel_dir}")
    if not tree_sha:
        return False

    ls = _run_git(["ls-tree", "-r", "-z", tree_sha], cwd=repo_root, check=True)
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    for entry in ls.stdout.split("\0"):
        if not entry:
            continue
        meta, rel_path = entry.split("\t", 1)
        parts = meta.split()
        if len(parts) < 3 or parts[1] != "blob":
            continue
        blob_sha = parts[2]
        out_path = dest_dir / Path(rel_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        blob = subprocess.run(
            ["git", "cat-file", "blob", blob_sha],
            cwd=str(repo_root),
            capture_output=True,
            check=True,
        )
        out_path.write_bytes(blob.stdout)
    return True


def _extract_blob_file(repo_root: Path, commit_ref: str, rel_path: str, dest_file: Path) -> bool:
    """Write a single blob from commit_ref:rel_path to dest_file if present in tree."""
    blob_sha = _get_tree_sha(repo_root, f"{commit_ref}:{rel_path}")
    if not blob_sha:
        return False
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    blob = subprocess.run(
        ["git", "cat-file", "blob", blob_sha],
        cwd=str(repo_root),
        capture_output=True,
        check=True,
    )
    dest_file.write_bytes(blob.stdout)
    return True


def restore_from_data_branch(
    repo_root: Path,
    *,
    remote: str = "origin",
    branch: str = "data",
    include_state: bool = True,
    commit_sha: str | None = None,
) -> bool:
    """Overlay persisted public/data (and optionally state/) per-market from remote data branch.

    Markets that exist in the data branch replace their local snapshot, charts directory, and
    notify state cleanly (removing stale tickers), while brand-new markets not yet published to
    the data branch preserve their baseline files from main without temporary breakage.
    """
    target_sha = commit_sha or _fetch_remote_branch(repo_root, remote, branch)
    if not target_sha:
        print(f"Remote branch {remote}/{branch} does not exist yet; keeping baseline files.")
        return False

    restored_markets: list[str] = []
    restored_states: list[str] = []
    for market_slug in SUPPORTED_MARKETS:
        snap_ok = _extract_blob_file(
            repo_root,
            target_sha,
            f"public/data/{market_slug}.json",
            repo_root / "public" / "data" / f"{market_slug}.json",
        )
        charts_ok = _extract_tree_path(
            repo_root,
            target_sha,
            f"public/data/charts/{market_slug}",
            repo_root / "public" / "data" / "charts" / market_slug,
        )
        if snap_ok or charts_ok:
            restored_markets.append(market_slug)
        if include_state:
            st_ok = _extract_blob_file(
                repo_root,
                target_sha,
                f"state/{market_slug}_notify_state.json",
                repo_root / "state" / f"{market_slug}_notify_state.json",
            )
            if st_ok:
                restored_states.append(market_slug)

    print(
        f"Restored from {remote}/{branch} ({target_sha[:8]}): "
        f"public/data={restored_markets}, state={restored_states}"
    )
    return bool(restored_markets or restored_states)


def _stage_file_into_index(
    repo_root: Path,
    idx_env: dict[str, str],
    abs_path: Path,
    rel_posix: str,
) -> None:
    blob_sha = _run_git(
        ["hash-object", "-w", "--", str(abs_path)],
        cwd=repo_root,
        env=idx_env,
        check=True,
    ).stdout.strip()
    _run_git(
        ["update-index", "--add", "--cacheinfo", f"100644,{blob_sha},{rel_posix}"],
        cwd=repo_root,
        env=idx_env,
        check=True,
    )


def _stage_tree_files(
    repo_root: Path,
    idx_env: dict[str, str],
    base_dir: Path,
    rel_prefix: str,
) -> None:
    if not base_dir.exists():
        return
    for file_path in sorted(base_dir.rglob("*")):
        if not file_path.is_file():
            continue
        rel = f"{rel_prefix}/{file_path.relative_to(base_dir).as_posix()}"
        _stage_file_into_index(repo_root, idx_env, file_path, rel)


def _expected_chart_names(repo_root: Path, market: str) -> set[str] | None:
    wl_path = repo_root / "markets" / market / "watchlist.json"
    if not wl_path.exists():
        return None
    try:
        raw = json.loads(wl_path.read_text(encoding="utf-8"))
        return {f"{s['ticker']}.json" for s in raw.get("stocks", []) if isinstance(s, dict) and s.get("ticker")}
    except Exception:
        return None


def _is_retryable_push_conflict(stderr: str, stdout: str) -> bool:
    combined = f"{stderr}\n{stdout}".lower()
    tokens = (
        "stale info",
        "non-fast-forward",
        "fetch first",
        "cannot lock ref",
        "reference already exists",
        "[rejected]",
    )
    return any(tok in combined for tok in tokens)


def publish_to_data_branch(
    repo_root: Path,
    *,
    market: str,
    remote: str = "origin",
    branch: str = "data",
    run_id: str | None = None,
    push: bool = True,
    max_push_retries: int = 5,
    retry_backoff_base: float = 1.0,
) -> dict[str, object]:
    """Assemble an orphan single-commit tree for `data` and push atomically with CAS retry."""
    market_slug = market.strip().lower()
    if market_slug not in SUPPORTED_MARKETS:
        raise ValueError(f"Unsupported market: {market}")

    attempts = max(1, int(max_push_retries)) if push else 1
    bot_env = {
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", DEFAULT_BOT_NAME),
        "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", DEFAULT_BOT_EMAIL),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", DEFAULT_BOT_NAME),
        "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", DEFAULT_BOT_EMAIL),
    }

    for attempt in range(1, attempts + 1):
        old_commit = _fetch_remote_branch(repo_root, remote, branch)
        old_tree = _get_tree_sha(repo_root, f"{old_commit}^{{tree}}") if old_commit else None
        old_public_data_tree = (
            _get_tree_sha(repo_root, f"{old_commit}:public/data") if old_commit else None
        )
        old_trailers: dict[str, str] = {}
        if old_commit:
            old_msg = _run_git(["show", "-s", "--format=%B", old_commit], cwd=repo_root, check=True).stdout
            old_trailers = parse_commit_trailers(old_msg)

        with tempfile.TemporaryDirectory(prefix="ssr-data-index-") as tmp_dir:
            tmp_index = Path(tmp_dir) / "index"
            idx_env = {"GIT_INDEX_FILE": str(tmp_index)}

            if old_tree:
                _run_git(["read-tree", old_tree], cwd=repo_root, env=idx_env, check=True)
            else:
                # First-ever bootstrap: seed all markets from current working tree.
                _stage_tree_files(repo_root, idx_env, repo_root / "public" / "data", "public/data")
                _stage_tree_files(repo_root, idx_env, repo_root / "state", "state")

            snap_file = repo_root / "public" / "data" / f"{market_slug}.json"
            if snap_file.is_file():
                _stage_file_into_index(repo_root, idx_env, snap_file, f"public/data/{market_slug}.json")

            # Clear stale chart entries only when the local market charts directory is present.
            chart_prefix = f"public/data/charts/{market_slug}"
            charts_dir = repo_root / "public" / "data" / "charts" / market_slug
            allowed_charts = _expected_chart_names(repo_root, market_slug)
            if charts_dir.is_dir():
                # -f is mandatory with --cached on a temporary index: when HEAD (main),
                # old_tree (data branch), and working tree (fresh scan) all differ for a
                # chart file, plain `git rm --cached` refuses with exit 1.
                _run_git(
                    ["rm", "--cached", "-f", "-r", "--ignore-unmatch", "--", chart_prefix],
                    cwd=repo_root,
                    env=idx_env,
                    check=True,
                )
                for chart_file in sorted(charts_dir.glob("*.json")):
                    if allowed_charts is not None and chart_file.name not in allowed_charts:
                        continue
                    _stage_file_into_index(
                        repo_root,
                        idx_env,
                        chart_file,
                        f"{chart_prefix}/{chart_file.name}",
                    )

            state_file = repo_root / "state" / f"{market_slug}_notify_state.json"
            if state_file.is_file():
                _stage_file_into_index(
                    repo_root,
                    idx_env,
                    state_file,
                    f"state/{market_slug}_notify_state.json",
                )

            new_tree = _run_git(["write-tree"], cwd=repo_root, env=idx_env, check=True).stdout.strip()
            new_public_data_tree = _get_tree_sha(repo_root, f"{new_tree}:public/data")

        if old_tree and new_tree == old_tree:
            print(f"No data or state changes for {market_slug}; skipping push to {remote}/{branch}.")
            return {
                "published": False,
                "public_data_changed": False,
                "commit": old_commit,
                "attempts": attempt,
            }

        public_data_changed = (
            old_public_data_tree is None or new_public_data_tree != old_public_data_tree
        )
        cleaned_run_id = str(run_id).strip() if run_id and str(run_id).strip() else ""
        last_public_data_run_id = (
            cleaned_run_id
            if public_data_changed
            else old_trailers.get("last-public-data-run-id", "")
        )
        msg_lines = [
            f"chore({market_slug}): update swing scan snapshot",
            "",
            f"market: {market_slug}",
            f"public-data-changed: {'true' if public_data_changed else 'false'}",
        ]
        if cleaned_run_id:
            msg_lines.append(f"workflow-run-id: {cleaned_run_id}")
        if last_public_data_run_id:
            msg_lines.append(f"last-public-data-run-id: {last_public_data_run_id}")
        if new_public_data_tree:
            msg_lines.append(f"public-data-tree: {new_public_data_tree}")
        commit_msg = "\n".join(msg_lines) + "\n"

        # Orphan commit (no -p parent) keeps the data branch at strictly 1 commit forever.
        new_commit = _run_git(
            ["commit-tree", new_tree, "-m", commit_msg],
            cwd=repo_root,
            env=bot_env,
            check=True,
        ).stdout.strip()

        if not push:
            return {
                "published": True,
                "public_data_changed": public_data_changed,
                "commit": new_commit,
                "attempts": attempt,
            }

        refspec = f"{new_commit}:refs/heads/{branch}"
        if old_commit:
            push_args = [
                "push",
                f"--force-with-lease=refs/heads/{branch}:{old_commit}",
                remote,
                refspec,
            ]
        else:
            push_args = ["push", remote, refspec]
        push_res = _run_git(push_args, cwd=repo_root, check=False)
        if push_res.returncode == 0:
            print(
                f"Published orphan commit {new_commit[:8]} to {remote}/{branch} "
                f"(public_data_changed={public_data_changed}, attempt={attempt})."
            )
            return {
                "published": True,
                "public_data_changed": public_data_changed,
                "commit": new_commit,
                "attempts": attempt,
            }

        if attempt < attempts and _is_retryable_push_conflict(push_res.stderr, push_res.stdout):
            print(
                f"Concurrent push conflict on {remote}/{branch} for {market_slug} "
                f"(attempt {attempt}/{attempts}); re-fetching and retrying...",
                file=sys.stderr,
            )
            if retry_backoff_base > 0:
                time.sleep(retry_backoff_base * attempt + random.uniform(0.0, 0.4))
            continue

        raise subprocess.CalledProcessError(
            push_res.returncode,
            ["git", *push_args],
            output=push_res.stdout,
            stderr=push_res.stderr,
        )


def parse_commit_trailers(message: str) -> dict[str, str]:
    trailers: dict[str, str] = {}
    for line in message.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        if k in (
            "market",
            "public-data-changed",
            "workflow-run-id",
            "last-public-data-run-id",
            "public-data-tree",
        ):
            trailers[k] = val.strip()
    return trailers


def _resolve_deploy_decision(
    repo_root: Path,
    *,
    event_name: str,
    run_id: str | None = None,
    remote: str = "origin",
    branch: str = "data",
    restore_public_data: bool = False,
) -> tuple[bool, str, str]:
    """Resolve (should_deploy, reason, public_data_tree_sha) against one atomic fetch of `data`."""
    commit_sha = _fetch_remote_branch(repo_root, remote, branch)
    public_data_tree = (
        _get_tree_sha(repo_root, f"{commit_sha}:public/data") or ""
        if commit_sha
        else ""
    )
    if event_name != "workflow_run":
        if restore_public_data and commit_sha:
            restore_from_data_branch(
                repo_root,
                remote=remote,
                branch=branch,
                include_state=False,
                commit_sha=commit_sha,
            )
        return True, f"event '{event_name}' always deploys", public_data_tree

    if not commit_sha:
        return False, f"remote branch {remote}/{branch} does not exist", ""

    body = _run_git(["show", "-s", "--format=%B", commit_sha], cwd=repo_root, check=True).stdout
    trailers = parse_commit_trailers(body)
    last_data_run_id = trailers.get("last-public-data-run-id")
    data_changed = trailers.get("public-data-changed", "").lower() == "true"

    if run_id and str(run_id).strip():
        target_id = str(run_id).strip()
        if last_data_run_id != target_id:
            return (
                False,
                f"last public/data update on {branch} belongs to run {last_data_run_id or 'unknown'}, not {target_id}",
                public_data_tree,
            )
        if restore_public_data:
            restore_from_data_branch(
                repo_root,
                remote=remote,
                branch=branch,
                include_state=False,
                commit_sha=commit_sha,
            )
        return (
            True,
            f"detected public/data update on {branch} ({commit_sha[:8]}) for run {target_id}",
            public_data_tree,
        )

    if not data_changed:
        return (
            False,
            f"latest {branch} commit marked public-data-changed=false (state-only update)",
            public_data_tree,
        )

    if restore_public_data:
        restore_from_data_branch(
            repo_root,
            remote=remote,
            branch=branch,
            include_state=False,
            commit_sha=commit_sha,
        )
    return True, f"detected public/data update on {branch} ({commit_sha[:8]})", public_data_tree


def should_deploy_pages(
    repo_root: Path,
    *,
    event_name: str,
    run_id: str | None = None,
    remote: str = "origin",
    branch: str = "data",
    restore_public_data: bool = False,
) -> tuple[bool, str]:
    """Determine whether deploy-pages workflow should proceed, optionally restoring public/data atomically."""
    deploy, reason, _ = _resolve_deploy_decision(
        repo_root,
        event_name=event_name,
        run_id=run_id,
        remote=remote,
        branch=branch,
        restore_public_data=restore_public_data,
    )
    return deploy, reason


def _write_github_output(pairs: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as handle:
        for k, v in pairs.items():
            handle.write(f"{k}={v}\n")


def stamp_pages_assets(html_path: Path, version: str) -> bool:
    """Atomically stamp cache-busting ?v=<version> onto local styles.css & app.js in index.html."""
    ver = version.strip()
    if not _SAFE_VERSION_RE.match(ver):
        raise ValueError(f"Invalid asset version string: {version!r}")
    if not html_path.is_file():
        raise FileNotFoundError(f"HTML file not found: {html_path}")

    original = html_path.read_text(encoding="utf-8")
    matched_assets: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        asset = match.group(1)
        matched_assets.add(asset)
        return f"{asset}?v={ver}"

    updated = _STAMP_ASSET_RE.sub(_replace, original)
    required_assets = {"./assets/styles.css", "./assets/app.js"}
    missing = sorted(required_assets - matched_assets)
    if missing:
        raise RuntimeError(
            f"Missing required local asset reference(s) {missing} in {html_path}"
        )
    if updated == original:
        return False

    fd, tmp_name = tempfile.mkstemp(dir=str(html_path.parent), suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
        os.replace(tmp_path, html_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync scan snapshots with orphan data branch")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_restore = sub.add_parser("restore", help="Restore public/data and state from data branch")
    p_restore.add_argument("--remote", default="origin")
    p_restore.add_argument("--branch", default="data")
    p_restore.add_argument("--no-state", action="store_true")
    p_restore.add_argument("--repo-root", type=Path, default=Path("."))

    p_pub = sub.add_parser("publish", help="Publish updated market data & state to orphan data branch")
    p_pub.add_argument("--market", required=True, choices=SUPPORTED_MARKETS)
    p_pub.add_argument("--remote", default="origin")
    p_pub.add_argument("--branch", default="data")
    p_pub.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    p_pub.add_argument("--no-push", action="store_true")
    p_pub.add_argument("--repo-root", type=Path, default=Path("."))

    p_check = sub.add_parser("check-deploy", help="Check whether deploy-pages should deploy")
    p_check.add_argument("--event-name", required=True)
    p_check.add_argument("--run-id", default="")
    p_check.add_argument("--remote", default="origin")
    p_check.add_argument("--branch", default="data")
    p_check.add_argument("--restore-public-data", action="store_true")
    p_check.add_argument("--repo-root", type=Path, default=Path("."))

    p_stamp = sub.add_parser(
        "stamp-assets",
        help="Stamp ?v=<version> onto styles.css and app.js in public/index.html before Pages upload",
    )
    p_stamp.add_argument("--html", type=Path, default=Path("public/index.html"))
    p_stamp.add_argument("--version", required=True)
    p_stamp.add_argument("--repo-root", type=Path, default=Path("."))

    args = parser.parse_args(argv)
    root = args.repo_root.resolve()

    if args.cmd == "restore":
        restore_from_data_branch(
            root,
            remote=args.remote,
            branch=args.branch,
            include_state=not args.no_state,
        )
        return 0

    if args.cmd == "publish":
        result = publish_to_data_branch(
            root,
            market=args.market,
            remote=args.remote,
            branch=args.branch,
            run_id=args.run_id or None,
            push=not args.no_push,
        )
        _write_github_output(
            {
                "published": "true" if result["published"] else "false",
                "public_data_changed": "true" if result["public_data_changed"] else "false",
            }
        )
        return 0

    if args.cmd == "check-deploy":
        deploy, reason, public_data_tree = _resolve_deploy_decision(
            root,
            event_name=args.event_name,
            run_id=args.run_id or None,
            remote=args.remote,
            branch=args.branch,
            restore_public_data=args.restore_public_data,
        )
        print(f"check-deploy: should_deploy={deploy} tree={public_data_tree[:8] if public_data_tree else '-'} ({reason})")
        _write_github_output(
            {
                "should_deploy": "true" if deploy else "false",
                "public_data_tree": public_data_tree,
            }
        )
        return 0

    if args.cmd == "stamp-assets":
        html_target = args.html if args.html.is_absolute() else (root / args.html)
        changed = stamp_pages_assets(html_target, version=args.version)
        print(f"stamp-assets: html={html_target} version={args.version} changed={changed}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
