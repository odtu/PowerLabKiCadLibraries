"""Build the Plugin and Content Manager package PowerLabKiCadLibraries.zip.

usage: python tools/build_package.py VERSION [REF]

Builds from the files committed at REF (default HEAD), not the working tree,
so commit everything (README version badge included) before running it.
Writes PowerLabKiCadLibraries.zip and the root metadata.json (new version,
sha256, download and install sizes); commit those two afterwards.

Layout, the same as every release since 2.1.0: metadata.json first (with
install_size only), then directory entries before their contents in git byte
order, git's own line endings, one timestamp (2026-01-01), mode 0600, deflate
level 9. Leaves out .github/, tools/, the zips and the root metadata.json.
The same REF always gives the same zip, byte for byte: run on 9b820e6~1 with
version 2.3.0 it reproduces the published 2.3.0 package exactly.
"""
import hashlib, io, json, os, subprocess, sys, tarfile, zipfile

repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
version = sys.argv[1]
ref = sys.argv[2] if len(sys.argv) > 2 else "HEAD"
out_zip = os.path.join(repo, "PowerLabKiCadLibraries.zip")
out_meta = os.path.join(repo, "metadata.json")
tar_bytes = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-C", repo, "archive", "--format=tar", ref],
                           check=True, capture_output=True).stdout
files = {}
with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as t:
    for m in t.getmembers():
        if m.isfile():
            files[m.name] = t.extractfile(m).read()

def keep(p):
    top = p.split("/")[0]
    if top in (".github", "tools"):
        return False
    if "/" not in p and (p.endswith(".zip") or p == "metadata.json" or p.startswith(".")):
        return False
    return True

paths = sorted((p for p in files if keep(p)), key=lambda s: s.encode())
root_meta = json.loads(subprocess.run(["git", "-C", repo, "show", f"{ref}:metadata.json"],
                                      check=True, capture_output=True).stdout)
install_size = sum(len(files[p]) for p in paths)
ver = {k: v for k, v in root_meta["versions"][0].items()
       if k not in ("download_url", "download_sha256", "download_size")}
ver["version"] = version
inner = dict(root_meta)
inner["versions"] = [ver]
# install_size counts the inner metadata.json too, so iterate until it settles
size = install_size
while True:
    ver["install_size"] = size
    inner_bytes = json.dumps(inner, indent=4, ensure_ascii=False).encode()
    if install_size + len(inner_bytes) == size:
        break
    size = install_size + len(inner_bytes)
install_size = size

DT = (2026, 1, 1, 0, 0, 0)
def zinfo(name, is_dir):
    zi = zipfile.ZipInfo(name, DT)
    zi.external_attr = 0o600 << 16
    zi.compress_type = zipfile.ZIP_STORED if is_dir else zipfile.ZIP_DEFLATED
    zi._compresslevel = zi.compress_level = 9
    return zi

with zipfile.ZipFile(out_zip, "w", compresslevel=9) as z:
    z.writestr(zinfo("metadata.json", False), inner_bytes)
    seen = set()
    for p in paths:
        parts = p.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i]) + "/"
            if d not in seen:
                seen.add(d)
                z.writestr(zinfo(d, True), b"")
        z.writestr(zinfo(p, False), files[p])

data = open(out_zip, "rb").read()
v = root_meta["versions"][0]
v["version"] = version
v["download_sha256"] = hashlib.sha256(data).hexdigest()
v["download_size"] = len(data)
v["install_size"] = install_size
with open(out_meta, "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps(root_meta, indent=4, ensure_ascii=False) + "\n")
print(f"{out_zip}: {len(paths)} files, {len(seen)} dirs, size {len(data)}, "
      f"install {install_size}, sha256 {v['download_sha256']}")
