"""Order local picker rows by name matches, using fzf's matching rules."""

import json
import os
import re
import sys

ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def prioritize_names(lines: list[str], query: str) -> list[str]:
    """Put name matches first and retain all rows so selections survive reloads."""
    if not query:
        return lines

    import subprocess

    env = dict(os.environ, FZF_DEFAULT_OPTS="")
    env.pop("FZF_DEFAULT_OPTS_FILE", None)

    def matches(fields: str, candidates: list[str]) -> list[str]:
        import shutil

        fzf_bin = shutil.which("fzf") or "fzf"
        is_cmd = sys.platform == "win32" and fzf_bin.lower().endswith((".cmd", ".bat"))
        try:
            result = subprocess.run(
                [
                    fzf_bin,
                    "--ansi",
                    "--delimiter",
                    "\t",
                    "--with-nth",
                    "1,2,3,4",
                    "--nth",
                    fields,
                    "--filter",
                    query,
                ],
                input="\n".join(candidates),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                shell=is_cmd,
            )
        except OSError:
            return []
        if result.returncode not in (0, 1):
            result.check_returncode()
        return result.stdout.splitlines()

    all_matches = matches("1..4", lines)
    if not all_matches:
        return lines
    ranks = {line: (1, index) for index, line in enumerate(all_matches)}
    candidates = lines
    # Inverse and suffix terms can match a name without matching its full row.
    if "!" not in query and "$" not in query:
        if len(all_matches) == 1:
            return sorted(lines, key=lambda line: ranks.get(ANSI_ESCAPE.sub("", line), (2, 0)))
        if len(all_matches) * 2 < len(lines):
            matched = set(all_matches)
            candidates = [line for line in lines if ANSI_ESCAPE.sub("", line) in matched]
    ranks.update({line: (0, index) for index, line in enumerate(matches("1", candidates))})
    return sorted(lines, key=lambda line: ranks.get(ANSI_ESCAPE.sub("", line), (2, 0)))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with open(sys.argv[1], encoding="utf-8") as source:
        lines = json.load(source)
    print("\n".join(prioritize_names(lines, sys.argv[2])))
