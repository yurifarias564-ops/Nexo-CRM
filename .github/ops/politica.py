#!/usr/bin/env python3
"""Motor da política de confiança da Central (fonte: .github/ops/politica.json).

Usado pelo validador (validate_patch.py) e pela conferência de publicação (publicar.py).
Sempre roda a partir da versão confiável da main: o patch nunca alcança este arquivo nem a
política (zona "autoprotecao"). A mesma lógica existe em src/lib/ops/politica.ts; os testes
guardiões exigem o mesmo resultado nos dois lados (inventário, classificação, achados e ordem).

O que faz:
  1. zona(path)             → em qual zona o caminho cai (nenhuma → recusar);
  2. checar_caminho(...)    → caminho seguro (traversal, caracteres, colisão de maiúsculas);
  3. Inventario             → grafo de dependências da main, reconstruído do código a cada
                              execução: privilégio direto e transitivo (imports, aliases,
                              reexportações, index), influência em pontos de entrada, módulos
                              compartilhados, imports não resolvidos e critérios do nível 1;
  4. classificar_patch(...) → nível de cada arquivo pelo que a alteração faz: conteúdo, rede,
                              exfiltração no navegador, fluxo de autenticação (arquivo da main
                              comparado com o arquivo reconstruído), dependências e imports
                              entre arquivos do mesmo patch.

Regras de paridade com o JavaScript: regex só com classes ASCII (re.ASCII), sem flags inline,
quebra de linha só por "\\n", espaços Unicode trocados por espaço comum, ordem determinística.

Limites (docs/seguranca/protecao-estrutural.md): análise estática e textual. Não prova ausência
de vulnerabilidade. Na dúvida, sobe o nível: nunca rebaixa.
"""
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
# A13-03 (14ª etapa): também nos módulos importados (bibliotecas), não só nos pontos de entrada: um subprocesso que
# importa este módulo diretamente passa a ter os módulos do mecanismo resolvidos por caminho antes do primeiro import.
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

import gramatica_nivel1

AQUI = os.path.dirname(os.path.abspath(__file__))
CAMINHO_POLITICA = os.path.join(AQUI, "politica.json")


def carregar(caminho=CAMINHO_POLITICA):
    return json.load(open(caminho, encoding="utf-8"))


