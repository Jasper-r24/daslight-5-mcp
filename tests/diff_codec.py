import base64, glob, sys, zlib, collections, struct
sys.path.insert(0, ".")
from daslight_mcp.dvc import Project, decode_fixture_data, encode_fixture_data
from daslight_mcp.server import _all_project_files
files = [str(p) for p in _all_project_files()]  # default folders + DASLIGHT_PROJECT_DIRS
def beams(raw,n):
    t=raw[2+2*n:]; nb=struct.unpack(">I",t[:4])[0]
    return [(tuple(round(x,3) for x in struct.unpack(">13e",t[4+27*i:4+27*i+26])),t[4+27*i+26]) for i in range(nb)]
seen=collections.Counter()
for fn in files:
    p = Project(fn)
    for fd in p.root.iter("FIXTUREDATA"):
        f = p.by_uid.get(fd.get("FIXTURE"))
        if not f: continue
        vals = decode_fixture_data(fd.get("DATA"))
        orig = zlib.decompressobj().decompress(base64.b64decode(fd.get("DATA")))
        new = zlib.decompressobj().decompress(base64.b64decode(encode_fixture_data(f.ftype, vals)))
        if orig==new: continue
        ob,nb=beams(orig,len(vals)),beams(new,len(vals))
        for i,(a,b) in enumerate(zip(ob,nb)):
            if a!=b:
                key=(f.ftype.library_name[:22],)
                seen[key]+=1
                if seen[key]<=4:
                    sv={c.name:vals[c.index] for c in f.ftype.beam_channels(i) if vals[c.index]!=-1}
                    print(key[0],"beam",i,sv); print("   orig",a); print("   new ",b)
                break
