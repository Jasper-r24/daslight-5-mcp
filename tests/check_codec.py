"""Prüft den FIXTUREDATA-Encoder gegen alle vorhandenen Daslight-Projekte (nur lesend)."""
import base64, glob, sys, zlib, collections
sys.path.insert(0, ".")
from daslight_mcp.dvc import Project, decode_fixture_data, encode_fixture_data
from daslight_mcp.server import _all_project_files
files = [str(p) for p in _all_project_files()]  # Standardordner + DASLIGHT_PROJECT_DIRS
tot = ok = attr_mismatch = 0
bad = collections.Counter()
for fn in files:
    p = Project(fn)
    for fd in p.root.iter("FIXTUREDATA"):
        f = p.by_uid.get(fd.get("FIXTURE"))
        if not f: continue
        vals = decode_fixture_data(fd.get("DATA"))
        orig = zlib.decompressobj().decompress(base64.b64decode(fd.get("DATA")))
        new = zlib.decompressobj().decompress(base64.b64decode(encode_fixture_data(f.ftype, vals)))
        tot += 1
        if orig == new: ok += 1
        else: bad[f.ftype.library_name] += 1
print(f"{ok}/{tot} identisch"); print(bad.most_common(10))
