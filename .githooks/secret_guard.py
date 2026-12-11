#!/usr/bin/env python3
"""refoundry commit guard: blocks forbidden paths and real secrets in staged changes."""
import subprocess, sys, re, base64, json

def git(args):
    return subprocess.run(["git"] + args, capture_output=True, text=True, errors="replace").stdout

FORBIDDEN_DIRS = ("data/","secrets/","source/","destination/","archives/","tools/","Ghidra/",
                  "Helper/","native_plugins/","bak/","Claude outputs/","Refactoring/",
                  "librelinkup-ale-writeup/","doc/")
FORBIDDEN_FILES = ("config.json",)
FORBIDDEN_EXT = (".apk",".so",".dex",".jar",".keystore",".jks",".bundle",".gpr",".keystore")
SCAN_SKIP = (".githooks/",)

PLACEHOLDER = re.compile(r"(?i)fake|dummy|sample|example|placeholder|redacted|xxxx|changeme|invalid|foobar|deadbeef|your_|<.*>")
JWT    = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}")
GH     = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")
AWS    = re.compile(r"AKIA[0-9A-Z]{16}")
GOOG   = re.compile(r"AIza[0-9A-Za-z_\-]{20,}")
SLACK  = re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}")
PEM    = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")
DA2    = re.compile(r"da2-[a-z0-9]{26}")
BEARER = re.compile(r"(?i)bearer\s+([A-Za-z0-9._-]{40,})")

def real_jwt(tok):
    try:
        h = tok.split(".")[0]; h += "=" * (-len(h) % 4)
        return "alg" in json.loads(base64.urlsafe_b64decode(h))
    except Exception:
        return False

def mask(s):
    return re.sub(r"[A-Za-z0-9_\-\.]{16,}", "<redacted>", s).strip()[:160]

viol = []

# 1) forbidden paths
names = [n for n in git(["diff","--cached","--name-only","--diff-filter=ACM"]).splitlines() if n.strip()]
for n in names:
    p = n.replace("\\","/")
    if p in FORBIDDEN_FILES or any(p.startswith(d) for d in FORBIDDEN_DIRS) or p.lower().endswith(FORBIDDEN_EXT):
        viol.append(("PATH", n, 0, "verbotener Pfad/Dateityp (privat/Laufzeit/Binary)"))

# 2) secrets in added lines
cur = None
for line in git(["diff","--cached","-U0","--no-color"]).splitlines():
    if line.startswith("+++ b/"):
        cur = line[6:].replace("\\","/"); continue
    if not line.startswith("+") or line.startswith("+++"):
        continue
    if cur and any(cur.startswith(s) for s in SCAN_SKIP):
        continue
    t = line[1:]
    for rx,label in ((PEM,"PEM-PrivateKey"),(GH,"GitHub-Token"),(AWS,"AWS-Key"),(GOOG,"Google-Key"),(SLACK,"Slack-Token")):
        if rx.search(t): viol.append(("SECRET", cur or "?", label, mask(t)))
    m = JWT.search(t)
    if m and real_jwt(m.group(0)): viol.append(("SECRET", cur or "?", "JWT", mask(t)))
    b = BEARER.search(t)
    if b and not PLACEHOLDER.search(t): viol.append(("SECRET", cur or "?", "Bearer", mask(t)))
    if DA2.search(t) and not PLACEHOLDER.search(t): viol.append(("SECRET", cur or "?", "AppSync-da2", mask(t)))

if viol:
    sys.stderr.write("\n[refoundry commit-guard] Commit BLOCKIERT:\n")
    for kind, path, lbl, info in viol:
        if kind == "PATH":
            sys.stderr.write(f"  - PFAD: {path}  ({info})\n")
        else:
            sys.stderr.write(f"  - SECRET [{lbl}] in {path}: {info}\n")
    sys.stderr.write("\nEntferne die Funde (git restore --staged <datei>) oder, nur wenn bewusst gewollt: git commit --no-verify\n\n")
    sys.exit(1)
sys.exit(0)