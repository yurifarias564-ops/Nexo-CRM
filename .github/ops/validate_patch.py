#!/usr/bin/env python3
"""Valida o patch produzido pela IA ANTES de aplicá-lo (não executa nada do patch).

Uso: validate_patch.py <patch> <saida.json> [--ensaio]

Regras (qualquer violação recusa o patch inteiro):
  - caminhos relativos, normalizados, sem "..", sem barra invertida, sem componente ".git";
  - só pode tocar em src/, tests/ e migrações NOVAS em supabase/migrations/;
  - nunca: .github/, .claude/, hooks, configs que executam código (package.json, tsconfig,
    eslint, next, vercel, postcss, tailwind, .npmrc, .gitattributes, .gitmodules) nem a própria
    Central (src/lib/ops, src/app/api/ops, rotas cron ops-*);
  - sem binário, sem link simbólico, sem submódulo, sem mudança de permissão, sem apagar
    arquivo, sem renomear/copiar;
  - no modo --ensaio, só src/lib/ensaio/ e tests/unit.test.ts.
Saída: {"ok": bool, "error": str|null, "sha256": str, "files": [{path, added, removed, patch?}]}
"""
import hashlib
import json
import posixpath
import re
import subprocess
import sys

MAX_BYTES = 300_000
MAX_FILES = 30
ALLOWED = (re.compile(r"^src/"), re.compile(r"^tests/"), re.compile(r"^supabase/migrations/[0-9]{14}_[a-z0-9_]+\.sql$"))
ENSAIO_ALLOWED = (re.compile(r"^src/lib/ensaio/[a-z0-9_-]+\.ts$"), re.compile(r"^tests/unit\.test\.ts$"))
FORBIDDEN = (
    re.compile(r"(^|/)\.git(/|$)", re.I), re.compile(r"^\.github/", re.I), re.compile(r"(^|/)\.claude(/|$)", re.I),
    re.compile(r"(^|/)node_modules(/|$)"),
    re.compile(r"(^|/)\.(husky|githooks)(/|$)"), re.compile(r"(^|/)\.(npmrc|nvmrc|gitattributes|gitmodules|gitignore)$"),
    re.compile(r"^(package\.json|package-lock\.json|tsconfig\.json|eslint\.config\.mjs|next\.config\.ts|vercel\.json|postcss\.config\.mjs|tailwind\.config\.ts)$"),
    re.compile(r"^src/lib/ops/"), re.compile(r"^src/app/api/ops/"), re.compile(r"^src/app/api/cron/ops-"),
)


def fail(out, msg, sha=""):
    json.dump({"ok": False, "error": msg, "sha256": sha, "files": []}, open(out, "w"))
    print("RECUSADO:", msg)
    sys.exit(1)


def check_path(p, ensaio):
    if not p or p.startswith("/") or "\\" in p or "\0" in p:
        return "caminho inválido"
    if posixpath.normpath(p) != p or p.startswith("../") or "/../" in p:
        return "caminho não normalizado"
    for rx in FORBIDDEN:
        if rx.search(p):
            return "área protegida"
    allowed = ENSAIO_ALLOWED if ensaio else ALLOWED
    if not any(rx.search(p) for rx in allowed):
        return "fora das pastas permitidas" + (" no ensaio" if ensaio else "")
    return None


def main():
    patch, out = sys.argv[1], sys.argv[2]
    ensaio = "--ensaio" in sys.argv[3:]
    raw = open(patch, "rb").read()
    sha = hashlib.sha256(raw).hexdigest()
    if not raw.strip():
        json.dump({"ok": True, "error": None, "sha256": sha, "files": []}, open(out, "w"))
        print("patch vazio")
        return
    if len(raw) > MAX_BYTES:
        fail(out, f"patch grande demais ({len(raw)} bytes)", sha)
    text = raw.decode("utf-8", errors="strict")

    # Cabeçalhos do formato git: qualquer coisa além de edição de texto comum é recusada
    for line in text.splitlines():
        if line.startswith(("old mode", "new mode", "deleted file mode", "rename from", "rename to", "copy from", "copy to", "similarity index", "dissimilarity index")):
            fail(out, f"operação não permitida: {line.split(' ')[0]} {line.split(' ')[1]}", sha)
        if line.startswith("new file mode") and line.strip() != "new file mode 100644":
            fail(out, "arquivo novo com permissão especial (executável, link ou submódulo)", sha)
        if line.startswith("index ") and re.search(r" (100755|120000|160000)$", line):
            fail(out, "permissão especial (executável, link ou submódulo)", sha)
        if line.startswith(("GIT binary patch", "Binary files")):
            fail(out, "arquivo binário", sha)

    headers = re.findall(r"^diff --git a/(\S+) b/(\S+)$", text, flags=re.M)
    minus = re.findall(r"^--- (?:a/(\S+)|/dev/null)$", text, flags=re.M)
    plus = re.findall(r"^\+\+\+ (?:b/(\S+)|/dev/null)$", text, flags=re.M)
    if not headers:
        fail(out, "patch fora do formato git", sha)
    paths = set()
    for a, b in headers:
        if a != b:
            fail(out, "renomear/copiar não é permitido", sha)
        paths.add(a)
    for p in [x for x in minus + plus if x]:
        paths.add(p)
    if "/dev/null" in [l[4:] for l in text.splitlines() if l.startswith("+++ ")]:
        fail(out, "apagar arquivo não é permitido", sha)
    if len(paths) > MAX_FILES:
        fail(out, f"arquivos demais ({len(paths)})", sha)
    for p in sorted(paths):
        why = check_path(p, ensaio)
        if why:
            fail(out, f"{p}: {why}", sha)

    # Migração só pode ser arquivo novo (nunca editar uma migração que já rodou)
    news = set(re.findall(r"^diff --git a/(\S+) b/\S+\nnew file mode", text, flags=re.M))
    for p in paths:
        if p.startswith("supabase/migrations/") and p not in news:
            fail(out, f"{p}: só é permitido criar migração nova", sha)

    # Números do próprio git (sem aplicar)
    ns = subprocess.run(["git", "apply", "--numstat", patch], capture_output=True, text=True)
    if ns.returncode != 0:
        fail(out, "git apply recusou o patch: " + ns.stderr.strip()[:300], sha)
    files = []
    for line in ns.stdout.splitlines():
        a, r, p = line.split("\t", 2)
        if not a.isdigit() or not r.isdigit():
            fail(out, f"{p}: binário", sha)
        f = {"path": p, "added": int(a), "removed": int(r)}
        if p.startswith("supabase/migrations/"):
            m = re.search(r"^diff --git a/" + re.escape(p) + r" b/.*?(?=^diff --git |\Z)", text, flags=re.M | re.S)
            f["patch"] = (m.group(0) if m else "")[:20000]
        files.append(f)
    if {f["path"] for f in files} != paths:
        fail(out, "lista de arquivos divergente entre cabeçalhos e git", sha)
    json.dump({"ok": True, "error": None, "sha256": sha, "files": files}, open(out, "w"))
    print(f"patch ok: {len(files)} arquivo(s), sha256 {sha}")


if __name__ == "__main__":
    main()
