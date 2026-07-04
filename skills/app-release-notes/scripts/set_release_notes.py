#!/usr/bin/env python3
"""set_release_notes.py — set the App Store "What's New" (release notes) text for
a version across its localized locales, via the `asc` CLI.

Vendor-neutral: works for any App Store app you can reach with `asc`. Auth is
whatever your `asc` CLI is already configured with (`asc auth ...`); this script
shells out to `asc` and never touches credentials itself.

Two subcommands:
  list  — resolve the editable version and print each active locale's current
          What's New. With --emit-json it prints a {locale: text} scaffold you
          can fill in and pass back to `set --notes-file`.
  set   — write What's New per locale, then verify by reading each value back.

This script never translates — it applies exactly the text you give it. Release
notes render in each store's own language, so to localize, have your agent
translate the source notes into every active locale and pass them together via
--notes-file (a {locale: text} JSON map). Only the `whatsNew` field is touched;
the marketing Description, keywords, and URLs are left untouched.
"""

import argparse
import json
import subprocess
import sys

# App Store version states in which metadata (incl. What's New) is editable.
EDITABLE_STATES = {
    "PREPARE_FOR_SUBMISSION",
    "DEVELOPER_REJECTED",
    "REJECTED",
    "METADATA_REJECTED",
    "INVALID_BINARY",
}


