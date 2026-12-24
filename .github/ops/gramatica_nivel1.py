#!/usr/bin/env python3
"""Gramática sintática restritiva do nível 1 (lista positiva, falha fechada).

Por que existe: procurar palavras perigosas não basta. A auditoria do PR #7 mostrou que
`[]["constr" + "uctor"]["constr" + "uctor"]("...")()` executa código e
`g["fe" + "tch"]("ht" + "tps://...")` envia dados sem que nenhuma palavra proibida apareça inteira.

Aqui o arquivo só passa se TODO ele couber numa gramática mínima, derivada do que
src/lib/geo.ts realmente usa. Qualquer construção fora da lista (acesso calculado a
propriedade, atribuição, função anônima, template literal, import, chamada a algo que não é
explicitamente permitido, identificador global desconhecido...) recusa o nível 1.

Mesma gramática, mesma ordem e mesmas mensagens em src/lib/ops/politica.ts (verificarGramatica).
Os limites (o que a gramática não prova) estão em docs/seguranca/protecao-estrutural.md.
"""
import re

PALAVRAS = {"export", "function", "const", "return", "if", "else", "for", "of", "null", "true", "false"}
TIPOS = {"string", "number", "boolean", "null", "undefined"}
# Proibidos em qualquer lugar (identificador ou texto de string), além da lista positiva
BANIDOS = {"constructor", "prototype", "__proto__", "__defineGetter__", "__defineSetter__", "__lookupGetter__", "this", "Reflect",
           "Proxy", "eval", "Function", "globalThis", "global", "window", "self", "document", "process", "require", "import",
           "module", "exports", "fetch", "XMLHttpRequest", "WebSocket", "EventSource", "navigator", "getBuiltinModule",
           "arguments", "Object", "Symbol", "WebAssembly", "Atomics", "SharedArrayBuffer", "setTimeout", "setInterval",
           "setImmediate", "queueMicrotask", "Buffer", "Deno", "Bun", "call", "apply", "bind", "with", "new", "delete",
           "void", "typeof", "instanceof", "in", "async", "await", "yield", "class", "super", "let", "var", "debugger"}
# Globais que podem ser LIDOS; e, de cada um, o que pode ser chamado
GLOBAIS = {"Number": "chamavel", "decodeURIComponent": "chamavel", "Math": "objeto"}
MEMBROS_MATH = {"abs", "min", "max", "round", "floor", "ceil"}
# Métodos permitidos em valores (strings, arrays, regex) e propriedades de leitura
METODOS = {"trim", "match", "toLowerCase", "toUpperCase", "startsWith", "endsWith", "includes", "slice", "test"}
PROPRIEDADES = {"length"}
PONTUACAO = ["===", "!==", "<=", ">=", "&&", "||", "=>", "(", ")", "{", "}", "[", "]", ",", ";", ":", ".", "?", "|", "=", "!",
             "<", ">", "+", "-", "*", "/", "%"]
ANTES_DE_REGEX = {"(", ",", "=", "[", ":", "!", "&&", "||", "{", ";", "return", "?", "===", "!==", "<", ">", "<=", ">="}
_BANIDO_EM_TEXTO = re.compile(r"\b(" + "|".join(sorted(re.escape(b) for b in BANIDOS if len(b) > 3)) + r")\b", re.ASCII)


class Recusa(Exception):
    pass


