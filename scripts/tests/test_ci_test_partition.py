"""Verify partition arguments and, optionally, pytest collection equality."""
import importlib.util
import subprocess
import sys
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "ci-test-partition.py"
spec = importlib.util.spec_from_file_location("ci_partition", script)
partition = importlib.util.module_from_spec(spec)
spec.loader.exec_module(partition)
root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "apps/api"
selected = [p for group in partition.GROUPS for p in partition.arguments(group, root)]
remaining = partition.arguments("remaining", root)
assert {arg.removeprefix("--ignore=") for arg in remaining} == set(selected)
assert len(selected) == len(set(selected))
all_files = {str(p.relative_to(root)).replace("\\", "/") for p in (root / "tests").rglob("test_*.py")}
assert set(selected) <= all_files
assert (all_files - set(selected)).isdisjoint(selected)
assert (all_files - set(selected)) | set(selected) == all_files
if "--collect" in sys.argv:
    def collect(args):
        completed = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "--disable-warnings", *args], cwd=root, text=True, capture_output=True, check=True)
        return [line for line in completed.stdout.splitlines() if line.startswith("tests/") and "::" in line]
    baseline = collect([])
    shards = sum((collect(partition.arguments(group, root)) for group in partition.GROUPS), []) + collect(remaining)
    assert len(baseline) == len(set(baseline)), "Duplicate node ids in baseline"
    assert len(shards) == len(set(shards)), "Duplicate node ids across shards"
    assert set(baseline) == set(shards), f"Missing: {set(baseline)-set(shards)}; extra: {set(shards)-set(baseline)}"
    print(f"Exact pytest collection partition: {len(baseline)} nodes")
else:
    print(f"Disjoint file partition: {len(all_files)} files, {len(selected)} selected")
