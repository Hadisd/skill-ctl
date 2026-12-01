"""Compare local search and picker latency with a Git revision.

Run: uv run python benchmarks/local_search.py --baseline v0.2.8
Stress preset fanout: add --skills 5000 --presets 5000 --runs 3.
Compare the latest path optimization: use --baseline fb2eac9.
Uses temporary skills, config and caches; never reads the user's skill storage.
"""

import argparse
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="v0.2.8")
    parser.add_argument("--skills", type=int, default=1500)
    parser.add_argument("--presets", type=int, default=30)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument(
        "--quoted-descriptions", action="store_true", help="Exercise the YAML metadata fallback."
    )
    args = parser.parse_args()
    if args.skills < 1 or args.runs < 1 or args.presets < 1:
        parser.error("--skills, --presets and --runs must be positive")
    source = Path(__file__).resolve().parents[1]

    with tempfile.TemporaryDirectory(prefix="skill-ctl-benchmark-") as temporary:
        root = Path(temporary)
        baseline = root / "baseline"
        archive = subprocess.check_output(
            ["git", "archive", "--format=zip", args.baseline], cwd=source
        )
        with zipfile.ZipFile(io.BytesIO(archive)) as snapshot:
            snapshot.extractall(baseline)
        home, project = root / "home", root / "project"
        storage = home / ".skill-ctl"
        storage.mkdir(parents=True)
        project.mkdir()
        (storage / "config.yaml").write_text("global_skill_dirs: []\n", encoding="utf-8")
        lines = []
        for number in range(args.skills):
            name, preset = f"skill-{number:05d}", f"preset-{number % args.presets:02d}"
            directory = storage / "presets" / preset / ".agents" / "skills" / name
            directory.mkdir(parents=True)
            description = f"Example skill number {number}."
            if args.quoted_descriptions:
                description = json.dumps(description)
            (directory / "SKILL.md").write_bytes(
                f"---\nname: {name}\ndescription: {description}\n---\n".encode()
            )
            lines.append(f"{name}\t{preset}\t2026-01-01\tExample skill {number}\t{directory}")
        rows_file = root / "rows.json"
        rows_file.write_text(json.dumps(lines), encoding="utf-8")
        query = f"skill-{args.skills - 1:05d}"
        search = ["-m", "skill_ctl.cli", "search"]
        # Match the reload command used by each version's interactive picker.
        picker_before = ["-m", "skill_ctl.ui.picker_filter", str(rows_file)]
        if " -m skill_ctl.ui.picker_filter " not in (baseline / "skill_ctl/ui/picker.py").read_text(
            encoding="utf-8"
        ):
            picker_before = ["-S", str(baseline / "skill_ctl/ui/picker_filter.py"), str(rows_file)]
        picker_after = ["-S", str(source / "skill_ctl/ui/picker_filter.py"), str(rows_file)]
        cases = {
            "Search, warm cache": [*search, "--local", "--json"],
            "Search with query, warm cache": [*search, query, "--local", "--json"],
            "Search, cold cache": [*search, "--local", "--json"],
            "Picker reload, empty query": [*picker_before, ""],
        }
        if shutil.which("fzf"):
            cases["Picker reload with query"] = [*picker_before, query]
            cases["Picker reload, broad query"] = [*picker_before, "skill-00"]
        else:
            print("fzf unavailable: skipping picker query benchmark.")
        environments = {
            name: dict(
                os.environ,
                HOME=str(home),
                USERPROFILE=str(home),
                PYTHONPATH=str(path),
                NO_COLOR="1",
                COLUMNS="120",
            )
            for name, path in (("before", baseline), ("after", source))
        }
        print(
            f"{args.skills} skills, {min(args.presets, args.skills)} presets, median of {args.runs} runs"
        )
        if args.quoted_descriptions:
            print("Metadata: quoted YAML descriptions")
        print(f"Baseline: {args.baseline}; after: working tree; Python {sys.version.split()[0]}")
        print(f"{'Operation':<32} {'Before':>10} {'After':>10} {'Speedup':>9}")
        cache_file = storage / ".metadata_cache.json"
        # Keep each version's own cache format while sharing identical skill paths.
        caches = {name: None for name in environments}
        for label, command in cases.items():
            samples = {name: [] for name in environments}
            for iteration in range(args.runs + 2):
                outputs = {}
                order = ("before", "after") if iteration % 2 else ("after", "before")
                for name in order:
                    if label == "Search, cold cache" or caches[name] is None:
                        cache_file.unlink(missing_ok=True)
                    else:
                        cache_file.write_bytes(caches[name])
                    invocation = command
                    if label.startswith("Picker") and name == "after":
                        invocation = [*picker_after, command[-1]]
                    start = time.perf_counter()
                    result = subprocess.run(
                        [sys.executable, *invocation],
                        cwd=project,
                        env=environments[name],
                        capture_output=True,
                        check=True,
                    )
                    elapsed = (time.perf_counter() - start) * 1000
                    caches[name] = cache_file.read_bytes() if cache_file.exists() else None
                    if iteration >= 2:
                        samples[name].append(elapsed)
                    outputs[name] = result.stdout
                assert outputs["before"] == outputs["after"], f"Results changed: {label}"
            before, after = (statistics.median(samples[name]) for name in ("before", "after"))
            print(
                f"{label:<32} {before:>7.1f} ms {after:>7.1f} ms {before / after:>8.2f}x",
                flush=True,
            )


if __name__ == "__main__":
    main()
