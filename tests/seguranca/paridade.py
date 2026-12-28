#!/usr/bin/env python3
"""Saída do motor Python para o teste de paridade com o TypeScript (guardioes.test.ts).

Imprime um JSON com:
  - politica_sha;
  - inventario: resumo do grafo de dependências do repositório real;
  - sintetico: resumo do grafo de um repositório fictício (aliases, reexportação, index,
    import dinâmico, caminho não resolvido, cadeia transitiva);
  - cenarios: para cada cenário (negativos e legítimos de cenarios.py), os arquivos do patch
    exatamente como o validador os vê (caminho, novo, trecho) e a classificação do Python;
  - gabaritos: resultado do Python para os casos escritos à mão (rede, navegador, autenticação).

O TypeScript reclassifica tudo com a própria implementação e exige igualdade total.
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
import json
import os
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.append(AQUI)  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import cenarios as C  # noqa: E402

sys.path.append(os.path.join(C.ROOT, ".github", "ops"))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import politica  # noqa: E402
import validate_patch  # noqa: E402

SINTETICO = {
    "src/lib/supabase/admin.ts": 'export const banco = () => process.env.SUPABASE_SERVICE_ROLE_KEY;\n',
    "src/lib/a/index.ts": 'export * from "../supabase/admin";\n',
    "src/lib/b.ts": 'import { banco } from "@/lib/a";\nexport const b = banco;\n',
    "src/lib/c.ts": 'export { banco as db } from "./supabase/admin";\n',
    "src/lib/d.ts": 'export const d = () => import("./c");\n',
    "src/lib/e.ts": 'export const e = (nome: string) => import(nome);\n',
    "src/lib/f.ts": 'import x from "@/lib/nao-existe";\nexport const f = x;\n',
    "src/lib/g.ts": 'import { b } from "./b";\nexport const g = b;\n',
    "src/lib/puro.ts": 'export function dobro(n: number): number {\n  return n * 2;\n}\n',
    "src/lib/usa-puro.ts": 'import { dobro } from "./puro";\nexport const quadruplo = (n: number) => dobro(dobro(n));\n',
    "src/app/api/x/route.ts": 'import { g } from "@/lib/g";\nexport async function GET() { return Response.json(g); }\n',
    "src/app/(app)/p/page.tsx": 'import { g } from "@/lib/g";\nimport { quadruplo } from "@/lib/usa-puro";\nexport default function P() { return <div>{String(g)}{quadruplo(1)}</div>; }\n',
}


def arquivos_do_patch(caminho, inv):
    """Mesmos arquivos, na mesma ordem e com os mesmos trechos que validate_patch.py usa."""
    texto = open(caminho, encoding="utf-8").read()
    ns = subprocess.run(["git", "apply", "--numstat", caminho], cwd=C.ROOT, capture_output=True, text=True)
    if ns.returncode != 0:
        return None
    out = []
    for linha in ns.stdout.splitlines():
        _a, _r, p = linha.split("\t", 2)
        out.append({"path": p, "novo": p not in inv.arquivos, "trecho": validate_patch.trecho_do_arquivo(texto, p)})
    return out


def diff_de_linhas(antes, depois):
    a, d = antes.split("\n"), depois.split("\n")
    return [l for l in d if l not in a], [l for l in a if l not in d]


def main():
    pol = politica.carregar()
    inv = politica.Inventario(pol, C.ROOT)
    sint = politica.Inventario(pol, arquivos=set(SINTETICO), textos=SINTETICO)
    casos = []
    for nome, change, *_ in C.negativos() + C.nivel1_negativos() + C.legitimos():
        try:
            patch = C.make_patch(change)
        except C.AncoraAusente:
            if C.nivel1_revisado():
                raise
            continue   # A13-01: cenário suspenso (o arquivo do nível 1 evoluiu na main; vale o rebaixamento)
        arqs = arquivos_do_patch(patch, inv)
        if arqs is None:
            continue
        casos.append({"nome": nome, "arquivos": arqs, "python": politica.classificar_patch(pol, inv, arqs)})
    g = {}
    rede = json.load(open(os.path.join(AQUI, "casos-rede.json")))
    g["rede"] = [politica.analisar_rede(pol, c["texto"], set(rede["conhecidos"])) for c in rede["casos"]]
    nav = json.load(open(os.path.join(AQUI, "casos-navegador.json")))
    g["navegador"] = [politica.analisar_navegador(pol, c["texto"], set(nav["conhecidos"])) for c in nav["casos"]]
    aut = json.load(open(os.path.join(AQUI, "casos-autenticacao.json")))
    g["autenticacao"] = []
    for c in aut["casos"]:
        add, rem = diff_de_linhas(c["antes"], c["depois"])
        g["autenticacao"].append(politica.analisar_autenticacao(pol, c["path"], c["antes"], c["depois"], add, rem))
    import gramatica_nivel1
    gram = json.load(open(os.path.join(AQUI, "casos-gramatica.json")))
    g["gramatica"] = [list(gramatica_nivel1.verificar(c["texto"], c["exigidos"] if "exigidos" in c else [c["texto"]])) for c in gram["casos"]]   # A20-04: sem "exigidos", o arquivo inteiro é o trecho revisado
    a21 = json.load(open(os.path.join(AQUI, "casos-gramatica-a21.json")))   # 22ª etapa (A21-01 a A21-03)
    g["gramatica_a21"] = [list(gramatica_nivel1.verificar(c["texto"], c["exigidos"])) for c in a21["casos"]]
    g["gramatica_a21_omitido"] = [list(gramatica_nivel1.verificar(c["texto"])) for c in a21["casos"]]   # A21-03: argumento omitido
    rastreados = subprocess.run(["git", "ls-files", "-z"], cwd=C.ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
    # A10-03: os textos que o inventário do Python leu. O TypeScript (área isolada) constrói o inventário dos MESMOS
    # textos: com o patch da Central eles são do commit-base, não do disco já alterado.
    exts = tuple(pol["inventario"]["extensoes"])
    textos = {}
    for r in sorted(r for r in rastreados if r.startswith("src/") and r.endswith(exts)):
        try:
            textos[r] = open(os.path.join(C.ROOT, r), encoding="utf-8", newline="").read()   # A16-07: sem traduzir CR
        except (UnicodeDecodeError, OSError):
            continue
    json.dump({"politica_sha": politica.sha_politica(pol), "rastreados": [r for r in rastreados if r], "textos": textos, "data_base": inv.data_base,
               "inventario": inv.resumo(), "sintetico": sint.resumo(),
               "sintetico_arquivos": SINTETICO, "cenarios": casos, "gabaritos": g}, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
