#!/usr/bin/env python3
"""Repeatable local AOT translation, verification, and hygiene helper.

Wraps the M5Tab-Macintosh AOT pipeline (run_translate.sh, host aot_diff,
check_blob.py, and @B2 AOT STATS acceptance checks) while enforcing that
ROM images, RAM dumps, and src/basilisk/aot/aot_rom_generated.cpp stay
local and untracked in git.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
GENERATED_AOT = Path("src/basilisk/aot/aot_rom_generated.cpp")


def is_forbidden_tracked_path(rel_path: str) -> bool:
    """Return True if a path holds local ROM/RAM/AOT-derived code that must not be tracked."""
    norm = rel_path.replace("\\", "/")
    name = Path(norm).name
    if norm == str(GENERATED_AOT) or name == "aot_rom_generated.cpp":
        return True
    if name.lower().endswith(".rom"):
        return True
    if name.lower().endswith("-ram.txt") or name.lower() == "ram.txt":
        return True
    return False


def check_git_hygiene(repo_root: Path) -> list[str]:
    """Verify no local ROM/RAM/AOT-generated artifacts are tracked or staged."""
    issues: list[str] = []
    res = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files"],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in res.stdout.splitlines():
        path = line.strip()
        if path and is_forbidden_tracked_path(path):
            issues.append(f"Forbidden AOT/ROM artifact is tracked in git: {path}")

    # Confirm aot_rom_generated.cpp is actively matched by .gitignore
    ign = subprocess.run(
        ["git", "-C", str(repo_root), "check-ignore", "-q", str(GENERATED_AOT)],
        capture_output=True,
    )
    if ign.returncode != 0:
        issues.append(f"{GENERATED_AOT} is not matched by .gitignore")
    return issues


def parse_aot_stats(line: str) -> dict[str, int | float]:
    """Parse an '@B2 OK AOT STATS ...' response line into structured fields."""
    out: dict[str, int | float] = {}
    for match in re.finditer(r"(\w+)=([0-9]+)(?:/([0-9]+))?", line):
        key, v1, v2 = match.group(1), int(match.group(2)), match.group(3)
        if v2 is not None:
            out[f"{key}_installed"] = v1
            out[f"{key}_total"] = int(v2)
        else:
            out[key] = v1
    insns = int(out.get("instructions", 0))
    total = int(out.get("total", 0))
    out["translated_share"] = (insns / total) if total > 0 else 0.0
    return out


def check_aot_acceptance(stats: dict[str, int | float], min_share: float = 0.50) -> list[str]:
    """Validate live @B2 AOT STATS against acceptance gates."""
    issues: list[str] = []
    if int(stats.get("regions_installed", 0)) <= 0:
        issues.append("AOT regions_installed must be > 0")
    if int(stats.get("modules_installed", 0)) <= 0:
        issues.append("AOT modules_installed must be > 0")
    if int(stats.get("psram", 0)) != 1:
        issues.append(f"AOT psram must be 1 (got {stats.get('psram', 0)})")
    if int(stats.get("rejects", 0)) != 0:
        issues.append(f"AOT rejects must be 0 (got {stats.get('rejects', 0)})")
    share = float(stats.get("translated_share", 0.0))
    if share < min_share:
        issues.append(f"AOT translated_share {share:.3f} < required {min_share:.3f}")
    return issues


def build_translate_command(
    repo_root: Path,
    rom_path: Path,
    hot_path: Path,
    ram_profile: Path | None,
    min_count: int = 1000,
    ram_min_count: int = 3000,
    min_region_insns: int = 2,
) -> list[str]:
    cmd = [
        "bash",
        str(repo_root / "tools/aot/run_translate.sh"),
        str(rom_path),
        "--hot",
        str(hot_path),
        "--min-count",
        str(min_count),
        "--min-region-insns",
        str(min_region_insns),
    ]
    if ram_profile is not None:
        cmd.extend(["--ram-profile", str(ram_profile), "--ram-min-count", str(ram_min_count)])
    return cmd


def build_check_blob_command(repo_root: Path, env_name: str = "esp32p4_pioarduino") -> list[str]:
    build_dir = repo_root / ".pio/build" / env_name
    return [
        sys.executable,
        str(repo_root / "tools/aot/check_blob.py"),
        str(build_dir / "firmware.elf"),
        "--object",
        str(build_dir / "src/basilisk/aot/aot_rom_generated.cpp.o"),
    ]


def cmd_translate(args: argparse.Namespace) -> int:
    issues = check_git_hygiene(ROOT)
    if issues:
        for msg in issues:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1
    cmd = build_translate_command(
        ROOT,
        Path(args.rom),
        Path(args.hot),
        Path(args.ram) if args.ram else None,
        min_count=args.min_count,
        ram_min_count=args.ram_min_count,
        min_region_insns=args.min_region_insns,
    )
    subprocess.run(cmd, check=True)
    return 0


def cmd_verify_host(args: argparse.Namespace) -> int:
    out_dir = Path(args.build_dir)
    gen_cpp = ROOT / GENERATED_AOT
    subprocess.run(
        ["bash", str(ROOT / "test/aot_host/build.sh"), str(out_dir), str(gen_cpp)],
        check=True,
    )
    subprocess.run(
        [str(out_dir / "aot_diff"), str(args.rom), "--trials", str(args.trials)],
        check=True,
    )
    return 0


def cmd_check_blob(args: argparse.Namespace) -> int:
    cmd = build_check_blob_command(ROOT, args.env)
    subprocess.run(cmd, check=True)
    return 0


def cmd_check_stats(args: argparse.Namespace) -> int:
    stats = parse_aot_stats(args.line)
    issues = check_aot_acceptance(stats, min_share=args.min_share)
    print(f"Parsed AOT stats: {stats}")
    if issues:
        for msg in issues:
            print(f"FAIL: {msg}", file=sys.stderr)
        return 1
    print("OK: AOT acceptance gates passed")
    return 0


def cmd_check_git(_args: argparse.Namespace) -> int:
    issues = check_git_hygiene(ROOT)
    if issues:
        for msg in issues:
            print(f"FAIL: {msg}", file=sys.stderr)
        return 1
    print("OK: git hygiene passed (no ROM/RAM/AOT-generated artifacts tracked)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_tr = sub.add_parser("translate", help="Translate profiled ROM/RAM into local aot_rom_generated.cpp")
    p_tr.add_argument("--rom", required=True)
    p_tr.add_argument("--hot", required=True)
    p_tr.add_argument("--ram", default=None)
    p_tr.add_argument("--min-count", type=int, default=1000)
    p_tr.add_argument("--ram-min-count", type=int, default=3000)
    p_tr.add_argument("--min-region-insns", type=int, default=2)
    p_tr.set_defaults(func=cmd_translate)

    p_vh = sub.add_parser("verify-host", help="Build host aot_diff and run differential verification")
    p_vh.add_argument("--rom", required=True)
    p_vh.add_argument("--trials", type=int, default=12)
    p_vh.add_argument("--build-dir", default=str(ROOT / ".pio/aot-host"))
    p_vh.set_defaults(func=cmd_verify_host)

    p_cb = sub.add_parser("check-blob", help="Verify linked firmware.elf PSRAM AOT relocations")
    p_cb.add_argument("--env", default="esp32p4_pioarduino")
    p_cb.set_defaults(func=cmd_check_blob)

    p_cs = sub.add_parser("check-stats", help="Validate an '@B2 OK AOT STATS ...' response line")
    p_cs.add_argument("--line", required=True)
    p_cs.add_argument("--min-share", type=float, default=0.50)
    p_cs.set_defaults(func=cmd_check_stats)

    p_cg = sub.add_parser("check-git", help="Verify no ROM/RAM/AOT artifacts are tracked in git")
    p_cg.set_defaults(func=cmd_check_git)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