# ------------------------------------------------------------------------------------------------- expressões regulares
# A15-03 (16ª etapa): o motor é o do V8 (backtracking). A gramática do nível 1 só aceita um SUBCONJUNTO de expressões
# regulares com tempo de execução previsível, conferido por uma análise da própria expressão (não por outra regex):
#   - sintaxe: literais, classes [..] (com faixas e negação), ".", "^", "$", \d \D \s \S \w \W e escapes de
#     pontuação; grupos (..) e (?:..); alternativa "|"; quantificadores ? * + {n} {n,} {n,m} (n, m <= 100), sem a forma
#     preguiçosa; flags: nenhuma ou "i". Fora disso (referência \1, lookaround, grupos nomeados, \p, \b, \u, \x,
#     flags g/y/m/s/u/d) → recusa.
#   - grupo repetido: só "?" num grupo (opcional). "+", "*" ou {..} num grupo → recusa: é o que permite quantificadores
#     aninhados e alternativas ambíguas repetidas (backtracking exponencial).
#   - quantificadores ilimitados encadeados: dois átomos com "*", "+" ou {n,} que podem vir um logo depois do outro
#     (só com coisas opcionais no meio, inclusive atravessando grupos) e cujos conjuntos de caracteres se sobrepõem →
#     recusa (backtracking polinomial de grau alto, como \d*\d*\d*x).
#   - tamanho: corpo com até 200 caracteres e até 12 quantificadores.
# O resto (custo linear ou quadrático no tamanho da entrada) é o limite documentado: a gramática não limita o tamanho
# do texto de entrada.
_ASCII = 128
_OUTRO = 128            # todo caractere fora do ASCII, como uma classe só
_TODOS = frozenset(range(_ASCII + 1))
_DIGITOS = frozenset(range(48, 58))
_PALAVRA = frozenset(list(range(48, 58)) + list(range(65, 91)) + list(range(97, 123)) + [95])
_ESPACO = frozenset([9, 10, 11, 12, 13, 32, _OUTRO])
_ESCAPE_CLASSE = {"d": _DIGITOS, "D": _TODOS - _DIGITOS, "w": _PALAVRA, "W": _TODOS - _PALAVRA, "s": _ESPACO, "S": _TODOS - _ESPACO}
_PONTUACAO_RX = set("\\/.-+*?()[]{}|^$!:,;=@#&%~'\"<> ")
_MAX_RX = 200
_MAX_QUANT = 12
_MAX_REP = 100


def _cod(ch):
    return ord(ch) if ord(ch) < _ASCII else _OUTRO


def _dobra(conj):
    """flag i: maiúsculas e minúsculas ASCII se equivalem."""
    out = set(conj)
    for c in conj:
        if 65 <= c <= 90:
            out.add(c + 32)
        elif 97 <= c <= 122:
            out.add(c - 32)
    return frozenset(out)


