#!/usr/bin/env python3
"""Interactive CLI to inspect and set initial game state against a running MYLC Bot server."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
from typing import Any
import urllib.error
import urllib.request

CHURCH_TIERS: dict[int, tuple[str, int]] = {
    0: ("Home Church", 50),
    1: ("Family Church", 500),
    2: ("Mega Church", 10000),
    3: ("Giga Church", 10000000),
}


class CancelFlow(Exception):
    """Raised when the user cancels an interactive prompt flow."""


class ApiError(Exception):
    """Raised on HTTP or connection errors talking to the Admin API."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def load_env_file(env_path: Path) -> dict[str, str]:
    """Parse key=value pairs from a .env file without external dependencies."""
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def format_pop(value: float) -> str:
    """Format population cleanly without trailing .0 for whole numbers."""
    rounded = round(value)
    if abs(value - rounded) < 1e-9:
        return f"{rounded:,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def tier_label(level: int) -> str:
    """Format a church level with its human-readable tier name."""
    name, _ = CHURCH_TIERS.get(level, ("Unknown", 0))
    return f"{level}: {name}"


def group_sort_key(group: dict[str, Any]) -> tuple[int, int, str]:
    """Sort numbered groups naturally (Group 1 < Group 2 < ...), then alphabetically."""
    name = str(group.get("name", ""))
    parts = name.rsplit(" ", 1)
    if parts[-1].isdigit():
        return (0, int(parts[-1]), name.lower())
    return (1, 0, name.lower())