def run_asc(args, profile=None):
    """Run `asc <args> --output json` and return the parsed JSON object."""
    cmd = ["asc"]
    if profile:
        cmd += ["--profile", profile]  # global flag: must precede the subcommand
    cmd += list(args) + ["--output", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"asc failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"asc returned non-JSON output:\n{proc.stdout}") from e


def resolve_app_id(app, profile=None):
    """Accept a numeric App Store app id or a bundle id; return the numeric id."""
    if app.isdigit():
        return app
    data = run_asc(["apps", "list"], profile).get("data", [])
    matches = [a for a in data if a.get("attributes", {}).get("bundleId") == app]
    if not matches:
        raise SystemExit(f"error: no app found with bundle id {app!r}")
    return matches[0]["id"]


def resolve_version(app_id, platform, profile=None):
    """Find the single editable version for the app+platform. Errors if 0 or >1
    so the caller can disambiguate with an explicit --version."""
    data = run_asc(["versions", "list", "--app", app_id], profile).get("data", [])
    editable = [
        v
        for v in data
        if v["attributes"].get("appStoreState") in EDITABLE_STATES
        and (platform is None or v["attributes"].get("platform") == platform)
    ]
    if not editable:
        raise SystemExit(
            "error: no editable version found "
            f"(need one in {sorted(EDITABLE_STATES)}). "
            "Create a new version in App Store Connect first."
        )
    if len(editable) > 1:
        listing = "\n".join(
            f"  {v['id']}  {v['attributes'].get('versionString')}  "
            f"{v['attributes'].get('appStoreState')}"
            for v in editable
        )
        raise SystemExit(
            "error: multiple editable versions — pass --version explicitly:\n" + listing
        )
    return editable[0]["id"], editable[0]["attributes"].get("versionString")


def list_locales(version_id, profile=None):
    """Return [{id, locale, whatsNew}] for every active locale on the version."""
    data = run_asc(
        ["localizations", "list", "--version", version_id, "--paginate"], profile
    ).get("data", [])
    return [
        {
            "id": it["id"],
            "locale": it["attributes"].get("locale"),
            "whatsNew": it["attributes"].get("whatsNew"),
        }
        for it in data
    ]


def update_locale(version_id, locale, text, profile=None):
    """Set What's New for one locale; return the value the API reads back."""
    out = run_asc(
        [
            "localizations",
            "update",
            "--version",
            version_id,
            "--locale",
            locale,
            "--whats-new",
            text,
        ],
        profile,
    )
    data = out.get("data", out)
    return (data.get("attributes") or {}).get("whatsNew")


def _print_table(rows):
    """rows: list of (locale, text). Prints a compact, newline-safe table."""
    width = max((len(r[0]) for r in rows), default=6)
    for locale, text in rows:
        shown = (text or "").replace("\n", " ⏎ ")
        print(f"  {locale.ljust(width)}  {shown}")


def cmd_list(args):
    app_id = resolve_app_id(args.app, args.profile) if args.app else None
    if args.version:
        version_id, version_str = args.version, "?"
    else:
        version_id, version_str = resolve_version(app_id, args.platform, args.profile)
    locales = list_locales(version_id, args.profile)
    print(f"version {version_str}  ({version_id})  — {len(locales)} active locale(s)\n")
    _print_table([(l["locale"], l["whatsNew"]) for l in locales])
    if args.emit_json:
        scaffold = {l["locale"]: (l["whatsNew"] or "") for l in locales}
        print("\n--- notes-file scaffold (edit, then `set --notes-file`) ---")
        print(json.dumps(scaffold, ensure_ascii=False, indent=2))


def _resolve_notes(args, active_locales):
    """Build {locale: text} from the mutually-exclusive note sources."""
    if args.notes_file:
        with open(args.notes_file, encoding="utf-8") as f:
            notes = json.load(f)
        if not isinstance(notes, dict):
            raise SystemExit("error: --notes-file must be a JSON object {locale: text}")
    elif args.notes is not None and args.all:
        notes = {loc: args.notes for loc in active_locales}
    elif args.notes is not None and args.locale:
        notes = {loc: args.notes for loc in args.locale.split(",")}
    else:
        raise SystemExit(
            "error: provide notes via --notes-file, or --notes with --all, "
            "or --notes with --locale <a,b>"
        )
    unknown = [loc for loc in notes if loc not in active_locales]
    if unknown:
        raise SystemExit(
            f"error: locale(s) {unknown} are not active on this version.\n"
            f"active: {sorted(active_locales)}\n"
            "Use the exact ASC form (zh-Hans not zh-Hans-CN, de-DE not de), "
            "or create the locale first: asc localizations create --version <id> --locale <l>"
        )
    return notes


def cmd_set(args):
    app_id = resolve_app_id(args.app, args.profile) if args.app else None
    if args.version:
        version_id, version_str = args.version, "?"
    else:
        version_id, version_str = resolve_version(app_id, args.platform, args.profile)

    active = {l["locale"]: l["whatsNew"] for l in list_locales(version_id, args.profile)}
    notes = _resolve_notes(args, set(active))

    print(f"version {version_str}  ({version_id})\n")
    if args.dry_run:
        print("DRY RUN — no writes. Planned changes:\n")
        _print_table([(loc, notes[loc]) for loc in notes])
        return

    for loc, text in notes.items():
        update_locale(version_id, loc, text, args.profile)

    # Verify by reading everything back.
    after = {l["locale"]: l["whatsNew"] for l in list_locales(version_id, args.profile)}
    mismatched = [loc for loc, text in notes.items() if after.get(loc) != text]
    print("Result (verified by read-back):\n")
    _print_table([(loc, after.get(loc)) for loc in notes])
    if mismatched:
        raise SystemExit(f"\nerror: verification failed for {mismatched}")
    print(f"\n✅ set What's New on {len(notes)} locale(s).")


def main():
    p = argparse.ArgumentParser(description="Set App Store What's New across locales.")
    p.add_argument("--profile", help="asc credential profile (for multiple ASC keys)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_target(sp):
        sp.add_argument("--app", help="App Store app id or bundle id (omit if --version given)")
        sp.add_argument("--version", help="App Store version id (skips auto-resolution)")
        sp.add_argument("--platform", default="IOS", help="IOS (default) | MAC_OS | TV_OS")

    lp = sub.add_parser("list", help="Show current What's New per active locale.")
    add_target(lp)
    lp.add_argument("--emit-json", action="store_true", help="Also print a notes-file scaffold")
    lp.set_defaults(func=cmd_list)

    st = sub.add_parser("set", help="Set What's New per locale, then verify.")
    add_target(st)
    st.add_argument("--notes-file", help="JSON {locale: text} — the localized notes")
    st.add_argument("--notes", help="Literal text (use with --all or --locale)")
    st.add_argument("--all", action="store_true", help="Apply --notes to every active locale")
    st.add_argument("--locale", help="Comma-separated locales for --notes")
    st.add_argument("--dry-run", action="store_true", help="Show planned changes, write nothing")
    st.set_defaults(func=cmd_set)

    args = p.parse_args()
    try:
        args.func(args)
    except (RuntimeError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
