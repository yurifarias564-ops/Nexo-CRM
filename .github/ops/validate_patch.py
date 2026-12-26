#!/usr/bin/env python3
"""Valida e classifica o patch produzido pela IA ANTES de aplicá-lo (não executa nada do patch).

Uso: validate_patch.py <patch> <saida.json> [--ensaio]

Roda sempre a partir da versão confiável da main (o patch não alcança este arquivo, a política
.github/ops/politica.json nem o motor .github/ops/politica.py).

Recusa o patch inteiro se:
  - o formato não for edição de texto comum: binário, link simbólico, submódulo, mudança de
    permissão, apagar, renomear ou copiar arquivo;
  - algum caminho for inseguro (traversal, absoluto, caracteres estranhos, colisão de
    maiúsculas/minúsculas com arquivo existente);
  - algum arquivo cair numa zona "recusar" da política — inclusive o que não está em zona
    nenhuma (proteção por padrão);
  - editar uma migração existente;
  - no modo --ensaio, tocar fora de src/lib/ensaio/ e tests/unit.test.ts.

Senão, classifica cada arquivo (nível 1 a 3) pela zona, pelo inventário da main (acesso
privilegiado, dependência de arquivo sensível) e pelo conteúdo das linhas adicionadas/removidas.

Saída: {"ok", "error", "sha256", "politica_sha", "nivel", "motivos",
        "files": [{path, added, removed, novo, zona, nivel, motivos, patch?}]}
"""
# Auditoria 10 (A10-04): antes de importar qualquer módulo do disco, o processo se reexecuta isolado (-I: sem PYTHON*,
# sem site do usuário, sem o diretório do script no caminho), sem gravar bytecode (-B) e com o cache de bytecode num
# caminho que não pode existir (-X pycache_prefix): um .pyc plantado em __pycache__, um PYTHONPATH/PYTHONSTARTUP ou um
# módulo com nome da biblioteca padrão ao lado do script não carregam. os e sys não vêm do disco (sys é embutido, os é
# congelado no interpretador). Importado como módulo (pelo autoteste), só fixa o cache de bytecode.
# Auditoria 12 (A12-04): isto é a SEGUNDA barreira. Chamado como "python3 script", o site já rodou antes desta linha
# (usercustomize, .pth do usuário, sitecustomize por PYTHONPATH): por isso os workflows chamam o interpretador
# absoluto já com -I -B -X pycache_prefix (variável PY), e o executor faz o mesmo com os filhos (PY_FILHO).
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
# Auditoria 12 (A12-06): os módulos do próprio mecanismo (.github/ops e tests/seguranca deste repositório) são
# resolvidos POR CAMINHO, antes de qualquer outra busca: um homônimo no site-packages, num sys.path manipulado ou ao
# lado do script nunca os substitui. Nomes da biblioteca padrão (e yaml, que tem carregador próprio) ficam de fora:
# um json.py plantado nessas pastas não é mapeado.
if not any(getattr(_b, "_nexo_confiaveis", False) for _b in sys.meta_path):
    import importlib.abc as _abc
    import importlib.util as _iu

    class _Confiaveis(_abc.MetaPathFinder):
        _nexo_confiaveis = True

        def __init__(self, mapa):
            self.mapa = mapa

        def find_spec(self, nome, caminho=None, alvo=None):
            p = self.mapa.get(nome)
            return _iu.spec_from_file_location(nome, p) if p else None

    _raiz = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _mapa = {}
    for _d in (os.path.join(_raiz, ".github", "ops"), os.path.join(_raiz, "tests", "seguranca")):
        for _n in (sorted(os.listdir(_d)) if os.path.isdir(_d) else []):
            _m = _n[:-3]
            if _n.endswith(".py") and _m.isidentifier() and _m not in sys.stdlib_module_names and _m != "yaml" and os.path.isfile(os.path.join(_d, _n)):
                _mapa.setdefault(_m, os.path.join(_d, _n))
    sys.meta_path.insert(0, _Confiaveis(_mapa))
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import politica  # noqa: E402  (mesma pasta, versão da main)

MAX_BYTES = 300_000
MAX_FILES = 30


def fail(out, msg, sha="", pol_sha=""):
    json.dump({"ok": False, "error": msg, "sha256": sha, "politica_sha": pol_sha, "nivel": 3, "motivos": [msg], "files": []}, open(out, "w"))
    print("RECUSADO:", msg)
    sys.exit(1)


def trecho_do_arquivo(text, p):
    m = re.search(r"^diff --git a/" + re.escape(p) + r" b/.*?(?=^diff --git |\Z)", text, flags=re.M | re.S)
    return m.group(0) if m else ""


