"""Turn the exact Stage 0 path list into an offline phase-local seatbelt policy."""
import json
import sys

from inputs import CONTROLLER, CUTOFF, OUTPUT, STAGE0, WORK, read_json


def atom(expression, path):
    return f"({expression} {json.dumps(str(path),ensure_ascii=False)})"


def main(verb):
    if verb not in ("selftest","stage1","stage2"):
        raise RuntimeError("Invalid ACT-134B sandbox verb")
    text = (WORK / "preflight.sb").read_text()
    scopes = (WORK,OUTPUT,CONTROLLER)
    text += f"\n(allow file-read-data {' '.join(atom('subpath',x) for x in scopes)})\n"
    text += f"(allow file-write* {atom('subpath',WORK)} {atom('subpath',OUTPUT)})\n"
    if verb in ("stage1","stage2"):
        files = read_json(STAGE0)["files"]
        permitted = []
        for row in files:
            role = row["role"]
            prior_score = role in ("b1","old28") and row["year"] <= CUTOFF.year
            if verb == "stage2" or prior_score or role in ("base","pool","regime_dev","warm"):
                permitted.append(atom("literal",row["path"]))
        text += f"(allow file-read-data {' '.join(permitted)})\n"
    (WORK / f"runtime_{verb}.sb").write_text(text)


if __name__ == "__main__":
    main(sys.argv[1])