def canonico(obj):
    """JSON canônico (chaves ordenadas, sem espaços): o mesmo texto em Python e em TypeScript."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha_politica(pol):
    return hashlib.sha256(canonico(pol).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------------------------
# Regex com a mesma semântica do JavaScript (sem flag u): \w, \b e \s só ASCII.
# ------------------------------------------------------------------------------------------
_rx_cache = {}


def compilar(regex, flags=""):
    chave = (regex, flags)
    if chave not in _rx_cache:
        f = re.ASCII
        if "i" in flags:
            f |= re.I
        if "m" in flags:
            f |= re.M
        if "s" in flags:
            f |= re.S
        _rx_cache[chave] = re.compile(regex, f)
    return _rx_cache[chave]


def rx_de(spec):
    return compilar(spec["regex"], spec.get("flags", ""))


_ESPACOS_UNICODE = {c: " " for c in [0xA0, 0x1680, 0x202F, 0x205F, 0x3000, 0xFEFF] + list(range(0x2000, 0x200B))}
_TERMINADORES = re.compile("\r\n|[\r\u2028\u2029]")


def normalizar_texto(t):
    """Troca espaços Unicode por espaço comum e os terminadores de linha do ECMAScript (CRLF, CR, U+2028, U+2029) por
    LF (mesmo tratamento em politica.ts). A16-07: até a 16ª etapa o CR era apagado e U+2028/U+2029 viravam espaço, o
    que juntava linhas que o JavaScript separa. Mesmo assim, a gramática do nível 1 não usa este texto: confere o bruto."""
    return _TERMINADORES.sub("\n", t).translate(_ESPACOS_UNICODE)


# ------------------------------------------------------------------------------------------
# Padrões de caminho (glob): ** atravessa pastas, * e ? não. Mesma tradução em politica.ts.
# ------------------------------------------------------------------------------------------
def glob_re(padrao):
    out, i = "", 0
    while i < len(padrao):
        c = padrao[i]
        if padrao.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif padrao.startswith("**", i):
            out += ".*"
            i += 2
        elif c == "*":
            out += "[^/]*"
            i += 1
        elif c == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(c)
            i += 1
    return re.compile("^" + out + "$")


_cache = {}


def _rx(padrao):
    if padrao not in _cache:
        _cache[padrao] = glob_re(padrao.lower())
    return _cache[padrao]


def casa(path, padroes):
    p = path.lower()  # comparação sem maiúsculas: "SRC/Proxy.ts" cai na mesma zona de "src/proxy.ts"
    return any(_rx(x).match(p) for x in padroes)


def zona(pol, path):
    """Primeira zona que casa (as mais restritivas vêm primeiro). Nenhuma → padrão (recusar)."""
    for z in pol["zonas"]:
        if casa(path, z["padroes"]):
            return z
    return dict(pol["padrao"], nome="desconhecido")


def checar_caminho(pol, path, existentes_lower=None):
    """Devolve o motivo da recusa, ou None se o caminho é seguro."""
    regras = pol["caminho"]
    if not path or path.startswith("/") or "\\" in path or "\0" in path:
        return "caminho inválido"
    if not re.match(regras["caracteres_permitidos"], path):
        return "caminho com caracteres não permitidos"
    if posixpath.normpath(path) != path or path.startswith("../") or "/../" in path or path in (".", ".."):
        return "caminho não normalizado"
    if any(seg in ("", ".", "..") for seg in path.split("/")):
        return "caminho não normalizado"
    if path.count("/") >= regras["profundidade_maxima"]:
        return "caminho profundo demais"
    if existentes_lower is not None:
        real = existentes_lower.get(path.lower())
        if real is not None and real != path:
            return f"colide com {real} (diferença só de maiúsculas/minúsculas)"
    return None


# ------------------------------------------------------------------------------------------
# Texto: comentários e strings (para achar blocos e checagens sem se enganar com texto).
# ------------------------------------------------------------------------------------------
def sanitizar(texto):
    """(sem_comentarios, estrutura), ambos com o mesmo tamanho do texto.
    sem_comentarios: comentários viram espaços. estrutura: comentários e conteúdo de strings viram espaços."""
    n = len(texto)
    semc = list(texto)
    est = list(texto)
    i = 0
    while i < n:
        c = texto[i]
        d = texto[i + 1] if i + 1 < n else ""
        if c == "/" and d == "/":
            j = texto.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                semc[k] = " "
                est[k] = " "
            i = j
            continue
        if c == "/" and d == "*":
            j = texto.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if texto[k] != "\n":
                    semc[k] = " "
                    est[k] = " "
            i = j
            continue
        if c in "\"'`":
            j = i + 1
            while j < n and texto[j] != c:
                if texto[j] == "\\":
                    j += 1
                elif c != "`" and texto[j] == "\n":
                    break
                j += 1
            for k in range(i + 1, min(j, n)):
                if texto[k] != "\n":
                    est[k] = " "
            i = j + 1
            continue
        i += 1
    return "".join(semc), "".join(est)


_ESP = " \t\n\r\x0b\x0c"


def _lstrip(s):
    return s.lstrip(_ESP)


def _strip(s):
    return s.strip(_ESP)


def linhas(texto):
    return texto.split("\n")


def linhas_do_patch(trecho):
    add, rem = [], []
    for l in linhas(trecho):
        if l.startswith("+++") or l.startswith("---"):
            continue
        if l.startswith("+"):
            add.append(l[1:])
        elif l.startswith("-"):
            rem.append(l[1:])
    return add, rem


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.ASCII)


def aplicar_trecho(antigo, trecho):
    """Arquivo depois do patch, a partir do arquivo da main e do trecho do diff (sem executar
    nada e sem tolerância: qualquer divergência devolve None)."""
    orig = linhas(antigo)
    out = []
    i = 0
    hunk = None
    for l in linhas(trecho):
        m = _HUNK.match(l)
        if m:
            ini = int(m.group(1))
            qtd = m.group(2)
            inicio = ini if qtd == "0" else ini - 1
            if inicio < i or inicio > len(orig):
                return None
            out.extend(orig[i:inicio])
            i = inicio
            hunk = True
            continue
        if not hunk:
            continue
        if l.startswith("\\"):
            continue
        if l == "":
            continue
        if l.startswith(" "):
            if i >= len(orig) or orig[i] != l[1:]:
                return None
            out.append(orig[i])
            i += 1
        elif l.startswith("-"):
            if i >= len(orig) or orig[i] != l[1:]:
                return None
            i += 1
        elif l.startswith("+"):
            out.append(l[1:])
        else:
            return None
    out.extend(orig[i:])
    return "\n".join(out)


# ------------------------------------------------------------------------------------------
# Inventário da main: grafo de dependências reconstruído a partir do código atual.
# ------------------------------------------------------------------------------------------
def _local(pol, spec):
    return any(spec.startswith(p) for p in pol["inventario"]["prefixos_locais"])


def resolver_import(pol, origem, spec, existentes):
    """Caminho do arquivo importado, ou None (pacote externo ou caminho local não resolvido)."""
    inv = pol["inventario"]
    base = None
    for alias, destino in inv["aliases"].items():
        if spec.startswith(alias):
            base = destino + spec[len(alias):]
    if base is None:
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(origem), spec))
        elif spec.startswith("src/"):
            base = spec
        else:
            return None
    base = base.split("?")[0].rstrip("/")
    for cand in [base] + [base + e for e in inv["extensoes"]] + [base + "/index" + e for e in inv["extensoes"]]:
        if cand in existentes:
            return cand
    return None


class Inventario:
    def __init__(self, pol, raiz=None, arquivos=None, textos=None, data_base=None):
        """Lê o repositório confiável (git ls-files) ou recebe arquivos e textos prontos (testes).
        data_base (A12-03): época do committer do commit em HEAD (o commit-base), base do teto das migrações."""
        self.pol = pol
        self.raiz = raiz
        if data_base is None and arquivos is None:
            r = subprocess.run(["git", "log", "-1", "--format=%ct", "HEAD"], cwd=raiz, capture_output=True, text=True)
            data_base = int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None
        self.data_base = data_base
        cfg = pol["inventario"]
        exts = tuple(cfg["extensoes"])
        if arquivos is None:
            r = subprocess.run(["git", "ls-files", "-z"], cwd=raiz, capture_output=True)
            if r.returncode != 0:
                raise SystemExit("inventário: não foi possível listar os arquivos do repositório")
            arquivos = {p for p in r.stdout.decode("utf-8").split("\0") if p}
            textos = {}
            for p in sorted(arquivos):
                if p.startswith("src/") and p.endswith(exts):
                    try:
                        textos[p] = open(os.path.join(raiz, p), encoding="utf-8", newline="").read()   # A16-07: sem traduzir CR
                    except (UnicodeDecodeError, OSError):
                        continue
        self.arquivos = set(arquivos)
        self.lower = {p.lower(): p for p in self.arquivos}
        self.texto = {p: normalizar_texto(t) for p, t in textos.items() if p.startswith("src/") and p.endswith(exts)}
        # A16-07: a gramática do nível 1 confere o texto BRUTO (a normalização troca U+2028/U+2029 por espaço e tira o
        # CR, o que esconderia código que o JavaScript executa depois de um comentário //)
        self.bruto = {p: t for p, t in textos.items() if p in self.texto}
        caminhos = sorted(self.texto)

        rx_imp = rx_de(cfg["import"])
        rx_calc = rx_de(cfg["import_calculado"])
        self.specs = {}
        self.imports = {}
        self.nao_resolvidos = {}
        self.calculados = set()
        for p in caminhos:
            t = self.texto[p]
            lista = []
            for spec in rx_imp.findall(t):
                lista.append((spec, resolver_import(pol, p, spec, self.arquivos), _local(pol, spec)))
            self.specs[p] = lista
            self.imports[p] = {a for _, a, _ in lista if a and a in self.texto}
            nr = sorted({s for s, a, l in lista if l and a is None})
            if nr:
                self.nao_resolvidos[p] = nr
            if rx_calc.search(t):
                self.calculados.add(p)

        # Categorias diretas (pelo conteúdo)
        self.diretas = {}
        for p in caminhos:
            cats = [c["id"] for c in cfg["categorias"] if rx_de(c).search(self.texto[p])]
            if cats:
                self.diretas[p] = cats
        self.privilegiados = {p for p, c in self.diretas.items() if "privilegio" in c}

        # Importadores (grafo reverso)
        self.importadores = {p: set() for p in caminhos}
        for p in caminhos:
            for d in self.imports[p]:
                self.importadores[d].add(p)

        # Herança: quem depende (direta ou indiretamente) de um módulo com a categoria
        self.herdadas = {}
        for c in cfg["categorias"]:
            cat = c["id"]
            fontes = [p for p in caminhos if cat in self.diretas.get(p, [])]
            origem = {p: p for p in fontes}
            fila = list(fontes)
            k = 0
            while k < len(fila):
                atual = fila[k]
                k += 1
                for imp in sorted(self.importadores[atual]):
                    if cat in self.diretas.get(imp, []) or cat in self.herdadas.get(imp, {}):
                        continue
                    self.herdadas.setdefault(imp, {})[cat] = [atual, origem[atual]]
                    origem[imp] = origem[atual]
                    fila.append(imp)

        # Raízes sensíveis: zonas "sensivel" e "autoprotecao" no código de servidor
        self.raizes = sorted(p for p in caminhos if zona(pol, p).get("nome") in ("sensivel", "autoprotecao")
                             and (p.startswith(("src/lib/", "src/app/api/")) or p in ("src/proxy.ts", "src/middleware.ts", "src/instrumentation.ts")))
        self.dependencia_de = {}
        fila = list(self.raizes)
        for r in self.raizes:
            self.dependencia_de[r] = r
        k = 0
        while k < len(fila):
            atual = fila[k]
            k += 1
            for dep in sorted(self.imports.get(atual, ())):
                if dep not in self.dependencia_de:
                    self.dependencia_de[dep] = self.dependencia_de[atual]
                    fila.append(dep)

        # Influência: de quais tipos de ponto de entrada cada módulo faz parte (direta ou indiretamente)
        self.influencia = {}
        for e in cfg["entradas"]:
            if "caminho" in e:
                rx = compilar(e["caminho"])
                entradas = [p for p in caminhos if rx.search(p)]
            else:
                rx = rx_de({"regex": e["texto"], "flags": e.get("flags", "")})
                entradas = [p for p in caminhos if rx.search(self.texto[p])]
            vistos = set(entradas)
            fila = list(entradas)
            k = 0
            while k < len(fila):
                atual = fila[k]
                k += 1
                for dep in sorted(self.imports.get(atual, ())):
                    if dep not in vistos:
                        vistos.add(dep)
                        fila.append(dep)
            for p in vistos:
                self.influencia.setdefault(p, []).append(e["id"])
        criticas, tela = set(cfg["entradas_criticas"]), set(cfg["entradas_de_tela"])
        self.compartilhados = sorted(p for p, ks in self.influencia.items() if set(ks) & criticas and set(ks) & tela)

        # Módulos "perigosos de importar": privilegiados (direto ou herdado) ou sensíveis
        self.modulos_privilegiados = self.privilegiados | set(self.raizes)
        self._conhecidos = None

        # Rede: nível das chamadas de rede de cada módulo (instâncias compartilhadas)
        self.rede_nivel = {}
        for p in caminhos:
            if "rede" in self.diretas.get(p, []):
                a = analisar_rede(pol, self.texto[p], self.hosts_conhecidos())
                if a:
                    self.rede_nivel[p] = max(n for n, _ in a)

        # Critérios do nível 1 (próprios do arquivo + dependências fora dos critérios)
        n1 = pol["nivel1"]
        lista_n1 = {e["caminho"]: e for e in n1["lista"]}
        self.proprios_n1 = {}
        for p in caminhos:
            mot = []
            if not (p.startswith(n1["prefixo"]) and p.endswith(n1["extensao"])):
                mot.append("não é lógica em " + n1["prefixo"] + "*" + n1["extensao"])
            t = self.texto[p]
            for regra in n1["proibido"]:
                if rx_de(regra).search(t):
                    mot.append(regra["motivo"])
            entrada = lista_n1.get(p)
            motivo_g, exportados = gramatica_nivel1.verificar(self.bruto[p], entrada.get("retornos_exigidos", []) if entrada else [])   # A19-01: sem trecho revisado, nada de regex
            if motivo_g:
                mot.append(f"fora da gramática do nível 1 ({motivo_g})")
            if entrada is not None:
                if hashlib.sha256(t.encode("utf-8")).hexdigest() != entrada["sha256_revisado"]:
                    mot.append("conteúdo na main diferente do revisado (hash)")
                elif exportados != entrada["exportados"]:
                    mot.append("exports ou assinatura diferentes do revisado")
            for spec, alvo, local in self.specs[p]:
                if local and alvo is None:
                    mot.append(f"importa caminho que não dá para resolver ({spec})")
                elif not local and spec not in n1["pacotes_permitidos"]:
                    mot.append(f"importa pacote externo ({spec})")
            if p in self.calculados:
                mot.append("tem import calculado")
            for c in cfg["categorias"]:
                h = self.herdadas.get(p, {}).get(c["id"])
                if h:
                    mot.append(f"herda '{c['id']}' por dependência ({h[1]})")
            raiz = self.dependencia_de.get(p)
            if raiz and raiz != p:
                mot.append(f"é usado por arquivo sensível ({raiz})")
            crit = [k for k in self.influencia.get(p, []) if k in criticas]
            if crit:
                mot.append("influencia ponto de entrada crítico (" + ", ".join(crit) + ")")
            self.proprios_n1[p] = mot
        ok = {p for p in caminhos if not self.proprios_n1[p]}
        mudou = True
        while mudou:
            mudou = False
            for p in sorted(ok):
                if any(d not in ok for d in self.imports[p]):
                    ok.discard(p)
                    mudou = True
        self.elegiveis_n1 = ok

    def hosts_conhecidos(self):
        if self._conhecidos is None:
            hosts = set(self.pol.get("hosts_conhecidos_extras", []))
            rx = compilar(self.pol["rede"]["host_literal"])
            for p in sorted(self.texto):
                hosts.update(h.lower() for h in rx.findall(self.texto[p]))
            self._conhecidos = hosts
        return self._conhecidos

    def inelegibilidade(self, path):
        """Motivos pelos quais o arquivo NÃO cumpre os critérios do nível 1 hoje ([] = cumpre)."""
        if path not in self.texto:
            return ["não é código analisável pelo inventário (ex.: CSS ou JSON)" if path in self.arquivos else "arquivo não existe na main"]
        mot = list(self.proprios_n1[path])
        for d in sorted(self.imports[path]):
            if d not in self.elegiveis_n1:
                mot.append(f"importa módulo fora dos critérios ({d})")
        return mot

    def resumo(self):
        """Resumo serializável (comparado com o TypeScript no teste de paridade)."""
        return {
            "arquivos_analisados": len(self.texto),
            "privilegiados": sorted(self.privilegiados),
            "raizes": list(self.raizes),
            "dependencia_de": dict(sorted(self.dependencia_de.items())),
            "diretas": dict(sorted(self.diretas.items())),
            "herdadas": {p: self.herdadas[p] for p in sorted(self.herdadas)},
            "influencia": {p: self.influencia[p] for p in sorted(self.influencia)},
            "compartilhados": self.compartilhados,
            "nao_resolvidos": dict(sorted(self.nao_resolvidos.items())),
            "calculados": sorted(self.calculados),
            "rede_nivel": dict(sorted(self.rede_nivel.items())),
            "elegiveis_nivel1": sorted(self.elegiveis_n1),
            "hosts_conhecidos": sorted(self.hosts_conhecidos()),
        }


# ------------------------------------------------------------------------------------------
# Destino de rede. Mesma regra em src/lib/ops/politica.ts (analisarRede); padrões em
# politica.json ("rede"). Conservadora: o que não dá para determinar com segurança é nível 3.
# ------------------------------------------------------------------------------------------
_ABSOLUTO = re.compile(r"(?:https?:)?//", re.ASCII)
_HOST = re.compile(r"(?:https?:)?//([^/?#]*)", re.ASCII)


def _destino_do_argumento(arg):
    """None se o destino é fixo (URL literal ou caminho do próprio app); senão o motivo do nível 3."""
    if not arg:
        return "chamada de rede sem destino legível"
    q = arg[0]
    if q in "\"'":
        fim = arg.find(q, 1)
        if fim < 0:
            return "destino de rede ilegível"
        lit, resto = arg[1:fim], _lstrip(arg[fim + 1:])
        if _ABSOLUTO.match(lit):
            if resto.startswith("+") and _HOST.match(lit).group(0) == lit:
                return "host montado por concatenação"
        elif resto.startswith("+") and not lit.startswith("/"):
            return "destino montado por concatenação"
        return None
    if q == "`":
        fim = arg.find("`", 1)
        lit = arg[1:fim] if fim > 0 else arg[1:]
        i = lit.find("${")
        fixo = lit if i < 0 else lit[:i]
        if _ABSOLUTO.match(fixo):
            m = _HOST.match(fixo)
            if not m.group(1) or (i >= 0 and m.group(0) == fixo):
                return "host calculado em template literal"
            return None
        if i == 0:
            return "destino calculado em template literal"
        if fixo.startswith("/") or i < 0:
            return None
        return "destino calculado em template literal"
    return "chamada de rede com destino calculado (não dá para saber para onde vai)"


def _base_url(arg):
    """Valor de baseURL dentro do objeto passado ao axios.create (None se não houver)."""
    a = _lstrip(arg)
    if not a.startswith("{"):
        return None
    m = compilar(r"\bbaseURL\s*:\s*").search(a)
    return a[m.end():] if m else None


def analisar_rede(pol, texto, conhecidos):
    """Achados [(nível, motivo)] de rede no texto adicionado."""
    r = pol["rede"]
    if not compilar(r["menciona_rede"]).search(texto):
        return []
    achados = []
    for m in compilar(r["chamada"]).finditer(texto):
        motivo = _destino_do_argumento(_lstrip(texto[m.end():m.end() + 400]))
        if motivo:
            achados.append((r["nivel_destino_calculado"], motivo))
    achou_open = False
    for esp in r["especiais"]:
        for m in compilar(esp["regex"]).finditer(texto):
            if esp["id"] == "xhr_open":
                achou_open = True
            arg = texto[m.end():m.end() + 400]
            if esp["argumento"] == "baseURL":
                arg = _base_url(arg)
                if arg is None:
                    achados.append((r["nivel_destino_calculado"], esp["motivo"]))
                    continue
            if _destino_do_argumento(_lstrip(arg)):
                achados.append((r["nivel_destino_calculado"], esp["motivo"]))
    if not achou_open and compilar(r["xhr_sem_open"]["regex"]).search(texto):
        achados.append((r["nivel_destino_calculado"], r["xhr_sem_open"]["motivo"]))
    if compilar(r["host_calculado"]).search(texto):
        achados.append((r["nivel_destino_calculado"], "host de rede calculado (template literal ou concatenação)"))
    hosts = sorted({h.lower() for h in compilar(r["host_literal"]).findall(texto)})
    novos = [h for h in hosts if h not in conhecidos]
    if novos:
        achados.append((r["nivel_destino_novo"], "acesso externo a destino novo: " + ", ".join(novos[:5])))
    if not achados:
        achados.append((r["nivel_destino_conhecido"], "chamada de rede para destino fixo e conhecido"))
    return achados


# ------------------------------------------------------------------------------------------
# Exfiltração e execução no navegador (HTML/JSX, CSS, navegação, armazenamento, mensagens).
# ------------------------------------------------------------------------------------------
_ESQUEMA_ABS = re.compile(r"^(?:https?:|wss?:)?//", re.ASCII | re.I)
_ESQUEMA = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", re.ASCII)


def _host_de(url):
    m = re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//([^/?#]*)", url, re.ASCII)
    h = m.group(1) if m else ""
    h = h.rsplit("@", 1)[-1]
    h = h.split(":")[0]
    return h.lower()


def _literal(lit):
    """Classifica um endereço literal: (tipo, info)."""
    s = _strip(lit)
    sl = s.lower()
    if sl.startswith("javascript:") or sl.startswith("vbscript:"):
        return ("script", "endereço javascript:")
    if s == "" or sl.startswith(("mailto:", "tel:", "sms:", "#", "data:", "blob:")):
        return ("seguro", "")
    if _ESQUEMA_ABS.match(s):
        h = _host_de(s)
        if not h:
            return ("calculado", "endereço sem host legível")
        return ("fixo", h)
    if _ESQUEMA.match(s):
        return ("calculado", "esquema de endereço não reconhecido")
    return ("relativo", "")


def _expressao(arg):
    """Avalia uma expressão JS usada como destino: string, template ou outra coisa."""
    a = _lstrip(arg)
    if not a:
        return ("calculado", "destino ilegível")
    q = a[0]
    if q in "\"'":
        fim = a.find(q, 1)
        if fim < 0:
            return ("calculado", "destino ilegível")
        lit, resto = a[1:fim], _lstrip(a[fim + 1:])
        if resto.startswith("+"):
            if _ESQUEMA_ABS.match(lit):
                m = re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//[^/?#]*", lit, re.ASCII)
                if m.group(0) == lit:
                    return ("calculado", "host montado por concatenação")
                return _literal(lit)
            if lit.startswith("/") and not lit.startswith("//"):
                return ("relativo", "")
            return ("calculado", "destino montado por concatenação")
        return _literal(lit)
    if q == "`":
        fim = a.find("`", 1)
        lit = a[1:fim] if fim > 0 else a[1:]
        i = lit.find("${")
        if i < 0:
            return _literal(lit)
        fixo = lit[:i]
        if _ESQUEMA_ABS.match(fixo):
            m = re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//([^/?#]*)", fixo, re.ASCII)
            if not m.group(1) or m.group(0) == fixo:
                return ("calculado", "host calculado em template literal")
            return ("fixo", _host_de(fixo))
        if fixo.startswith("/") and not fixo.startswith("//"):
            return ("relativo", "")
        if fixo.startswith(("#", "?")):
            return ("relativo", "")
        return ("calculado", "destino calculado em template literal")
    return ("calculado", "destino calculado (não dá para saber para onde vai)")


def _avaliar_destino(arg, modo):
    a = _lstrip(arg)
    if modo == "css":
        if a[:1] in ("\"", "'"):
            fim = a.find(a[0], 1)
            return _literal(a[1:fim] if fim > 0 else a[1:])
        fim = a.find(")")
        valor = _strip(a[:fim] if fim >= 0 else a)
        if valor.startswith("var(") or "$" in valor:
            return ("calculado", "endereço calculado em CSS")
        return _literal(valor)
    if a.startswith("{"):
        return _expressao(a[1:])
    return _expressao(a)


def analisar_navegador(pol, texto, conhecidos):
    """Achados [(nível, motivo)] de exfiltração e execução no navegador no texto adicionado."""
    cfg = pol["navegador"]
    achados = []
    for regra in cfg["sempre"]:
        if rx_de(regra).search(texto):
            achados.append((regra["nivel"], regra["motivo"]))
    if rx_de(cfg["armazenamento"]).search(texto):
        s = cfg["armazenamento_sensivel"]
        if rx_de(s).search(texto):
            achados.append((s["nivel"], s["motivo"]))
        else:
            achados.append((cfg["armazenamento"]["nivel"], cfg["armazenamento"]["motivo"]))
    for d in cfg["destinos"]:
        for m in rx_de(d).finditer(texto):
            tipo, info = _avaliar_destino(texto[m.end():m.end() + 400], d["argumento"])
            if tipo in ("relativo", "seguro"):
                continue
            if tipo == "script":
                achados.append((cfg["nivel_calculado"], f"{d['motivo']}: {info}"))
            elif tipo == "calculado":
                achados.append((cfg["nivel_calculado"], f"{d['motivo']}: {info}"))
            elif info in conhecidos:
                achados.append((cfg["nivel_conhecido"], f"{d['motivo']}: domínio conhecido ({info})"))
            else:
                achados.append((cfg["nivel_novo"], f"{d['motivo']}: domínio novo ({info})"))
    novos = sorted({h.lower() for h in compilar(pol["rede"]["host_literal"]).findall(texto)} - set(conhecidos))
    if novos:
        dn = cfg["dominio_novo_no_texto"]
        achados.append((dn["nivel"], f"{dn['motivo']}: " + ", ".join(novos[:5])))
    return achados


# ------------------------------------------------------------------------------------------
# Autenticação: fluxo de controle das checagens de sessão e autorização.
# ------------------------------------------------------------------------------------------
def _abre_bloco(est, pos):
    prof = 0
    for k in range(pos - 1, -1, -1):
        ch = est[k]
        if ch == "}":
            prof += 1
        elif ch == "{":
            if prof == 0:
                return k
            prof -= 1
    return -1


def guardas(pol, texto):
    """Checagens de sessão/autorização no texto: [{nome, regiao, condicional, engolido}]."""
    cfg = pol["autenticacao"]
    semc, est = sanitizar(texto)
    cond = rx_de(cfg["condicional"])
    engol = rx_de(cfg["erro_engolido"])
    defin = compilar(r"function\s+$")
    out = []
    for m in rx_de(cfg["guarda"]).finditer(est):
        pos = m.start(1)
        if defin.search(est[max(0, pos - 40):pos]):
            continue
        ab = _abre_bloco(est, pos)
        regiao = re.sub(r"\s+", "", semc[ab + 1:pos], flags=re.ASCII)
        ini = max(est.rfind(";", 0, pos), est.rfind("{", 0, pos), est.rfind("}", 0, pos))
        prefixo = est[ini + 1:pos]
        out.append({"nome": m.group(1), "regiao": regiao, "condicional": bool(cond.search(prefixo)),
                    "engolido": bool(engol.search(est[pos:pos + 400]))})
    return out


def analisar_autenticacao(pol, path, antigo, novo, add, rem):
    """Achados [(nível, motivo)] sobre checagens de sessão/autorização (main × depois do patch)."""
    cfg = pol["autenticacao"]
    n = cfg["nivel"]
    achados = []
    ga = guardas(pol, antigo) if antigo is not None else []
    gn = guardas(pol, novo) if novo is not None else []
    if antigo is not None and novo is not None:
        nomes = sorted({g["nome"] for g in ga})
        por = lambda lista, nome: [g for g in lista if g["nome"] == nome]
        for nome in nomes:
            if len(por(gn, nome)) < len(por(ga, nome)):
                achados.append((n, f"remove checagem de sessão ou autorização ({nome})"))
        for campo, motivo in (("regiao", "muda o que roda antes da checagem {} (retorno antecipado, condição ou ordem)"),
                              ("condicional", "a checagem {} passou a depender de uma condição"),
                              ("engolido", "o erro da checagem {} passou a ser ignorado")):
            for nome in nomes:
                a, b = por(ga, nome), por(gn, nome)
                for k in range(min(len(a), len(b))):
                    mudou = a[k][campo] != b[k][campo] if campo == "regiao" else (b[k][campo] and not a[k][campo])
                    if mudou:
                        achados.append((n, motivo.format(nome)))
                        break
    contexto = casa(path, cfg["caminhos_de_entrada"]) or bool(ga) or bool(gn)
    if contexto:
        lc, ta = rx_de(cfg["linha_condicao"]), rx_de(cfg["termos_autorizacao"])
        if any(lc.search(l) and ta.search(l) for l in add + rem):
            achados.append((n, "altera condição de autorização ou de sessão"))
    return achados


# ------------------------------------------------------------------------------------------
# Análise do conteúdo e classificação.
# ------------------------------------------------------------------------------------------
def _normalizar(texto):
    """Junta quebras e concatenações: "child_" + "process" → child_process; process . env → process.env."""
    t = re.sub(r"[\"'`]\s*\+\s*[\"'`]", "", texto, flags=re.ASCII)
    return re.sub(r"\s+", "", t, flags=re.ASCII)


def _pacotes_declarados():
    """Pacotes declarados no package.json do repositório (dependências diretas). Importar qualquer
    outro (dependência transitiva instalada, ou inexistente) é tratado como desconhecido."""
    try:
        pj = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "package.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    return frozenset(list(pj.get("dependencies", {})) + list(pj.get("devDependencies", {})))


PACOTES_DECLARADOS = _pacotes_declarados()


def pacote_de(spec):
    partes = spec.split("/")
    return "/".join(partes[:2]) if spec.startswith("@") else partes[0]


SISTEMA = ("child_process", "vm", "fs", "net", "dgram", "worker_threads", "cluster", "http", "https", "http2",
           "inspector", "module", "os", "process", "v8", "tls", "dns")


def analisar_conteudo(pol, inv, path, novo, trecho, no_patch=frozenset()):
    """(achados [(nível, motivo)], importa_do_patch [caminhos]) para um arquivo do patch."""
    achados = []
    importa = []
    trecho_bruto = trecho      # A16-07: o nível 1 confere o arquivo reconstruído a partir do texto bruto
    trecho = normalizar_texto(trecho)
    add, rem = linhas_do_patch(trecho)
    txt_add = "\n".join(add)
    txt_rem = "\n".join(rem)
    norm_add = _normalizar(txt_add)
    ext = posixpath.splitext(path)[1].lower()

    if ext not in pol["regras"]["extensoes_analisaveis"]:
        achados.append((pol["regras"]["extensao_desconhecida_nivel"], f"tipo de arquivo que a análise não cobre ({ext or 'sem extensão'})"))

    if ext == ".sql":
        if compilar(pol["sql_destrutivo"], "i").search(txt_add):
            achados.append((3, "SQL destrutivo (apaga ou desativa proteção)"))
        if compilar(pol["sql_permissao"], "i").search(txt_add):
            achados.append((3, "SQL que mexe em permissões, papéis, políticas de acesso ou rotinas agendadas"))
        return achados, importa

    for regra in pol["conteudo"]["adicionadas"]:
        if "caminhos" in regra and not casa(path, regra["caminhos"]):
            continue
        r = rx_de(regra)
        if r.search(txt_add) or r.search(norm_add):
            achados.append((regra["nivel"], regra["motivo"]))
    for regra in pol["conteudo"]["removidas"]:
        if rx_de(regra).search(txt_rem):
            achados.append((regra["nivel"], regra["motivo"]))

    if novo and compilar(r"(^|/)(route|middleware|proxy|instrumentation)\.(ts|js|mjs)$").search(path):
        achados.append((3, "cria um ponto de entrada novo (rota/middleware)"))

    # Imports acrescentados: privilégio direto, herdado, rede compartilhada, caminho não resolvido
    existentes = inv.arquivos | set(no_patch)
    z = zona(pol, path)
    for spec in rx_de(pol["inventario"]["import"]).findall(txt_add):
        alvo = resolver_import(pol, path, spec, existentes)
        local = _local(pol, spec)
        if alvo and alvo in no_patch and alvo != path:
            importa.append(alvo)
        if local and alvo is None:
            achados.append((3, f"importa caminho local que não dá para resolver ({spec})"))
        elif alvo and ("api_de_teste" in inv.diretas.get(alvo, []) or "api_de_teste" in inv.herdadas.get(alvo, {})):
            achados.append((3, f"importa módulo que usa as APIs de teste (node:assert/node:test) ({alvo})"))
        elif alvo and alvo in inv.modulos_privilegiados:
            achados.append((3, f"importa módulo privilegiado ou sensível ({alvo})"))
        elif alvo and "privilegio" in inv.herdadas.get(alvo, {}):
            achados.append((3, f"importa módulo que usa a chave de serviço indiretamente ({alvo} → {inv.herdadas[alvo]['privilegio'][1]})"))
        elif alvo and alvo in inv.rede_nivel:
            n = inv.rede_nivel[alvo]
            achados.append((n, f"usa módulo com chamadas de rede de destino indeterminado ({alvo})" if n >= 3 else f"usa módulo que faz chamadas de rede ({alvo})"))
        elif not local and spec not in pol.get("modulos_sistema_permitidos", []) and (
                spec.startswith("node:") or spec.split("/")[0] in SISTEMA or spec.split("/")[0] in pol.get("modulos_nativos", [])):
            achados.append((3, f"importa módulo do sistema que a análise não libera ({spec})"))
        elif not local and spec not in pol.get("modulos_sistema_permitidos", []) and pacote_de(spec) not in PACOTES_DECLARADOS:
            achados.append((pol["pacotes_nao_declarados_nivel"], f"importa pacote que não está declarado no package.json ({pacote_de(spec)})"))
        if z.get("nome") == "nivel1_lista" and not (alvo and alvo in inv.elegiveis_n1 and casa(alvo, z["padroes"])):
            achados.append((pol["nivel1"]["nivel_fora_dos_criterios"], f"acrescenta import fora da lista do nível 1 ({spec})"))

    conhecidos = inv.hosts_conhecidos()
    achados.extend(analisar_rede(pol, txt_add, conhecidos))
    achados.extend(analisar_navegador(pol, txt_add, conhecidos))

    depois = None
    if path.startswith("src/"):
        antigo = None if novo else inv.texto.get(path)
        if antigo is not None:
            depois = aplicar_trecho(antigo, trecho)
            if depois is None:
                achados.append((3, "não foi possível reconstruir o arquivo para conferir o fluxo de autenticação"))
        elif novo:
            depois = txt_add
        achados.extend(analisar_autenticacao(pol, path, antigo, depois, add, rem))

    if z.get("nome") == "nivel1_lista":
        n1 = pol["nivel1"]
        for regra in n1["proibido"]:
            if rx_de(regra).search(txt_add):
                achados.append((n1["nivel_fora_dos_criterios"], f"a alteração {regra['motivo']} (fora do nível 1)"))
        entrada = next((e for e in n1["lista"] if e["caminho"] == path), None)
        antigo_bruto = None if novo else inv.bruto.get(path)
        if novo:
            depois_bruto = "\n".join(linhas_do_patch(trecho_bruto)[0])
        else:
            depois_bruto = None if antigo_bruto is None else aplicar_trecho(antigo_bruto, trecho_bruto)
        if depois_bruto is None:
            achados.append((n1["nivel_fora_dos_criterios"], "não foi possível reconstruir o arquivo do nível 1"))
        else:
            motivo_g, exportados = gramatica_nivel1.verificar(depois_bruto, entrada.get("retornos_exigidos", []) if entrada else [])
            if motivo_g:
                achados.append((n1["nivel_fora_dos_criterios"], f"fora da gramática do nível 1: {motivo_g}"))
            elif entrada is None or exportados != entrada["exportados"]:
                achados.append((n1["nivel_fora_dos_criterios"], "altera exports ou assinatura do arquivo do nível 1"))
    return achados, sorted(set(importa))


RX_MIGRACAO = re.compile(r"^supabase/migrations/([0-9]{14})_[^/]*$")


def timestamp_valido(ts):
    """AAAAMMDDHHMMSS com data e hora reais (sem datetime: a mesma regra é escrita igual no TypeScript)."""
    if not re.fullmatch(r"[0-9]{14}", ts or ""):
        return False
    a, me, d, h, mi, se = int(ts[:4]), int(ts[4:6]), int(ts[6:8]), int(ts[8:10]), int(ts[10:12]), int(ts[12:14])
    bissexto = a % 4 == 0 and (a % 100 != 0 or a % 400 == 0)
    dias = [31, 29 if bissexto else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return 2000 <= a <= 2999 and 1 <= me <= 12 and 1 <= d <= dias[me - 1] and h <= 23 and mi <= 59 and se <= 59


def motivo_ordem_migracao(z, inv, path):
    """Auditoria 10 (A10-10): por que uma migração NOVA não pode entrar (None = pode)."""
    m = RX_MIGRACAO.match(path)
    ts = m.group(1) if m else ""
    if not timestamp_valido(ts):
        return "migração com data e hora inválidas no nome (AAAAMMDDHHMMSS)"
    existentes = sorted(x.group(1) for x in (RX_MIGRACAO.match(p) for p in inv.arquivos) if x)
    if ts in existentes:
        return f"migração com o mesmo timestamp de outra já existente ({ts})"
    piso = max(existentes[-1:] + [z["ordem_cronologica"].get("ultima_versao_aplicada_producao", "")])
    if ts <= piso:
        return f"migração retroativa: {ts} não é posterior à última migração conhecida ({piso}); rodaria fora de ordem"
    # A12-03: teto determinístico (data do commit-base + teto_dias), nunca o relógio de quem valida
    dias = int(z["ordem_cronologica"].get("teto_dias", 0))
    if not isinstance(inv.data_base, int) or inv.data_base <= 0 or dias <= 0:
        return "data do commit-base desconhecida: migração nova não pode ser conferida contra o teto"
    teto = carimbo_utc(inv.data_base + dias * 86400)
    if ts > teto:
        return f"migração com timestamp no futuro: {ts} passa do teto ({teto} = data do commit-base + {dias} dias)"
    return None


def carimbo_utc(epoca):
    """AAAAMMDDHHMMSS em UTC (sem datetime: a mesma conta é escrita igual no TypeScript)."""
    dia, seg = divmod(int(epoca), 86400)
    # dias desde 1970-01-01 → data civil (algoritmo de Howard Hinnant, inteiro)
    z = dia + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    a = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    me = mp + 3 if mp < 10 else mp - 9
    a += 1 if me <= 2 else 0
    return f"{a:04d}{me:02d}{d:02d}{seg // 3600:02d}{seg % 3600 // 60:02d}{seg % 60:02d}"


def classificar_arquivo(pol, inv, path, novo, trecho, ensaio=False, no_patch=frozenset()):
    """{"acao": "recusar"|"classificar", "nivel": 1..3, "motivos": [...], "zona": nome, "importa": [...]}"""
    motivo_caminho = checar_caminho(pol, path, inv.lower)
    if motivo_caminho:
        return {"acao": "recusar", "nivel": 3, "zona": "caminho", "motivos": [motivo_caminho], "importa": []}
    if ensaio:
        if not casa(path, pol["modo_ensaio"]["permitidos"]):
            return {"acao": "recusar", "nivel": 3, "zona": "ensaio", "motivos": ["fora das pastas permitidas no ensaio"], "importa": []}
    z = zona(pol, path)
    if z.get("acao") == "recusar":
        return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": [z["motivo"]], "importa": []}
    if z.get("nome_obrigatorio") and not re.match(z["nome_obrigatorio"], path):
        return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": ["nome de arquivo fora do padrão desta área"], "importa": []}
    if z.get("somente_novos") and not novo:
        return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": ["só é permitido criar arquivo novo nesta área"], "importa": []}
    if z.get("ordem_cronologica") and novo:
        motivo = motivo_ordem_migracao(z, inv, path)
        if motivo:
            return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": [motivo], "importa": []}

    niveis = [(z["nivel"], f"zona {z['nome']}: {z['motivo']}")]
    if "novos_nivel" in z:
        niveis.append((z["novos_nivel"] if novo else z["existentes_nivel"],
                       "teste novo (exige aprovação humana)" if novo else "altera teste existente (exige aprovação humana)"))
    regras = pol["regras"]
    if novo and not ("novos_nivel" in z):
        niveis.append((regras["arquivo_novo_nivel_minimo"], "arquivo novo não herda autorização da pasta"))
    if path in inv.privilegiados:
        niveis.append((regras["arquivo_privilegiado_nivel_minimo"], pol["privilegio"]["motivo"]))
    h = inv.herdadas.get(path, {}).get("privilegio")
    if h:
        niveis.append((regras["arquivo_privilegiado_nivel_minimo"], f"usa a chave de serviço indiretamente ({h[1]})"))
    if path in inv.dependencia_de:
        raiz = inv.dependencia_de[path]
        if raiz != path:
            niveis.append((regras["dependencia_de_sensivel_nivel"], f"é usado por um arquivo sensível ({raiz})"))
    if z.get("nome") == "nivel1_lista":
        inel = inv.inelegibilidade(path)
        if inel:
            niveis.append((pol["nivel1"]["nivel_fora_dos_criterios"], "fora dos critérios do nível 1 hoje: " + inel[0]))
    achados, importa = analisar_conteudo(pol, inv, path, novo, trecho, no_patch)
    niveis.extend(achados)
    nivel = max(n for n, _ in niveis)
    motivos = [m for n, m in sorted(niveis, key=lambda x: -x[0]) if n == nivel] or [niveis[0][1]]
    return {"acao": "classificar", "nivel": nivel, "zona": z["nome"], "motivos": motivos[:6], "importa": importa}


def classificar_patch(pol, inv, arquivos, ensaio=False):
    """Classifica todos os arquivos do patch e propaga o nível pelos imports entre eles:
    quem importa um arquivo do mesmo patch fica pelo menos no nível dele."""
    no_patch = frozenset(a["path"] for a in arquivos)
    res = [dict(classificar_arquivo(pol, inv, a["path"], a["novo"], a["trecho"], ensaio, no_patch), path=a["path"]) for a in arquivos]
    # A10-10: duas migrações novas no mesmo patch com o mesmo timestamp (a ordem entre elas ficaria indefinida)
    vistos = {}
    for r in res:
        m = RX_MIGRACAO.match(r["path"])
        if m and r["acao"] == "classificar":
            if m.group(1) in vistos:
                for x in (r, vistos[m.group(1)]):
                    x.update({"acao": "recusar", "nivel": 3, "motivos": [f"duas migrações novas com o mesmo timestamp ({m.group(1)})"], "importa": []})
            else:
                vistos[m.group(1)] = r
    por = {r["path"]: r for r in res}
    mudou = True
    while mudou:
        mudou = False
        for r in res:
            if r["acao"] != "classificar":
                continue
            for t in r["importa"]:
                alvo = por.get(t)
                if alvo and alvo["nivel"] > r["nivel"]:
                    r["nivel"] = alvo["nivel"]
                    r["motivos"] = [f"importa {t}, alterado no mesmo patch (nível {alvo['nivel']})"]
                    mudou = True
    return res