class _Regex:
    """Análise da expressão regular literal (corpo sem as barras). Nós: ("atomo", id), ("seq", [..]), ("alt", [..]),
    ("opc", nó). Átomos: conjunto de caracteres, mínimo e máximo (None = ilimitado)."""

    def __init__(self, corpo, linha, dobrar):
        self.c, self.i, self.linha, self.dobrar = corpo, 0, linha, dobrar
        self.atomos = []
        self.quant = 0

    def erro(self, motivo):
        _erro(self.linha, f"expressão regular {motivo}")

    def fim(self):
        return self.i >= len(self.c)

    def ver(self):
        return self.c[self.i] if self.i < len(self.c) else ""

    def analisar(self):
        no = self.alternativa()
        if not self.fim():
            self.erro(f"com '{self.ver()}' fora de lugar")
        return no

    def alternativa(self):
        ramos = [self.sequencia()]
        while self.ver() == "|":
            self.i += 1
            ramos.append(self.sequencia())
        return ramos[0] if len(ramos) == 1 else ("alt", ramos)

    def sequencia(self):
        itens = []
        while not self.fim() and self.ver() not in "|)":
            itens.append(self.item())
        return ("seq", itens)

    def item(self):
        ch = self.ver()
        if ch == "(":
            self.i += 1
            if self.c.startswith("?", self.i):
                if not self.c.startswith("?:", self.i):
                    self.erro("com grupo especial (lookaround, nome ou modificador) não permitido")
                self.i += 2
            dentro = self.alternativa()
            if self.ver() != ")":
                self.erro("com grupo sem fim")
            self.i += 1
            q = self.quantificador()
            if q is None:
                return dentro
            if q != (0, 1):
                self.erro("com grupo repetido (risco de backtracking catastrófico)")
            return ("opc", dentro)
        if ch in "^$":
            self.i += 1
            if self.ver() in ("?", "*", "+", "{"):
                self.erro("com âncora quantificada")
            return ("seq", [])
        conj = self.atomo()
        q = self.quantificador() or (1, 1)
        self.atomos.append((self.dobrar and _dobra(conj) or conj, q[0], q[1]))
        return ("atomo", len(self.atomos) - 1)

    def atomo(self):
        ch = self.ver()
        if ch == "[":
            return self.classe()
        if ch == "\\":
            return self.escape(fora_de_classe=True)
        if ch in "?*+{":
            self.erro("com quantificador sem átomo")
        if ch in "])}":
            self.erro(f"com '{ch}' sem par")
        self.i += 1
        if ch == ".":
            return _TODOS - frozenset([10, 13])
        return frozenset([_cod(ch)])

    def escape(self, fora_de_classe):
        if self.i + 1 >= len(self.c):
            self.erro("com escape no fim")
        e = self.c[self.i + 1]
        self.i += 2
        if e in _ESCAPE_CLASSE:
            return _ESCAPE_CLASSE[e]
        if e in _PONTUACAO_RX:
            return frozenset([_cod(e)])
        self.erro(f"com escape não permitido (\\{e})")

    def classe(self):
        self.i += 1
        neg = self.ver() == "^"
        if neg:
            self.i += 1
        conj, primeiro = set(), True
        while True:
            if self.fim():
                self.erro("com classe sem fim")
            ch = self.ver()
            if ch == "]" and not primeiro:
                self.i += 1
                break
            if ch == "[":
                self.erro("com '[' dentro de classe")
            if ch == "\\":
                parte = self.escape(fora_de_classe=False)
                conj |= parte
                primeiro = False
                continue
            self.i += 1
            if self.ver() == "-" and self.i + 1 < len(self.c) and self.c[self.i + 1] not in "]\\":
                fim = self.c[self.i + 1]
                self.i += 2
                if ord(fim) < ord(ch):
                    self.erro("com faixa invertida em classe")
                conj |= {_cod(chr(x)) for x in range(ord(ch), min(ord(fim), _ASCII) + 1)} | ({_OUTRO} if ord(fim) >= _ASCII else set())
            else:
                conj.add(_cod(ch))
            primeiro = False
        conj = frozenset(conj)
        return _TODOS - conj if neg else conj

    def quantificador(self):
        ch = self.ver()
        if ch == "?":
            q = (0, 1)
        elif ch == "*":
            q = (0, None)
        elif ch == "+":
            q = (1, None)
        elif ch == "{":
            m = re.match(r"\{([0-9]{1,3})(,([0-9]{0,3}))?\}", self.c[self.i:])
            if not m:
                self.erro("com '{' que não é quantificador")
            lo = int(m.group(1))
            hi = lo if m.group(2) is None else (None if m.group(3) == "" else int(m.group(3)))
            if lo > _MAX_REP or (hi is not None and (hi > _MAX_REP or hi < lo)):
                self.erro(f"com repetição acima de {_MAX_REP} ou invertida")
            self.i += len(m.group(0)) - 1
            q = (lo, hi)
        else:
            return None
        self.i += 1
        self.quant += 1
        if self.quant > _MAX_QUANT:
            self.erro(f"com mais de {_MAX_QUANT} quantificadores")
        if self.ver() in ("?", "*", "+", "{"):
            self.erro("com quantificador duplo ou preguiçoso")
        return q

    # nullable, first, last e follow (construção de Glushkov) para achar átomos ilimitados encadeados
    def conjuntos(self, no, follow):
        tipo = no[0]
        if tipo == "atomo":
            _s, lo, _hi = self.atomos[no[1]]
            return lo == 0, {no[1]}, {no[1]}
        if tipo == "opc":
            _n, f, l = self.conjuntos(no[1], follow)
            return True, f, l
        if tipo == "alt":
            n, f, l = False, set(), set()
            for r in no[1]:
                rn, rf, rl = self.conjuntos(r, follow)
                n, f, l = n or rn, f | rf, l | rl
            return n, f, l
        n, f, l = True, set(), set()
        for parte in no[1]:
            pn, pf, pl = self.conjuntos(parte, follow)
            for x in l:
                follow.setdefault(x, set()).update(pf)
            if n:
                f |= pf
            l = (l | pl) if pn else set(pl)
            n = n and pn
        return n, f, l


