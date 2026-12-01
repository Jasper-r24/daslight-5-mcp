"""Lädt jedes gefundene Projekt, speichert es unverändert in einen Temp-Ordner und vergleicht den Inhalt."""
import glob, sys, tempfile, shutil
from pathlib import Path
sys.path.insert(0, ".")
from daslight_mcp.dvc import Project
from daslight_mcp.server import _all_project_files
files = [str(p) for p in _all_project_files()]  # Standardordner + DASLIGHT_PROJECT_DIRS
tmp = Path(tempfile.mkdtemp())
def sig(p):
    return ([(f.uid, f.address, f.universe, f.ftype.library_name) for f in p.fixtures],
            [(s.get("DASUID"), s.get("NAME"), sorted(p.scene_values(s).items())) for _, s in p.all_scenes()],
            sum(1 for _ in p.root.iter()))
ok = 0
for fn in files:
    a = Project(fn)
    t = tmp / Path(fn).name
    shutil.copy(fn, t)
    a._patch_dirty = True  # Patch-Neukodierung mittesten
    a.save(t)
    b = Project(t)
    if sig(a) == sig(b): ok += 1
    else: print("ABWEICHUNG", fn)
print(f"{ok}/{len(files)} Projekte verlustfrei neu geschrieben")
shutil.rmtree(tmp)