class ApiClient:
    """Lightweight stdlib HTTP client for the MYLC Bot Admin API."""

    def __init__(self, base_url: str, admin_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_key = admin_key

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        require_auth: bool = True,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers: dict[str, str] = {"Accept": "application/json"}
        data: bytes | None = None

        if require_auth:
            if not self.admin_key:
                raise ApiError(
                    "SECRET_KEY is not set. Pass --key <SECRET_KEY> or configure SECRET_KEY in .env.",
                    status_code=403,
                )
            headers["X-Admin-Key"] = self.admin_key

        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            detail = body
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and "detail" in parsed:
                    detail = str(parsed["detail"])
            except Exception:
                pass
            if exc.code == 403:
                raise ApiError(
                    f"Authentication failed (HTTP 403): {detail}\n"
                    "Check that SECRET_KEY in .env (or --key) matches the running container.",
                    status_code=403,
                )
            raise ApiError(f"API error (HTTP {exc.code}): {detail}", status_code=exc.code)
        except (urllib.error.URLError, OSError) as exc:
            raise ApiError(
                f"Could not connect to {self.base_url} ({exc}).\n"
                "Check that the container is up ('docker compose ps') and verify --host / --port."
            )

    def health_check(self) -> dict[str, Any]:
        return self.request("GET", "/", require_auth=False)

    def list_groups(self) -> list[dict[str, Any]]:
        groups = self.request("GET", "/admin/groups", require_auth=False)
        return sorted(groups, key=group_sort_key)

    def update_group(self, group_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self.request("PATCH", f"/admin/groups/{group_id}", payload=payload)

    def set_initial_state(
        self, groups: list[dict[str, Any]], reset_progress: bool
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/admin/initial-state",
            payload={"groups": groups, "reset_progress": reset_progress},
        )

    def reseed(self) -> dict[str, Any]:
        return self.request("POST", "/admin/reseed", payload={})


def prompt_text(prompt: str, allow_quit: bool = True) -> str:
    """Read trimmed input from stdin, optionally raising CancelFlow on 'q'."""
    raw = input(prompt).strip()
    if allow_quit and raw.lower() == "q":
        raise CancelFlow()
    return raw


def prompt_yes_no(prompt: str, default: bool = False) -> bool:
    """Ask a y/n question with a default choice."""
    while True:
        raw = input(prompt).strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("  Please enter 'y' or 'n'.")


def prompt_population(prompt: str, default: float | None = None) -> float:
    """Prompt for a finite non-negative population value."""
    while True:
        raw = prompt_text(prompt)
        if not raw and default is not None:
            return float(default)
        if not raw:
            print("  Please enter a number (or 'q' to cancel).")
            continue
        try:
            val = float(raw.replace(",", ""))
        except ValueError:
            print("  Invalid number. Enter a non-negative value (e.g. 10 or 150), or 'q' to cancel.")
            continue
        if not math.isfinite(val) or val < 0:
            print("  Population must be a finite number >= 0.")
            continue
        return val


def prompt_church_level(prompt: str, default: int) -> int:
    """Prompt for a church level in {0, 1, 2, 3}."""
    while True:
        raw = prompt_text(prompt)
        if not raw:
            return default
        try:
            val = int(raw)
        except ValueError:
            print("  Invalid integer. Enter 0, 1, 2, or 3 (or 'q' to cancel).")
            continue
        if val not in CHURCH_TIERS:
            print("  Church level must be 0, 1, 2, or 3.")
            continue
        return val


def print_groups_table(groups: list[dict[str, Any]]) -> None:
    """Display the current groups table."""
    if not groups:
        print("\n  (No groups found in database.)\n")
        return

    name_w = max(len("Group"), max(len(str(g["name"])) for g in groups))
    pop_w = max(len("Population"), max(len(format_pop(float(g["population"]))) for g in groups))
    lvl_w = max(len("Church Level"), max(len(tier_label(int(g.get("church_level", 0)))) for g in groups))

    print()
    print(f"  {'ID':>3}  {'Group':<{name_w}}  {'Population':>{pop_w}}  {'Church Level':<{lvl_w}}")
    print(f"  {'-' * 3}  {'-' * name_w}  {'-' * pop_w}  {'-' * lvl_w}")
    for g in groups:
        lvl = int(g.get("church_level", 0))
        pop_str = format_pop(float(g["population"]))
        print(f"  {g['id']:>3}  {g['name']:<{name_w}}  {pop_str:>{pop_w}}  {tier_label(lvl):<{lvl_w}}")
    print()


def occupancy_warnings(rows: list[tuple[str, float, int]]) -> list[str]:
    """Return warning lines for any group whose population exceeds its church tier max occupancy."""
    warnings: list[str] = []
    for name, pop, church_level in rows:
        tier_name, max_occ = CHURCH_TIERS.get(church_level, ("Unknown", 0))
        if pop > max_occ:
            warnings.append(
                f"  ! {name}: population {format_pop(pop)} exceeds {tier_name} "
                f"(Level {church_level}) max occupancy of {max_occ:,}."
            )
    return warnings


def print_warnings_if_any(rows: list[tuple[str, float, int]]) -> None:
    warnings = occupancy_warnings(rows)
    if warnings:
        print("\n  Occupancy warnings (further upgrades will cap unless church level is raised):")
        for line in warnings:
            print(line)


def flow_set_all_step_by_step(client: ApiClient, groups: list[dict[str, Any]]) -> None:
    """Prompt for initial population for every group one by one."""
    if not groups:
        print("  No groups available to update.")
        return

    print("\nEnter initial population for each group.")
    print("Press Enter to keep current value, or type 'q' to return to menu.\n")

    proposed: list[tuple[dict[str, Any], float]] = []
    for g in groups:
        cur_pop = float(g["population"])
        new_pop = prompt_population(
            f"  {g['name']} [current: {format_pop(cur_pop)}]: ",
            default=cur_pop,
        )
        proposed.append((g, new_pop))

    reset_progress = prompt_yes_no(
        "\nAlso reset game progress (upgrades/hints/quiz)? [y/N]: ",
        default=False,
    )

    changes = [
        (g, new_pop)
        for g, new_pop in proposed
        if abs(new_pop - float(g["population"])) > 1e-9
    ]
    if not changes and not reset_progress:
        print("\n  No changes requested.")
        return

    print("\nSummary of changes:")
    for g, new_pop in proposed:
        old_pop = float(g["population"])
        marker = "*" if abs(new_pop - old_pop) > 1e-9 else " "
        print(f"  {marker} {g['name']}: {format_pop(old_pop)} -> {format_pop(new_pop)}")
    print(f"  Reset game progress: {'YES' if reset_progress else 'No'}")

    print_warnings_if_any([
        (g["name"], new_pop, int(g.get("church_level", 0)))
        for g, new_pop in proposed
    ])

    if not prompt_yes_no("\nApply these changes? [y/N]: ", default=False):
        print("  Cancelled.")
        return

    payload_groups = [{"group_id": g["id"], "population": new_pop} for g, new_pop in changes]
    res = client.set_initial_state(payload_groups, reset_progress=reset_progress)
    print(
        f"\n  Applied! Updated {res.get('updated_count', len(payload_groups))} group(s)"
        + (" and reset game progress." if reset_progress else ".")
    )


def flow_edit_single_group(client: ApiClient, groups: list[dict[str, Any]]) -> None:
    """Edit population, church level, or name of a single group."""
    if not groups:
        print("  No groups available.")
        return

    by_id = {int(g["id"]): g for g in groups}
    while True:
        raw_id = prompt_text("\nEnter group ID to edit (or 'q' to cancel): ")
        if not raw_id:
            raise CancelFlow()
        try:
            gid = int(raw_id)
        except ValueError:
            print("  Please enter a valid numeric group ID.")
            continue
        if gid not in by_id:
            print(f"  Group ID {gid} not found.")
            continue
        break

    group = by_id[gid]
    cur_pop = float(group["population"])
    cur_lvl = int(group.get("church_level", 0))
    cur_name = str(group["name"])

    print(f"\nEditing {cur_name} (ID {gid}). Press Enter to keep current value, or 'q' to cancel.")
    new_pop = prompt_population(f"  Population [{format_pop(cur_pop)}]: ", default=cur_pop)
    new_lvl = prompt_church_level(
        "  Church level (0=Home, 1=Family, 2=Mega, 3=Giga) "
        f"[{cur_lvl}]: ",
        default=cur_lvl,
    )
    raw_name = prompt_text(f"  Name [{cur_name}]: ")
    new_name = raw_name if raw_name else cur_name

    payload: dict[str, Any] = {}
    if abs(new_pop - cur_pop) > 1e-9:
        payload["population"] = new_pop
    if new_lvl != cur_lvl:
        payload["church_level"] = new_lvl
    if new_name != cur_name:
        payload["name"] = new_name

    if not payload:
        print("\n  No changes entered.")
        return

    print("\nSummary of changes:")
    if "name" in payload:
        print(f"  Name        : {cur_name} -> {new_name}")
    if "population" in payload:
        print(f"  Population  : {format_pop(cur_pop)} -> {format_pop(new_pop)}")
    if "church_level" in payload:
        print(f"  Church Level: {tier_label(cur_lvl)} -> {tier_label(new_lvl)}")

    print_warnings_if_any([(new_name, new_pop, new_lvl)])

    if not prompt_yes_no("\nApply this update? [y/N]: ", default=False):
        print("  Cancelled.")
        return

    client.update_group(gid, payload)
    print(f"\n  Updated group {gid} ({new_name}).")


def flow_set_uniform_population(client: ApiClient, groups: list[dict[str, Any]]) -> None:
    """Set the exact same population for all groups."""
    if not groups:
        print("  No groups available.")
        return

    new_pop = prompt_population("\nEnter population to set for ALL groups (or 'q' to cancel): ")
    reset_church = prompt_yes_no(
        "Also reset all church levels to 0 (Home Church)? [y/N]: ",
        default=False,
    )
    reset_progress = prompt_yes_no(
        "Also reset game progress (upgrades/hints/quiz)? [y/N]: ",
        default=False,
    )

    print("\nSummary of changes:")
    print(f"  All {len(groups)} groups -> population {format_pop(new_pop)}")
    if reset_church:
        print("  All church levels -> 0: Home Church")
    print(f"  Reset game progress: {'YES' if reset_progress else 'No'}")

    print_warnings_if_any([
        (g["name"], new_pop, 0 if reset_church else int(g.get("church_level", 0)))
        for g in groups
    ])

    if not prompt_yes_no("\nApply to all groups? [y/N]: ", default=False):
        print("  Cancelled.")
        return

    payload_groups: list[dict[str, Any]] = []
    for g in groups:
        entry: dict[str, Any] = {"group_id": g["id"], "population": new_pop}
        if reset_church:
            entry["church_level"] = 0
        payload_groups.append(entry)

    client.set_initial_state(payload_groups, reset_progress=reset_progress)
    print(f"\n  Updated all {len(groups)} groups to population {format_pop(new_pop)}.")


def flow_reset_progress_only(client: ApiClient, groups: list[dict[str, Any]]) -> None:
    """Clear station progress, hints, quiz state, and timed-event flags."""
    reset_church = prompt_yes_no(
        "\nAlso reset all church levels to 0 (Home Church)? [y/N]: ",
        default=False,
    )
    print("\nThis will delete all station completions, hint purchases,")
    print("quiz progress, and active timed-event flags while keeping groups and chats.")
    confirm = input("Type 'yes' to confirm: ").strip()
    if confirm != "yes":
        print("  Cancelled.")
        return

    payload_groups = (
        [{"group_id": g["id"], "church_level": 0} for g in groups]
        if reset_church
        else []
    )
    client.set_initial_state(payload_groups, reset_progress=True)
    print("\n  Game progress reset successfully.")


def flow_full_reseed(client: ApiClient) -> None:
    """Trigger destructive full DB wipe and reseed."""
    print("\nWARNING: This permanently wipes the ENTIRE database (all groups,")
    print("custom church names, populations, progress, and Telegram chat registrations)")
    print("and reloads defaults from scripts/seed.py.")
    confirm = input("Type 'yes' to confirm full wipe & reseed: ").strip()
    if confirm != "yes":
        print("  Cancelled.")
        return

    res = client.reseed()
    print(f"\n  {res.get('message', 'Database reseeded.')}")


def parse_args() -> argparse.Namespace:
    project_root = Path(__file__).resolve().parent.parent
    env_values = load_env_file(project_root / ".env")

    default_port = os.environ.get("API_PORT") or env_values.get("API_PORT") or "8000"
    default_key = os.environ.get("SECRET_KEY") or env_values.get("SECRET_KEY") or ""

    parser = argparse.ArgumentParser(
        description="Interactive CLI to set initial game state for MYLC Night Games.",
    )
    parser.add_argument(
        "--host",
        default="localhost",
        help="API host to connect to (default: localhost)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(default_port),
        help=f"API port to connect to (default: {default_port})",
    )
    parser.add_argument(
        "--key",
        default=default_key,
        help="Admin SECRET_KEY (default: from environment or .env)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    base_url = f"http://{args.host}:{args.port}"
    client = ApiClient(base_url=base_url, admin_key=args.key)

    print(f"Connecting to MYLC Bot Admin API at {base_url} ...")
    try:
        client.health_check()
        groups = client.list_groups()
    except ApiError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1

    if not args.key:
        print("\nWarning: SECRET_KEY is empty. Authenticated changes will fail until --key or .env SECRET_KEY is provided.")

    while True:
        print("\n==============================================")
        print("  MYLC Night Games — Initial State CLI")
        print("==============================================")
        print_groups_table(groups)
        print("  [1] Set initial population for each group (step-by-step)")
        print("  [2] Edit a single group (population / church level / name)")
        print("  [3] Set the same population for ALL groups")
        print("  [4] Reset game progress only (keep groups & populations)")
        print("  [5] Full database wipe & reseed (destructive)")
        print("  [0] Exit")

        choice = input("\nChoose an option: ").strip()
        try:
            if choice == "1":
                flow_set_all_step_by_step(client, groups)
            elif choice == "2":
                flow_edit_single_group(client, groups)
            elif choice == "3":
                flow_set_uniform_population(client, groups)
            elif choice == "4":
                flow_reset_progress_only(client, groups)
            elif choice == "5":
                flow_full_reseed(client)
            elif choice == "0":
                print("Goodbye!")
                return 0
            else:
                print("  Invalid choice.")
                continue

            groups = client.list_groups()
        except CancelFlow:
            print("  Cancelled.")
        except ApiError as exc:
            print(f"\nError: {exc}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nExiting.")
        sys.exit(0)
