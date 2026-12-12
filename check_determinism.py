"""Run your agent twice and diff the output file.

Usage:
    python check_determinism.py "python main.py" outputs/output.csv

Prints whether two runs agree and shows the first differences.
Keep the result in your README: it proves you measured non-determinism.
"""
import difflib
import shutil
import subprocess
import sys


def run(cmd, out):
    subprocess.run(cmd, shell=True, check=True)
    with open(out, encoding="utf-8") as f:
        return f.read().splitlines()


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    cmd, out = sys.argv[1], sys.argv[2]
    first = run(cmd, out)
    shutil.copy(out, out + ".run1")
    second = run(cmd, out)
    diff = list(difflib.unified_diff(first, second, "run1", "run2", lineterm=""))
    if not diff:
        print(f"DETERMINISTIC: both runs identical ({len(first)} lines)")
        return
    changed = sum(1 for d in diff if d.startswith(("+", "-")) and not d.startswith(("+++", "---")))
    print(f"NOT DETERMINISTIC: {changed} differing lines. First differences:")
    print("\n".join(diff[:40]))


if __name__ == "__main__":
    main()
