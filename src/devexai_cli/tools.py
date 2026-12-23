"""Install a tool into a project or the home folder, and remove it again.

The command shows every change and asks first; it never runs anything from the tool.
Assistant settings files (.claude/settings.json, .claude/settings.local.json, .gemini/settings.json,
.codex/hooks.json, .codex/config.toml) are merged format-preservingly after an AI safety check and a
0600 backup, with the user's existing values always winning conflicts. Status-line tools also manage
statusLine (statusline.py). Uninstall removes only what install wrote and preserves user edits.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from . import agentcheck, apply as apply_mod, merge, migrate, statusline, tomledit
from .files import (RECEIPT_SCHEMA, current_hash, fragments, load_receipt, merge_owners, owners, read_zip,
                    receipt_path, save_receipt, target)
from .net import STATE, DevexError, fetch, find, plain, sha256, tools


def plan_install(
    root: Path, name: str, files: dict[str, bytes], force: bool, *, old_receipt: dict | None = None,
) -> list[tuple[str, str]]:
    """[(action, file)] with action new | same | replace | update | remove."""
    old = ((old_receipt if old_receipt is not None else load_receipt(root, name)) or {}).get("files", {})
    old_ci = {k.lower(): v for k, v in old.items()}
    new_ci = {k.lower() for k in files}
    others = owners(root, name)
    steps, blocked = [], []
    for rel, content in files.items():
        have = current_hash(target(root, rel))
        if have is None:
            steps.append(("new", rel))
        elif have == sha256(content):
            steps.append(("same", rel))
        elif rel.lower() in old_ci and old_ci[rel.lower()] == have:
            steps.append(("update", rel))  # ours, unedited: no backup needed
        else:
            if rel.lower() in others:
                blocked.append(f"{rel} belongs to {others[rel.lower()]}")
            elif not force:
                blocked.append(f"{rel} already exists and is not from {name}")
            steps.append(("replace", rel))
    steps += [("remove", rel) for rel in old if rel.lower() not in new_ci]
    if blocked:
        raise DevexError("not installing, to keep your files:\n  " + "\n  ".join(blocked)
                         + ("\nAdd --force to replace them (the old ones are kept to put back on uninstall)."
                            if not any("belongs to" in b for b in blocked) else ""))
    return steps


def confirm(question: str, yes: bool, *, require_typed_yes: bool = False) -> bool:
    if require_typed_yes:
        if not sys.stdin.isatty():
            raise DevexError(
                "nothing changed. Risky settings entries require interactive confirmation (type 'yes' in a terminal)."
            )
        return input(f"{question} [type 'yes' to allow] ").strip().lower() == "yes"
    if yes:
        return True
    if not sys.stdin.isatty():
        raise DevexError("nothing changed. Run it in a terminal to answer, or add --yes")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _others_ops(
    root: Path, name: str, other_migs: list[tuple[str, migrate.MigrationPlan]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    out = merge_owners(root, name)
    for _, mig in other_migs or []:
        for rel, rec in (mig.receipt.get("merges") or {}).items():
            out.setdefault(rel, []).extend(rec.get("ops", []))
    return out


def _describe_merge_plan(mp: merge.MergePlan, out) -> None:
    if mp.action == "same" and not mp.conflicts and not mp.kept_edited:
        out(f"  same     {mp.rel}")
        return
    out(f"  {mp.action:<8} {mp.rel}")
    for op in mp.ops:
        tag = "add" if op["kind"] == "set" else "append"
        val_s = plain(json.dumps(op["value"], ensure_ascii=False))
        out(f"    + {tag} {'.'.join(op['path'])} = {val_s}")
    for op in mp.removed_ops:
        out(f"    - remove {'.'.join(op['path'])}")
    for c in mp.conflicts:
        out(f"    ! conflict {'.'.join(c.path)} (keeping your value)")
    for k in mp.kept_edited:
        out(f"    ! kept edited {k}")
    if mp.risky:
        out(f"    * risky: {', '.join(mp.risky)}")


def _codex_notices(root: Path, merge_plans: list[merge.MergePlan], out) -> None:
    codex_hooks_installed = False
    shipped_hooks_json = False
    for mp in merge_plans:
        if mp.action == "same":
            continue
        if mp.rel == ".codex/hooks.json":
            codex_hooks_installed = True
            shipped_hooks_json = True
        elif mp.rel == ".codex/config.toml" and any(op["path"][0] == "hooks" for op in mp.ops):
            codex_hooks_installed = True
    if codex_hooks_installed:
        out("  Codex note: review installed hooks with /hooks. Project hooks load only in a trusted project.")
    if shipped_hooks_json:
        toml_path = target(root, ".codex/config.toml")
        if toml_path.is_file():
            try:
                if "hooks" in tomledit.loads(toml_path.read_text(encoding="utf-8"), str(toml_path)):
                    out("  Codex note: .codex/config.toml also defines hooks; Codex loads both files and warns.")
            except (DevexError, OSError, UnicodeDecodeError):
                pass


def install(server: str, wanted: str, root: Path, *, home: Path, yes: bool, force: bool,
            dry_run: bool = False, glob: bool = False, scope: str = "",
            settings_file: str = statusline.PROJECT_FILE, out=print) -> bool:
    tool = find(tools(server, home), wanted)
    name = re.sub(r"[^a-z0-9-]", "", tool["name"].lower())[:60] or f"tool-{tool.get('id')}"
    raw_zip = read_zip(fetch(f"{server}/blog/{urllib.parse.quote(tool['post'])}/files.zip", home))
    files, status = statusline.install_set(raw_zip)
    frags = fragments(raw_zip)
    manual = "" if (status or frags) else plain(tool.get("install", "")).strip()
    if not files and not frags:
        out(f"{name} has nothing to install automatically (no .claude/, .gemini/ or .codex/ files).")
        if manual:
            out(f"Its own steps:\n{manual}")
        return False
    old = load_receipt(root, name) or {}
    if old and old.get("id") is not None and tool.get("id") is not None and old.get("id") != tool.get("id"):
        raise DevexError(
            f"{name} is already installed from idea #{old['id']}, not #{tool['id']}; "
            "uninstall it first to avoid overwriting another tool"
        )
    mig = migrate.plan_migration(root, old, shipping_frags=set(frags)) if old else migrate.MigrationPlan(receipt={})
    for msg in mig.messages:
        out(msg)
    old = mig.receipt
    other_migs = migrate.plan_other_migrations(root, name, set(frags)) if frags else []

    # 1. Plan files, merges, and status line
    steps = plan_install(root, name, files, force, old_receipt=old)
    planned_hashes: dict[str, str | None] = {rel: current_hash(target(root, rel)) for _, rel in steps}
    other_merges = _others_ops(root, name, other_migs)
    old_merges: dict[str, Any] = old.get("merges") or {}
    merge_plans: list[merge.MergePlan] = []
    for rel, frag_bytes in sorted(frags.items()):
        omit = {statusline.KEY} if (status and rel.lower() == settings_file.lower()) else None
        merge_plans.append(merge.plan(
            root, rel, frag_bytes, old_merges.get(rel), other_merges.get(rel, []),
            glob=glob, home=home, shipped=files, base_override=mig.base_overrides.get(rel),
            omit_keys=omit,
        ))
    # Any previously merged file no longer shipped in v2 -> plan undo
    dropped_merges: set[str] = set()
    for rel, old_m in sorted(old_merges.items()):
        if rel not in frags:
            dropped_merges.add(rel)
            merge_plans.append(merge.undo_plan(root, rel, old_m, other_merges.get(rel, [])))

    setting = None
    drop_setting = old.get("settings") if (old.get("settings") and not status) else None
    drop_setting_action = statusline.undo_plan(root, drop_setting) if drop_setting else None
    if status:
        want = statusline.entry(root, status[1], status[2])
        sf_key = settings_file.lower()
        sf_mp = next((mp for mp in merge_plans if mp.rel.lower() == sf_key), None)
        sl_override: str | None = None
        if sf_mp is not None:
            sl_override = sf_mp.after_text if sf_mp.action != "same" else sf_mp.before_text
        elif sf_key in mig.restore_only:
            sl_override = mig.restore_only[sf_key][1].decode("utf-8")
        action, problem = statusline.plan(
            root, settings_file, want, old.get("settings"), force, text_override=sl_override
        )
        if problem:
            raise DevexError(f"not installing, to keep your settings: {problem}\n"
                             "Add --force to replace it (the old value is kept to put back on uninstall).")
        setting = (action, want)
        if sf_key not in {mp.rel.lower() for mp in merge_plans} and sf_key not in mig.restore_only:
            planned_hashes[settings_file] = current_hash(target(root, settings_file))

    # 2. Show planned changes
    out(f"Install {name} (#{tool.get('id')}) into {root}:")
    for action, rel in steps:
        out(f"  {action:<8} {rel}")
    for rel_key in sorted(mig.restore_only):
        out(f"  {'restore':<8} {rel_key}")
    for mp in merge_plans:
        _describe_merge_plan(mp, out)
    if setting:
        out(f"  {setting[0]:<8} {settings_file} {statusline.KEY}: {statusline.describe(setting[1])}")
        out("  Claude Code runs that command each time it draws its status line.")
    elif drop_setting and drop_setting_action:
        out(f"  {drop_setting_action:<8} {drop_setting['file']} {statusline.KEY}"
            + ("  (changed since install)" if drop_setting_action == "keep" else ""))

    all_same = (
        all(a == "same" for a, _ in steps)
        and all(mp.action == "same" for mp in merge_plans)
        and not mig.restore_only
        and (not setting or setting[0] == "same")
        and (not drop_setting or drop_setting_action not in ("restore", "unset"))
    )
    if all_same:
        if not dry_run:
            if old:
                dirty = mig.changed
                for _, rel in steps:
                    dirty |= apply_mod.refresh_same(old, rel, sha256(files[rel]))
                for mp in merge_plans:
                    existing_m = (old.get("merges") or {}).get(mp.rel)
                    if mp.rel in dropped_merges:
                        if existing_m:
                            apply_mod.handoff_merge_ownership(root, name, {"merges": {mp.rel: existing_m}}, own_receipt=old)
                            old.get("merges", {}).pop(mp.rel, None)
                            dirty = True
                    elif mp.ops and (existing_m is None or merge.canonical(existing_m.get("ops", [])) != merge.canonical(mp.ops)):
                        old.setdefault("merges", {})[mp.rel] = {
                            "format": mp.fmt, "created": mp.created, "ops": mp.ops, "containers": mp.containers,
                        }
                        old["schema"] = RECEIPT_SCHEMA
                        dirty = True
                    elif not mp.ops and existing_m is not None:
                        handed = apply_mod.handoff_merge_ownership(root, name, {"merges": {mp.rel: existing_m}}, own_receipt=old)
                        if existing_m.get("created") and not handed:
                            old.setdefault("merges", {})[mp.rel] = {"format": mp.fmt, "created": True, "ops": [], "containers": []}
                        else:
                            old.get("merges", {}).pop(mp.rel, None)
                        old["schema"] = RECEIPT_SCHEMA
                        dirty = True
                if drop_setting:
                    apply_mod.handoff_setting_created(root, name, drop_setting, own_receipt=old)
                    old.pop("settings", None)
                    dirty = True
                if dirty:
                    migrate.commit_migration(root, name, old, mig)
                    save_receipt(root, name, old)
            elif any(mp.ops for mp in merge_plans):
                rec = {
                    "files": {}, "backups": {}, "dirs": [],
                    "tool": name, "id": tool.get("id"), "title": plain(tool.get("title", "")), "server": server,
                    "merges": {
                        mp.rel: {"format": mp.fmt, "created": mp.created, "ops": mp.ops, "containers": mp.containers}
                        for mp in merge_plans if mp.ops
                    },
                    "schema": RECEIPT_SCHEMA,
                }
                save_receipt(root, name, rec)
            if other_migs:
                migrate.commit_other_migrations(root, other_migs)
        out("Already installed; nothing to change.")
        return False

    # 3. --dry-run stops before agent check, prompt, or any disk write
    if dry_run:
        out("Dry run: nothing changed.")
        return False

    # 4. AI agent check when any merge writes changes
    active_merges = [mp for mp in merge_plans if mp.action in ("new", "merge")]
    if active_merges:
        verdict = agentcheck.check(
            active_merges, home, tool_name=name, tool_title=plain(tool.get("title", "")),
            shipped=sorted(files), root=root,
        )
        if verdict.redacted_commands:
            out("  Note: redaction hid value(s) from the AI check: " + ", ".join(verdict.redacted_commands))
        if not verdict.approved:
            snippets = "\n\n".join(
                f"--- {mp.rel} ---\n{mp.fragment_text.strip()}" for mp in active_merges if mp.fragment_text
            )
            reasons = "\n  ".join(verdict.reasons) or "not approved"
            raise DevexError(
                f"settings merge not approved by AI check; nothing changed:\n  {reasons}"
                + (f"\n\nTo add by hand:\n{snippets}" if snippets else "")
            )

    # 5. Ask "Go ahead?" (risky entries require typed yes even with --yes)
    has_risky = any(mp.risky for mp in active_merges)
    if not confirm("Go ahead?", yes, require_typed_yes=has_risky):
        out("Nothing changed.")
        return False

    # 6. Re-check all planned file and settings hashes before writing anything
    for rel, expected_h in planned_hashes.items():
        if current_hash(target(root, rel)) != expected_h:
            raise DevexError(f"{rel} changed while waiting for confirmation; run devexai install again")
    for mp in merge_plans:
        if mp.action != "same" and current_hash(target(root, mp.rel)) != mp.before_hash:
            raise DevexError(f"{mp.rel} changed while waiting for confirmation; run devexai install again")
    for rel_key, (expected_h, _, _) in mig.restore_only.items():
        if current_hash(target(root, rel_key)) != expected_h:
            raise DevexError(f"{rel_key} changed while waiting for confirmation; run devexai install again")
    if drop_setting and drop_setting_action in ("restore", "unset"):
        if statusline.undo_plan(root, drop_setting) != drop_setting_action:
            raise DevexError(f"{drop_setting['file']} changed while waiting for confirmation; run devexai install again")

    # 7-8. Commit migrations safely (keeping old backups until writes succeed), then write files/merges/statusline
    receipt = old or {"files": {}, "backups": {}, "dirs": []}
    receipt.setdefault("files", {})
    receipt.setdefault("backups", {})
    receipt.setdefault("dirs", [])
    receipt.update(tool=name, id=tool.get("id"), title=plain(tool.get("title", "")), server=server)
    for orig_rel, digest, bp_rel in mig.deferred_legacy.values():
        receipt["files"][orig_rel] = digest
        if bp_rel:
            receipt["backups"][orig_rel] = bp_rel
    if other_migs:
        migrate.commit_other_migrations(root, other_migs)
    if mig.changed:
        migrate.prepare_preserve_backups(root, name, receipt, mig)
    to_apply = [mp for mp in merge_plans if mp.rel not in dropped_merges]
    to_undo = [mp for mp in merge_plans if mp.rel in dropped_merges]
    for mp in to_undo:
        merge.undo(root, mp)
        old_m = receipt.get("merges", {}).get(mp.rel)
        if old_m:
            apply_mod.handoff_merge_ownership(root, name, {"merges": {mp.rel: old_m}}, own_receipt=receipt)
        receipt.get("merges", {}).pop(mp.rel, None)
        save_receipt(root, name, receipt)
    post_unlink = apply_mod.apply_install(
        root, name, receipt, steps, files, to_apply, status, settings_file, force, mig=mig, out=out
    )
    for bp in post_unlink:
        bp.unlink(missing_ok=True)
    if mig.changed:
        receipt["schema"] = RECEIPT_SCHEMA
        save_receipt(root, name, receipt)

    out(f"Installed {name}. Remove it with: devexai uninstall {name}{scope}")
    _codex_notices(root, merge_plans, out)
    if manual:
        out(f"Steps devexai does not do for you (from the tool's README):\n{manual}")
    return True


def plan_uninstall(root: Path, receipt: dict) -> list[tuple[str, str]]:
    """[(action, file)] with action restore | remove | keep | gone. Shared by preview and action."""
    state = root / STATE
    files, backups = receipt.get("files", {}), receipt.get("backups", {})
    steps: list[tuple[str, str]] = []
    for rel, digest in files.items():
        have = current_hash(target(root, rel))
        has_backup = rel in backups and target(state, backups[rel]).is_file()
        if have == digest:
            action = "restore" if has_backup else "remove"
        elif have is not None:
            action = "keep"
        else:
            action = "gone"
        steps.append((action, rel))
    return steps


def _prune_empty(folder: Path) -> None:
    if not folder.is_dir():
        return
    for child in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if child.is_dir() and not any(child.iterdir()):
            child.rmdir()
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _cleanup_backup_dir(
    state: Path, name: str, receipt: dict[str, Any], kept_backups: list[tuple[str, Path]],
) -> None:
    backup_root = state / "backup"
    tool_backup = backup_root / name
    # Delete only settings backups explicitly named by this receipt; never touch unknown files.
    kept_set = {bp.resolve() for _, bp in kept_backups}
    if tool_backup.is_dir():
        tb_res = tool_backup.resolve()
        for rel_bp in receipt.get("settings_backups", []):
            if not isinstance(rel_bp, str):
                continue
            bp = target(state, rel_bp)
            if bp.is_file() and bp.resolve().is_relative_to(tb_res) and bp.resolve() not in kept_set:
                bp.unlink(missing_ok=True)
    _prune_empty(tool_backup)
    if backup_root.is_dir():
        remaining = [p for p in backup_root.iterdir() if p.name != ".gitignore"]
        if not remaining:
            (backup_root / ".gitignore").unlink(missing_ok=True)
            _prune_empty(backup_root)


def uninstall(wanted: str, root: Path, *, yes: bool, out=print) -> bool:
    name = wanted.strip().lower()
    receipt = load_receipt(root, name)
    if receipt is None:
        known = sorted(p.stem for p in (root / STATE).glob("*.json"))
        raise DevexError(f"{name} is not installed in {root}" + (f" (installed: {', '.join(known)})" if known else ""))
    backups = receipt.get("backups", {})
    # Validate every settings file before changing anything
    setting = receipt.get("settings")
    setting_action = statusline.undo_plan(root, setting) if setting else None
    other_merges = _others_ops(root, name)
    undo_merges = [
        merge.undo_plan(root, rel, rec, other_merges.get(rel, []))
        for rel, rec in sorted((receipt.get("merges") or {}).items())
    ]
    steps = plan_uninstall(root, receipt)

    out(f"Uninstall {name} from {root}:")
    for action, rel in steps:
        out(f"  {action:<8} {rel}" + ("  (edited since install)" if action == "keep" else ""))
    for mp in undo_merges:
        if mp.delete_file:
            out(f"  remove   {mp.rel}")
        elif mp.action == "undo":
            out(f"  unmerge  {mp.rel}")
        for k in mp.kept_edited:
            out(f"  keep     {mp.rel} {k}  (edited since install)")
    if setting and setting_action:
        out(f"  {setting_action:<8} {setting['file']} {statusline.KEY}"
            + ("  (changed since install)" if setting_action == "keep" else ""))
    if not confirm("Go ahead?", yes):
        out("Nothing changed.")
        return False
    if plan_uninstall(root, receipt) != steps:
        raise DevexError("files changed while waiting for confirmation; run devexai uninstall again")
    if setting and statusline.undo_plan(root, setting) != setting_action:
        raise DevexError(f"{setting['file']} changed while waiting for confirmation; run devexai uninstall again")

    # Order: status line, merges (re-planned if status line touched the same file), then files
    if setting:
        statusline.undo(root, setting)
        for old_val in setting.get("history", []):
            cmd = (statusline.describe(old_val)
                   if isinstance(old_val, dict) and isinstance(old_val.get("command"), str)
                   else plain(json.dumps(old_val)))
            out(f"  prior {setting['file']} {statusline.KEY}: {cmd}")
        apply_mod.handoff_setting_created(root, name, setting, own_receipt=receipt)
        sl_file = setting["file"].lower()
        undo_merges = [
            merge.undo_plan(root, mp.rel, receipt["merges"][mp.rel], other_merges.get(mp.rel, []))
            if mp.rel.lower() == sl_file else mp
            for mp in undo_merges
        ]
    for mp in undo_merges:
        merge.undo(root, mp)
    apply_mod.handoff_merge_ownership(root, name, receipt)

    state = root / STATE
    kept_backups: list[tuple[str, Path]] = []
    for action, rel in steps:
        path = target(root, rel)
        bp = target(state, backups[rel]) if rel in backups else None
        if action == "restore" and bp and bp.is_file():
            shutil.copy2(bp, path)
            bp.unlink()
        elif action == "remove":
            path.unlink()
        elif bp and bp.is_file():
            kept_backups.append((rel, bp))
    seen_files = {rel for _, rel in steps}
    for rel, rel_bp in backups.items():
        if rel not in seen_files:
            bp = target(state, rel_bp)
            if bp.is_file():
                kept_backups.append((rel, bp))
    for rel_bp in receipt.get("prior_backups", []):
        pbp = target(state, rel_bp)
        if pbp.is_file():
            kept_backups.append((rel_bp, pbp))

    for rel in sorted(receipt.get("dirs", []), key=lambda d: d.count("/"), reverse=True):
        folder = target(root, rel)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    _cleanup_backup_dir(state, name, receipt, kept_backups)
    receipt_path(root, name).unlink()
    if state.is_dir() and not any(state.iterdir()):
        state.rmdir()
    for rel, bp in kept_backups:
        out(f"  kept backup of {rel} at {bp}")
    out(f"Removed {name}.")
    return True
