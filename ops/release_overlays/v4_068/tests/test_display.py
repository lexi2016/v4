from hashlib import sha256
import pytest
from v4_core.read_models.natural_selection import historical_aliases


@pytest.mark.parametrize("fault", ["positive", "future", "wrong_hash", "duplicate", "other", "symlink", "outside", "traversal", "hardlink", "parent_symlink"])
def test_dated_alias(tmp_path, fault):
    p = tmp_path / "master.csv"
    day = "2026-12-12" if fault=="future" else "2026-10-23"
    row = f"600000.SH,测试,{day}\n"
    p.write_text("ts_code,name,name_observed_on\n" + row * (2 if fault=="duplicate" else 1))
    ref = dict(path=str(p),sha256=sha256(p.read_bytes()).hexdigest())
    if fault=="wrong_hash":
        ref["sha256"] = "a"*64
    if fault=="symlink":
        link = tmp_path / "link.csv"
        link.symlink_to(p)
        ref["path"] = str(link)
    root = tmp_path
    if fault=="outside":
        root = tmp_path / "allowed"
        root.mkdir()
    if fault=="traversal":
        (tmp_path/"sub").mkdir()
        ref["path"] = str(tmp_path/"sub"/".."/p.name)
    if fault=="hardlink":
        (tmp_path/"twin.csv").hardlink_to(p)
    if fault=="parent_symlink":
        root = tmp_path / "pointer"
        root.symlink_to(tmp_path)
        ref["path"] = str(root/p.name)
    result = historical_aliases(ref, "2026-12-11", {"600000.SH"} if fault!="other" else {"600001.SH"}, root=root)
    assert bool(result) == (fault=="positive")
