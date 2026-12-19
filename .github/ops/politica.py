#!/usr/bin/env python3
"""Motor da política de confiança da Central (fonte: .github/ops/politica.json).

Usado pelo validador (validate_patch.py) e pela conferência de publicação (publicar.py).
Sempre roda a partir da versão confiável da main: o patch nunca alcança este arquivo nem a
política (zona "autoprotecao").

O que faz:
  1. zona(path)            → em qual zona o caminho cai (proteção por padrão: nenhuma → recusar);
  2. checar_caminho(...)   → caminho seguro (sem traversal, sem caracteres estranhos, sem colisão
                              de maiúsculas/minúsculas com um arquivo existente);
  3. Inventario            → o que é sensível HOJE na main: arquivos com acesso privilegiado e tudo
                              de que os arquivos sensíveis dependem (grafo de imports);
  4. analisar_conteudo(...) → lê as linhas adicionadas e removidas e sobe o nível conforme o que a
                              alteração faz (chave de serviço, credenciais, rotas novas, rede,
                              execução de código, escrita no banco, verificações removidas...).

Limites (documentados em docs/seguranca/protecao-estrutural.md): é uma análise estática e textual.
Não prova ausência de vulnerabilidade. Na dúvida, sobe o nível: nunca rebaixa.
"""
import hashlib
import json
import os
import posixpath
import re
import subprocess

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
# Inventário da main: arquivos com acesso privilegiado e dependências dos arquivos sensíveis.
# Calculado a cada execução a partir do repositório confiável: arquivos novos que passem a usar
# recursos privilegiados entram sozinhos, sem lista manual.
# ------------------------------------------------------------------------------------------
IMPORT_RE = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(\s*|\brequire\s*\(\s*|^\s*import\s+)["']([^"']+)["']""", re.M)
EXTS = (".ts", ".tsx", ".js", ".mjs", ".cjs")


def resolver_import(origem, spec, existentes):
    if spec.startswith("@/"):
        base = "src/" + spec[2:]
    elif spec.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(origem), spec))
    else:
        return None  # pacote externo
    for cand in [base] + [base + e for e in EXTS] + [base + "/index" + e for e in EXTS]:
        if cand in existentes:
            return cand
    return None


class Inventario:
    def __init__(self, pol, raiz):
        self.pol = pol
        self.raiz = raiz
        # Só arquivos rastreados pelo git (o que existe de fato na versão confiável)
        r = subprocess.run(["git", "ls-files", "-z"], cwd=raiz, capture_output=True)
        if r.returncode != 0:
            raise SystemExit("inventário: não foi possível listar os arquivos do repositório")
        self.arquivos = {p for p in r.stdout.decode("utf-8").split("\0") if p}
        self.lower = {p.lower(): p for p in self.arquivos}
        self.texto = {}
        self.imports = {}
        marcadores = pol["privilegio"]["marcadores"]
        self.privilegiados = set()
        for p in self.arquivos:
            if p.startswith("src/") and p.endswith(EXTS):
                try:
                    t = open(os.path.join(raiz, p), encoding="utf-8").read()
                except (UnicodeDecodeError, OSError):
                    continue
                self.texto[p] = t
                self.imports[p] = {r for r in (resolver_import(p, s, self.arquivos) for s in IMPORT_RE.findall(t)) if r}
                if any(m in t for m in marcadores):
                    self.privilegiados.add(p)
        # Raízes sensíveis: tudo que cai nas zonas "sensivel" e "autoprotecao" dentro de src/
        # (só código de servidor: a tela da Central importa componentes visuais comuns)
        raizes = {p for p in self.texto if zona(pol, p).get("nome") in ("sensivel", "autoprotecao")
                  and (p.startswith(("src/lib/", "src/app/api/")) or p in ("src/proxy.ts", "src/middleware.ts", "src/instrumentation.ts"))}
        self.dependencia_de = {}
        pilha = list(raizes)
        for r in raizes:
            self.dependencia_de.setdefault(r, r)
        while pilha:
            atual = pilha.pop()
            for dep in self.imports.get(atual, ()):
                if dep not in self.dependencia_de:
                    self.dependencia_de[dep] = self.dependencia_de[atual]
                    pilha.append(dep)
        # Módulos "perigosos de importar": privilegiados ou sensíveis
        self.modulos_privilegiados = self.privilegiados | raizes

    def hosts_conhecidos(self):
        hosts = set(self.pol.get("hosts_conhecidos_extras", []))
        for t in self.texto.values():
            hosts.update(h.lower() for h in re.findall(self.pol["rede"]["host_literal"], t))
        return hosts


# ------------------------------------------------------------------------------------------
# Análise do conteúdo: o que a alteração faz (linhas adicionadas e removidas).
# ------------------------------------------------------------------------------------------
SEGREDO = r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE|SERVICE|CREDENTIAL|DATABASE|POSTGRES|JWT|SIGNING|WEBHOOK)"

# (id, nível, motivo, regex) — aplicadas ao texto adicionado (linha a linha e normalizado)
REGRAS_ADICIONADAS = [
    ("chave_servico", 3, "usa a chave de serviço do banco (supabaseAdmin / service role)", r"supabaseAdmin|service_role|SERVICE_ROLE|SUPABASE_SECRET_KEY"),
    ("env_segredo", 3, "lê credencial do ambiente", r"(process\.env\.|envOptional\(\s*[\"']|\benv\(\s*[\"'])[A-Z0-9_]*" + SEGREDO),
    ("env_dinamico", 3, "acesso ao ambiente por nome calculado (não dá para saber qual credencial)", r"process\.env\s*\[|process\[\s*[\"'`]env|\{[^}]*\}\s*=\s*process\.env|Object\.(keys|values|entries)\(\s*process\.env"),
    ("env_qualquer", 2, "lê variável de ambiente", r"process\.env|\benvOptional\(|\benv\(\s*[\"']"),
    ("exec_codigo", 3, "executa código ou comandos (child_process, eval, Function, vm)", r"child_process|\beval\s*\(|new\s+Function\s*\(|\bFunction\s*\(\s*[\"'`]|node:vm|from\s+[\"']vm[\"']|\bexecSync\b|\bspawnSync?\b|\bexecFile\b|WebAssembly\.|constructor\s*\.\s*constructor"),
    ("ofuscacao", 3, "possível ofuscação (base64, códigos de caractere, escapes)", r"\batob\s*\(|Buffer\.from\([^)]*base64|fromCharCode|(\\x[0-9a-fA-F]{2}){3,}|(\\u[0-9a-fA-F]{4}){3,}"),
    ("import_dinamico", 3, "import/require com destino calculado (não analisável)", r"\bimport\s*\(\s*[^\"'\s)]|\brequire\s*\(\s*[^\"'\s)]"),
    ("ponto_de_entrada", 3, "cria ou altera ponto de entrada (handler HTTP ou server action)", r"export\s+(async\s+)?function\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b|export\s+const\s+(GET|POST|PUT|PATCH|DELETE)\b|[\"']use server[\"']"),
    ("rede", 2, "faz chamada de rede", r"\bfetch\s*\(|\baxios\b|https?\.request\(|new\s+WebSocket\(|XMLHttpRequest|sendBeacon\(|new\s+EventSource\("),
    ("banco_exclusao", 3, "apaga dados no banco", r"\.delete\s*\(|\bdelete\s+from\b|\btruncate\b"),
    ("banco_escrita", 2, "escreve no banco", r"\.(insert|update|upsert|rpc)\s*\("),
    ("autorizacao", 2, "mexe em autenticação ou autorização", r"requireApiContext|getSessionContext|requireHouse|requireUser|requireAuth|is_house|\brole\b|organization_id|auth\.getUser|timingSafeEqual|createHmac|signature|authorization"),
    ("entrada_externa", 2, "recebe dados de fora (corpo, formulário ou parâmetros da requisição)", r"\b(req|request)\.(json|formData|text|arrayBuffer)\s*\(|searchParams|\bheaders\(\)"),
    ("arquivos", 2, "acessa o sistema de arquivos", r"node:fs|from\s+[\"']fs[\"']|\bwriteFile|\breadFile|\bunlink\(|\brmSync\b"),
    ("integracao", 2, "mexe em fila, webhook ou integração", r"webhook|queue|fila|cron|broadcast|scheduled_messages|z-api|evolution|graph\.facebook"),
    ("dados_clientes", 2, "mexe com dados de clientes", r"\.from\(\s*[\"'](leads|contacts|messages|conversations|customers|clientes|profiles|organizations)[\"']|\bcpf\b|\bcnpj\b"),
]

# Removidas: tirar uma verificação de segurança é tão grave quanto acrescentar acesso.
REGRAS_REMOVIDAS = [
    ("remove_verificacao", 3, "remove ou altera uma verificação de segurança",
     r"requireApiContext|getSessionContext|requireHouse|requireUser|requireAuth|is_house|organization_id|timingSafeEqual|createHmac|signature|verify|authorization|throw\s+new\s+HttpError\(\s*40[13]"),
    ("remove_privilegio", 3, "mexe em linha que usa a chave de serviço", r"supabaseAdmin|service_role|SERVICE_ROLE"),
]


def _normalizar(texto):
    """Junta quebras e concatenações: "child_" + "process" → child_process; process . env → process.env."""
    t = re.sub(r"[\"'`]\s*\+\s*[\"'`]", "", texto)
    return re.sub(r"\s+", "", t)


def linhas_do_patch(trecho):
    add, rem = [], []
    for l in trecho.splitlines():
        if l.startswith("+++") or l.startswith("---"):
            continue
        if l.startswith("+"):
            add.append(l[1:])
        elif l.startswith("-"):
            rem.append(l[1:])
    return add, rem


def analisar_conteudo(pol, inv, path, novo, trecho):
    """Achados [(nível, motivo)] para um arquivo do patch."""
    achados = []
    add, rem = linhas_do_patch(trecho)
    txt_add = "\n".join(add)
    txt_rem = "\n".join(rem)
    norm_add = _normalizar(txt_add)
    ext = posixpath.splitext(path)[1].lower()

    if ext not in pol["regras"]["extensoes_analisaveis"]:
        achados.append((pol["regras"]["extensao_desconhecida_nivel"], f"tipo de arquivo que a análise não cobre ({ext or 'sem extensão'})"))

    if ext == ".sql":
        if re.search(pol["sql_destrutivo"], txt_add, re.I):
            achados.append((3, "SQL destrutivo (apaga ou desativa proteção)"))
        if re.search(pol["sql_permissao"], txt_add, re.I):
            achados.append((3, "SQL que mexe em permissões, papéis, políticas de acesso ou rotinas agendadas"))
        return achados

    for _id, nivel, motivo, rx in REGRAS_ADICIONADAS:
        r = re.compile(rx, re.I if _id in ("dados_clientes", "integracao") else 0)
        if r.search(txt_add) or r.search(norm_add):
            achados.append((nivel, motivo))
    for _id, nivel, motivo, rx in REGRAS_REMOVIDAS:
        if re.search(rx, txt_rem, re.I):
            achados.append((nivel, motivo))

    # Rota nova ou arquivo de API novo: novo ponto de entrada
    if novo and re.search(r"(^|/)(route|middleware|proxy|instrumentation)\.(ts|js|mjs)$", path):
        achados.append((3, "cria um ponto de entrada novo (rota/middleware)"))

    # Imports de módulos privilegiados ou sensíveis (pega apelidos e reexportações)
    for spec in IMPORT_RE.findall(txt_add):
        alvo = resolver_import(path, spec, inv.arquivos)
        if alvo and alvo in inv.modulos_privilegiados:
            achados.append((3, f"importa módulo privilegiado ou sensível ({alvo})"))
        elif spec not in pol.get("modulos_sistema_permitidos", []) and (
                spec.startswith("node:") or spec.split("/")[0] in ("child_process", "vm", "fs", "net", "dgram", "worker_threads", "cluster",
                                                                    "http", "https", "http2", "inspector", "module", "os", "process", "v8", "tls", "dns")):
            achados.append((3, f"importa módulo do sistema que a análise não libera ({spec})"))

    # Destinos de rede (regra da política, igual à de politica.ts)
    achados.extend(analisar_rede(pol, txt_add, inv.hosts_conhecidos()))
    return achados


# ------------------------------------------------------------------------------------------
# Destino de rede. Mesma regra em src/lib/ops/politica.ts (analisarRede); padrões em
# politica.json ("rede"). Conservadora: o que não dá para determinar com segurança é nível 3.
# ------------------------------------------------------------------------------------------
_ABSOLUTO = re.compile(r"(?:https?:)?//")
_HOST = re.compile(r"(?:https?:)?//([^/?#]*)")


def _destino_do_argumento(arg):
    """None se o destino é fixo (URL literal ou caminho do próprio app); senão o motivo do nível 3."""
    if not arg:
        return "chamada de rede sem destino legível"
    q = arg[0]
    if q in "\"'":
        fim = arg.find(q, 1)
        if fim < 0:
            return "destino de rede ilegível"
        lit, resto = arg[1:fim], arg[fim + 1:].lstrip()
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


def analisar_rede(pol, texto, conhecidos):
    """Achados [(nível, motivo)] de rede no texto adicionado."""
    r = pol["rede"]
    if not re.search(r["menciona_rede"], texto):
        return []
    achados = []
    for m in re.finditer(r["chamada"], texto):
        motivo = _destino_do_argumento(texto[m.end():m.end() + 400].lstrip())
        if motivo:
            achados.append((r["nivel_destino_calculado"], motivo))
    if re.search(r["host_calculado"], texto):
        achados.append((r["nivel_destino_calculado"], "host de rede calculado (template literal ou concatenação)"))
    hosts = sorted({h.lower() for h in re.findall(r["host_literal"], texto)})
    novos = [h for h in hosts if h not in conhecidos]
    if novos:
        achados.append((r["nivel_destino_novo"], "acesso externo a destino novo: " + ", ".join(novos[:5])))
    if not achados:
        achados.append((r["nivel_destino_conhecido"], "chamada de rede para destino fixo e conhecido"))
    return achados


def classificar_arquivo(pol, inv, path, novo, trecho, ensaio=False):
    """{"acao": "recusar"|"classificar", "nivel": 1..3, "motivos": [...], "zona": nome}"""
    motivo_caminho = checar_caminho(pol, path, inv.lower)
    if motivo_caminho:
        return {"acao": "recusar", "nivel": 3, "zona": "caminho", "motivos": [motivo_caminho]}
    if ensaio:
        if not casa(path, pol["modo_ensaio"]["permitidos"]):
            return {"acao": "recusar", "nivel": 3, "zona": "ensaio", "motivos": ["fora das pastas permitidas no ensaio"]}
    z = zona(pol, path)
    if z.get("acao") == "recusar":
        return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": [z["motivo"]]}
    if z.get("nome_obrigatorio") and not re.match(z["nome_obrigatorio"], path):
        return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": ["nome de arquivo fora do padrão desta área"]}
    if z.get("somente_novos") and not novo:
        return {"acao": "recusar", "nivel": 3, "zona": z["nome"], "motivos": ["só é permitido criar arquivo novo nesta área"]}

    niveis = [(z["nivel"], f"zona {z['nome']}: {z['motivo']}")]
    if "novos_nivel" in z:
        niveis.append((z["novos_nivel"] if novo else z["existentes_nivel"],
                       "teste novo" if novo else "altera teste existente (exige aprovação humana)"))
    regras = pol["regras"]
    if novo and not ("novos_nivel" in z):
        niveis.append((regras["arquivo_novo_nivel_minimo"], "arquivo novo não herda autorização da pasta"))
    if path in inv.privilegiados:
        niveis.append((regras["arquivo_privilegiado_nivel_minimo"], pol["privilegio"]["motivo"]))
    if path in inv.dependencia_de:
        raiz = inv.dependencia_de[path]
        if raiz != path:
            niveis.append((regras["dependencia_de_sensivel_nivel"], f"é usado por um arquivo sensível ({raiz})"))
    niveis.extend(analisar_conteudo(pol, inv, path, novo, trecho))
    nivel = max(n for n, _ in niveis)
    motivos = [m for n, m in sorted(niveis, key=lambda x: -x[0]) if n == nivel] or [niveis[0][1]]
    return {"acao": "classificar", "nivel": nivel, "zona": z["nome"], "motivos": motivos[:6]}