def conferir_regex(literal, linha):
    """A15-03: recusa (Recusa) a expressão regular literal /corpo/flags fora do subconjunto seguro."""
    fim = literal.rindex("/")
    corpo, flags = literal[1:fim], literal[fim + 1:]
    if flags not in ("", "i"):
        _erro(linha, f"expressão regular com flags não permitidas ({flags})")
    if len(corpo) > _MAX_RX:
        _erro(linha, f"expressão regular com mais de {_MAX_RX} caracteres")
    if not corpo:
        _erro(linha, "expressão regular vazia")
    r = _Regex(corpo, linha, "i" in flags)
    raiz = r.analisar()
    follow = {}
    r.conjuntos(raiz, follow)
    for a in sorted(follow):
        sa, _lo, hia = r.atomos[a]
        if hia is not None:
            continue
        for b in sorted(follow[a]):
            sb, _lob, hib = r.atomos[b]
            if b != a and hib is None and sa & sb:
                _erro(linha, "expressão regular com quantificadores ilimitados encadeados sobre os mesmos caracteres (risco de backtracking)")


def _erro(linha, motivo):
    raise Recusa(f"linha {linha}: {motivo}")


def tokens(texto):
    """[(tipo, valor, linha)] — tipos: nome, num, str, regex, pont."""
    out = []
    i, n, linha = 0, len(texto), 1
    while i < n:
        c = texto[i]
        if c == "\n":
            linha += 1
            i += 1
            continue
        if c in " \t\r":
            i += 1
            continue
        if texto.startswith("//", i):
            j = texto.find("\n", i)
            i = n if j < 0 else j
            continue
        if texto.startswith("/*", i):
            j = texto.find("*/", i + 2)
            if j < 0:
                _erro(linha, "comentário sem fim")
            linha += texto.count("\n", i, j)
            i = j + 2
            continue
        if c == "`":
            _erro(linha, "template literal não permitido")
        if re.match(r"[A-Za-z_$]", c):
            j = i + 1
            while j < n and re.match(r"[A-Za-z0-9_$]", texto[j]):
                j += 1
            nome = texto[i:j]
            if nome in BANIDOS:
                _erro(linha, f"identificador proibido ({nome})")
            out.append(("nome", nome, linha))
            i = j
            continue
        if "0" <= c <= "9":
            m = re.match(r"[0-9]+(\.[0-9]+)?", texto[i:])
            out.append(("num", m.group(0), linha))
            i += len(m.group(0))
            if i < n and re.match(r"[A-Za-z_$0-9]", texto[i]):
                _erro(linha, "número em formato não permitido")
            continue
        if c in "\"'":
            j = i + 1
            while j < n and texto[j] != c:
                if texto[j] == "\n":
                    _erro(linha, "string sem fim")
                if texto[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                _erro(linha, "string sem fim")
            valor = texto[i + 1:j]
            if "\\" in valor:
                _erro(linha, "escape em string não permitido")
            if _BANIDO_EM_TEXTO.search(valor):
                _erro(linha, "string com nome proibido")
            if "://" in valor or "//" in valor:
                _erro(linha, "endereço em string não permitido")
            out.append(("str", valor, linha))
            i = j + 1
            continue
        if c == "/" and (not out or (out[-1][0] == "pont" and out[-1][1] in ANTES_DE_REGEX) or (out[-1][0] == "nome" and out[-1][1] == "return")):
            j, classe = i + 1, False
            while j < n:
                ch = texto[j]
                if ch == "\n":
                    _erro(linha, "expressão regular sem fim")
                if ch == "\\":
                    j += 2
                    continue
                if ch == "[":
                    classe = True
                elif ch == "]":
                    classe = False
                elif ch == "/" and not classe:
                    break
                j += 1
            if j >= n:
                _erro(linha, "expressão regular sem fim")
            k = j + 1
            while k < n and texto[k] in "gimsuy":
                k += 1
            corpo = texto[i:k]
            if _BANIDO_EM_TEXTO.search(corpo):
                _erro(linha, "expressão regular com nome proibido")
            conferir_regex(corpo, linha)   # A15-03
            out.append(("regex", corpo, linha))
            i = k
            continue
        for p in PONTUACAO:
            if texto.startswith(p, i):
                out.append(("pont", p, linha))
                i += len(p)
                break
        else:
            _erro(linha, f"caractere não permitido (U+{ord(c):04X})")
    return out


class _Parser:
    def __init__(self, toks):
        self.t = toks
        self.i = 0
        self.funcoes = set()
        self.exportados = {}
        self.escopo = {}        # nome → "valor" | "regex" | "regexes" (A15-03: só expressão regular literal vai para match)
        self.atual = None       # função em que o parser está (A15-03: grafo de chamadas)
        self.chamadas = set()
        self.objetos = []       # posição de cada objeto literal (A15-03: garantias funcionais)

    def ver(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else ("fim", "", self.t[-1][2] if self.t else 1)

    def eh(self, tipo, valor=None, k=0):
        x = self.ver(k)
        return x[0] == tipo and (valor is None or x[1] == valor)

    def come(self, tipo, valor=None):
        x = self.ver()
        if x[0] != tipo or (valor is not None and x[1] != valor):
            _erro(x[2], f"esperado {valor or tipo}, encontrado {x[1] or x[0]}")
        self.i += 1
        return x

    def nome_livre(self):
        x = self.come("nome")
        if x[1] in PALAVRAS or x[1] in GLOBAIS:
            _erro(x[2], f"nome reservado ({x[1]})")
        return x

    # ---------------------------------------------------------------- programa
    def programa(self):
        # funções podem ser chamadas antes da declaração (hoisting): coleta os nomes primeiro
        for k in range(len(self.t) - 1):
            if self.t[k][:2] == ("nome", "function") and self.t[k + 1][0] == "nome":
                self.funcoes.add(self.t[k + 1][1])
        globais_const = {}
        while not self.eh("fim"):
            if self.eh("nome", "export"):
                self.come("nome", "export")
                self.funcao(exportada=True, globais=globais_const)
            elif self.eh("nome", "function"):
                self.funcao(exportada=False, globais=globais_const)
            elif self.eh("nome", "const"):
                self.escopo = dict(globais_const)
                self.atual = None
                self.declaracao()
                globais_const.update(self.escopo)
            else:
                x = self.ver()
                _erro(x[2], f"declaração não permitida no topo ({x[1]})")
        return self.exportados

    def funcao(self, exportada, globais=None):
        self.come("nome", "function")
        nome = self.nome_livre()[1]
        ini = self.i
        self.escopo = {}
        self.atual = nome
        self.come("pont", "(")
        if not self.eh("pont", ")"):
            while True:
                self.escopo[self.nome_livre()[1]] = "valor"
                if self.eh("pont", ":"):
                    self.come("pont", ":")
                    self.tipo()
                if not self.eh("pont", ","):
                    break
                self.come("pont", ",")
        self.come("pont", ")")
        if self.eh("pont", ":"):
            self.come("pont", ":")
            self.tipo()
        assinatura = " ".join(v for _, v, _ in self.t[ini:self.i])
        if exportada:
            self.exportados[nome] = assinatura
        self.bloco()

    def tipo(self):
        self.tipo_primario()
        while self.eh("pont", "|"):
            self.come("pont", "|")
            self.tipo_primario()

    def tipo_primario(self):
        x = self.ver()
        if x[0] == "nome" and x[1] in TIPOS:
            self.i += 1
        elif self.eh("pont", "{"):
            self.come("pont", "{")
            while not self.eh("pont", "}"):
                self.nome_livre()
                if self.eh("pont", "?"):
                    self.come("pont", "?")
                self.come("pont", ":")
                self.tipo()
                if self.eh("pont", ";") or self.eh("pont", ","):
                    self.i += 1
            self.come("pont", "}")
        else:
            _erro(x[2], f"tipo não permitido ({x[1]})")
        while self.eh("pont", "[") and self.eh("pont", "]", 1):
            self.i += 2

    def tipo_valor(self, ini, fim):
        """A15-03: "regex" para uma expressão regular literal sozinha; "regexes" para uma lista só de expressões
        regulares literais; "valor" para o resto."""
        trecho = self.t[ini:fim]
        if len(trecho) == 1 and trecho[0][0] == "regex":
            return "regex"
        if len(trecho) >= 3 and trecho[0][:2] == ("pont", "[") and trecho[-1][:2] == ("pont", "]"):
            meio = trecho[1:-1]
            if all((k % 2 == 0 and x[0] == "regex") or (k % 2 == 1 and x[:2] == ("pont", ",")) for k, x in enumerate(meio)) and len(meio) % 2 == 1:
                return "regexes"
        return "valor"

    def ciclo(self):
        """A15-03: a primeira recursão (direta ou indireta) do grafo de chamadas, em ordem determinística; ou None."""
        grafo = {}
        for a, b in self.chamadas:
            grafo.setdefault(a, set()).add(b)
        for ini in sorted(grafo):
            pilha = [(ini, [ini])]
            vistos = set()
            while pilha:
                atual, caminho = pilha.pop()
                for prox in sorted(grafo.get(atual, ()), reverse=True):
                    if prox == ini:
                        return caminho + [ini]
                    if prox not in vistos:
                        vistos.add(prox)
                        pilha.append((prox, caminho + [prox]))
        return None

    # ---------------------------------------------------------------- instruções
    def bloco(self):
        self.come("pont", "{")
        while not self.eh("pont", "}"):
            self.instrucao()
        self.come("pont", "}")

    def declaracao(self):
        self.come("nome", "const")
        while True:
            nome = self.nome_livre()[1]
            if self.eh("pont", ":"):
                self.come("pont", ":")
                self.tipo()
            self.come("pont", "=")
            ini = self.i
            self.expr()
            self.escopo[nome] = self.tipo_valor(ini, self.i)
            if not self.eh("pont", ","):
                break
            self.come("pont", ",")
        self.come("pont", ";")

    def instrucao(self):
        if self.eh("nome", "const"):
            self.declaracao()
        elif self.eh("nome", "if"):
            self.come("nome", "if")
            self.come("pont", "(")
            self.expr()
            self.come("pont", ")")
            self.instrucao()
            if self.eh("nome", "else"):
                self.come("nome", "else")
                self.instrucao()
        elif self.eh("nome", "for"):
            self.come("nome", "for")
            self.come("pont", "(")
            self.come("nome", "const")
            nome = self.nome_livre()[1]
            self.come("nome", "of")
            ini = self.i
            self.expr()
            self.come("pont", ")")
            fonte = self.t[ini:self.i - 1]
            self.escopo[nome] = "regex" if len(fonte) == 1 and fonte[0][0] == "nome" and self.escopo.get(fonte[0][1]) == "regexes" else "valor"
            self.instrucao()
        elif self.eh("nome", "return"):
            self.come("nome", "return")
            if not self.eh("pont", ";"):
                self.expr()
            self.come("pont", ";")
        elif self.eh("pont", "{"):
            self.bloco()
        else:
            x = self.ver()
            _erro(x[2], f"instrução não permitida ({x[1] or x[0]})")

    # ---------------------------------------------------------------- expressões
    def expr(self):
        self.binaria(0)

    NIVEIS = [["||"], ["&&"], ["===", "!=="], ["<", "<=", ">", ">="], ["+", "-"], ["*", "/", "%"]]

    def binaria(self, nivel):
        if nivel == len(self.NIVEIS):
            return self.unaria()
        self.binaria(nivel + 1)
        while self.ver()[0] == "pont" and self.ver()[1] in self.NIVEIS[nivel]:
            self.i += 1
            self.binaria(nivel + 1)

    def unaria(self):
        if self.eh("pont", "!") or self.eh("pont", "-"):
            self.i += 1
            return self.unaria()
        return self.posfixa()

    def posfixa(self):
        tipo = self.primaria()  # "math" | "chamavel" | "funcao" | "valor"
        while True:
            if self.eh("pont", "."):
                self.come("pont", ".")
                x = self.come("nome")
                if tipo == "math":
                    if x[1] not in MEMBROS_MATH:
                        _erro(x[2], f"Math.{x[1]} não permitido")
                    self.come("pont", "(")
                    self.argumentos()
                    tipo = "valor"
                    continue
                if tipo != "valor":
                    _erro(x[2], "acesso a membro não permitido aqui")
                if x[1] == "match":
                    # A15-03: String.prototype.match converte texto em expressão regular sem passar pela conferência
                    # das expressões literais; só aceita uma expressão regular literal (ou um nome ligado a uma)
                    self.come("pont", "(")
                    a = self.ver()
                    if not (a[0] == "regex" or (a[0] == "nome" and self.escopo.get(a[1]) == "regex")) or not self.eh("pont", ")", 1):
                        _erro(a[2], "match só com expressão regular literal")
                    self.i += 1
                    self.come("pont", ")")
                elif x[1] in METODOS:
                    self.come("pont", "(")
                    self.argumentos()
                elif x[1] not in PROPRIEDADES:
                    _erro(x[2], f"membro não permitido ({x[1]})")
                tipo = "valor"
            elif self.eh("pont", "["):
                x = self.come("pont", "[")
                if tipo != "valor":
                    _erro(x[2], "índice não permitido aqui")
                if not self.eh("num"):
                    _erro(x[2], "acesso calculado a propriedade (só índice numérico literal)")
                self.come("num")
                self.come("pont", "]")
            elif self.eh("pont", "("):
                x = self.come("pont", "(")
                if tipo not in ("chamavel", "funcao"):
                    _erro(x[2], "chamada não permitida")
                self.argumentos()
                tipo = "valor"
            else:
                break
        if tipo != "valor":
            _erro(self.ver()[2], "uso de função ou objeto global sem chamada permitida")

    def argumentos(self):
        if not self.eh("pont", ")"):
            while True:
                self.expr()
                if not self.eh("pont", ","):
                    break
                self.come("pont", ",")
        self.come("pont", ")")

    def primaria(self):
        x = self.ver()
        if x[0] in ("num", "str", "regex"):
            self.i += 1
            return "valor"
        if x[0] == "nome":
            if x[1] in ("null", "true", "false"):
                self.i += 1
                return "valor"
            if x[1] in GLOBAIS:
                self.i += 1
                return "math" if GLOBAIS[x[1]] == "objeto" else "chamavel"
            if x[1] in self.funcoes:
                self.i += 1
                if self.atual is not None:
                    self.chamadas.add((self.atual, x[1]))
                return "funcao"
            if x[1] in self.escopo:
                self.i += 1
                return "valor"
            _erro(x[2], f"identificador desconhecido ou global não permitido ({x[1]})")
        if self.eh("pont", "("):
            self.come("pont", "(")
            self.expr()
            self.come("pont", ")")
            return "valor"
        if self.eh("pont", "["):
            self.come("pont", "[")
            if not self.eh("pont", "]"):
                while True:
                    self.expr()
                    if not self.eh("pont", ","):
                        break
                    self.come("pont", ",")
            self.come("pont", "]")
            return "valor"
        if self.eh("pont", "{"):
            self.objetos.append(self.i)
            self.come("pont", "{")
            while not self.eh("pont", "}"):
                k = self.come("nome")
                if k[1] in PALAVRAS:
                    _erro(k[2], f"chave não permitida ({k[1]})")
                if self.eh("pont", ":"):
                    self.come("pont", ":")
                    self.expr()
                elif k[1] not in self.escopo:
                    _erro(k[2], f"identificador desconhecido ({k[1]})")
                if not self.eh("pont", ","):
                    break
                self.come("pont", ",")
            self.come("pont", "}")
            return "valor"
        _erro(x[2], f"expressão não permitida ({x[1] or x[0]})")


def garantias(parser, toks, exigidos):
    """A15-03 (16ª etapa): garantias funcionais de um arquivo da lista do nível 1 (politica.json, retornos_exigidos):
    cada trecho exigido (por exemplo o if que confere a faixa de latitude e longitude seguido do return do objeto)
    precisa aparecer exatamente, token a token, e TODO objeto literal do arquivo precisa estar dentro de um deles. Sem
    objeto literal fora do retorno validado, a função não tem como devolver um objeto que não passou pela conferência."""
    valores = [v for _, v, _ in toks]
    cobertos = set()
    for trecho in exigidos:
        seq = [v for _, v, _ in tokens(trecho)]
        achou = False
        for k in range(len(valores) - len(seq) + 1):
            if valores[k:k + len(seq)] == seq:
                achou = True
                cobertos.update(range(k, k + len(seq)))
        if not achou:
            raise Recusa(f"garantia funcional ausente ou alterada ({trecho})")
    for k in parser.objetos:
        if k not in cobertos:
            _erro(toks[k][2], "objeto literal fora do retorno validado exigido")


def verificar(texto, exigidos=None):
    """(None, exportados) se o arquivo cabe na gramática; (motivo, {}) caso contrário. exigidos (A15-03): os
    retornos_exigidos do arquivo na lista do nível 1 (garantias funcionais), quando houver."""
    try:
        toks = tokens(texto)
        parser = _Parser(toks)
        exportados = parser.programa()
        ciclo = parser.ciclo()
        if ciclo:
            raise Recusa(f"recursão não permitida ({' → '.join(ciclo)})")
        if exigidos is not None:
            garantias(parser, toks, exigidos)
        return None, exportados
    except Recusa as e:
        return str(e), {}