def main():
    patch, out = sys.argv[1], sys.argv[2]
    ensaio = "--ensaio" in sys.argv[3:]
    pol = politica.carregar()
    pol_sha = politica.sha_politica(pol)
    raw = open(patch, "rb").read()
    sha = hashlib.sha256(raw).hexdigest()
    if not raw.strip():
        json.dump({"ok": True, "error": None, "sha256": sha, "politica_sha": pol_sha, "nivel": 3, "motivos": ["patch vazio"], "files": []}, open(out, "w"))
        print("patch vazio")
        return
    if len(raw) > MAX_BYTES:
        fail(out, f"patch grande demais ({len(raw)} bytes)", sha, pol_sha)
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        fail(out, "patch com bytes que não são texto UTF-8", sha, pol_sha)

    # Cabeçalhos do formato git: qualquer coisa além de edição de texto comum é recusada
    for line in text.splitlines():
        if line.startswith(("old mode", "new mode", "deleted file mode", "rename from", "rename to", "copy from", "copy to", "similarity index", "dissimilarity index")):
            fail(out, f"operação não permitida: {line.split(' ')[0]} {line.split(' ')[1]}", sha, pol_sha)
        if line.startswith("new file mode") and line.strip() != "new file mode 100644":
            fail(out, "arquivo novo com permissão especial (executável, link ou submódulo)", sha, pol_sha)
        if line.startswith("index ") and re.search(r" (100755|120000|160000)$", line):
            fail(out, "permissão especial (executável, link ou submódulo)", sha, pol_sha)
        if line.startswith(("GIT binary patch", "Binary files")):
            fail(out, "arquivo binário", sha, pol_sha)

    headers = re.findall(r"^diff --git a/(\S+) b/(\S+)$", text, flags=re.M)
    minus = re.findall(r"^--- (?:a/(\S+)|/dev/null)$", text, flags=re.M)
    plus = re.findall(r"^\+\+\+ (?:b/(\S+)|/dev/null)$", text, flags=re.M)
    if not headers:
        fail(out, "patch fora do formato git", sha, pol_sha)
    paths = set()
    for a, b in headers:
        if a != b:
            fail(out, "renomear/copiar não é permitido", sha, pol_sha)
        paths.add(a)
    for p in [x for x in minus + plus if x]:
        paths.add(p)
    if "/dev/null" in [l[4:] for l in text.splitlines() if l.startswith("+++ ")]:
        fail(out, "apagar arquivo não é permitido", sha, pol_sha)
    if len(paths) > MAX_FILES:
        fail(out, f"arquivos demais ({len(paths)})", sha, pol_sha)

    # Inventário da versão confiável (pasta atual = checkout da main, antes de aplicar o patch)
    inv = politica.Inventario(pol, os.getcwd())
    news = set(re.findall(r"^diff --git a/(\S+) b/\S+\nnew file mode", text, flags=re.M))
    for p in paths:
        # "novo" é a verdade do repositório, não o que o cabeçalho diz
        if (p in news) == (p in inv.arquivos):
            fail(out, f"{p}: cabeçalho diz {'novo' if p in news else 'existente'}, mas o repositório discorda", sha, pol_sha)

    # Números do próprio git (sem aplicar)
    ns = subprocess.run(["git", "apply", "--numstat", patch], capture_output=True, text=True)
    if ns.returncode != 0:
        fail(out, "git apply recusou o patch: " + ns.stderr.strip()[:300], sha, pol_sha)
    entrada = []
    numeros = {}
    for line in ns.stdout.splitlines():
        a, r, p = line.split("\t", 2)
        if not a.isdigit() or not r.isdigit():
            fail(out, f"{p}: binário", sha, pol_sha)
        numeros[p] = (int(a), int(r))
        entrada.append({"path": p, "novo": p not in inv.arquivos, "trecho": trecho_do_arquivo(text, p)})
    # Classificação do patch inteiro: cada arquivo pelo que faz, e quem importa um arquivo do
    # mesmo patch fica pelo menos no nível dele.
    files = []
    for c in politica.classificar_patch(pol, inv, entrada, ensaio):
        p = c["path"]
        if c["acao"] == "recusar":
            fail(out, f"{p}: {c['motivos'][0]}", sha, pol_sha)
        a, r = numeros[p]
        novo = p not in inv.arquivos
        f = {"path": p, "added": a, "removed": r, "novo": novo, "zona": c["zona"], "nivel": c["nivel"], "motivos": c["motivos"]}
        if p.startswith("supabase/migrations/"):
            f["patch"] = trecho_do_arquivo(text, p)[:20000]
        files.append(f)
    if {f["path"] for f in files} != paths:
        fail(out, "lista de arquivos divergente entre cabeçalhos e git", sha, pol_sha)
    nivel = max(f["nivel"] for f in files)
    motivos = [f"{f['path']}: {m}" for f in files if f["nivel"] == nivel for m in f["motivos"][:2]][:8]
    json.dump({"ok": True, "error": None, "sha256": sha, "politica_sha": pol_sha, "nivel": nivel, "motivos": motivos, "files": files}, open(out, "w"))
    print(f"patch ok: {len(files)} arquivo(s), nível {nivel}, sha256 {sha}")
    for m in motivos:
        print("  -", m)


if __name__ == "__main__":
    main()
