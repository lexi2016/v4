"""Construct the least-read macOS sandbox profile from controller authority."""
import json
from pathlib import Path
import sys

from inputs import CONTROLLER, CUTOFF, EXTERNAL, OUTPUT, WORK, read_json
from stage_runner import check_stage1_release


def literals(paths):
    return " ".join(f"(literal {json.dumps(str(path), ensure_ascii=False)})" for path in paths)


def main(stage):
    if stage not in ("stage1", "stage2"):
        raise ValueError("Invalid staged profile")
    check_stage1_release()
    if stage == "stage2" and not (CONTROLLER / "STAGE2_RELEASE.json").is_file():
        raise RuntimeError("No Stage 2 controller release")
    external = read_json(EXTERNAL)
    allow = []
    for role, item in external["sources"].items():
        if item["status"] != "ADMITTED":
            continue
        for file in item.get("files", [item]):
            if stage == "stage2" or file.get("year", 0) <= CUTOFF.year:
                path = Path(file["path"])
                if not path.is_absolute():
                    raise RuntimeError(f"Non-absolute path: {role}")
                allow.append(path)
        if stage == "stage2" and "stage2_csv" in item:
            allow.append(Path(item["stage2_csv"]["path"]))
    text = (WORK / "preflight.sb").read_text(encoding="utf-8")
    if allow:
        text += f"\n(allow file-read-data {literals(allow)})"
    text += f"\n(allow file-read-data file-write* (subpath {json.dumps(str(OUTPUT), ensure_ascii=False)}))\n"
    (WORK / f"runtime_{stage}.sb").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
