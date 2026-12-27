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
# A26-OBS-01 (27ª etapa): palavras que o JavaScript do projeto (módulo ES, modo estrito; ECMAScript 2024, 12.7.2
# ReservedWord, mais as reservadas do modo estrito e os nomes restritos eval/arguments) não aceita como nome de
# parâmetro, const, variável do for ou função. Continuam permitidas como chave de objeto e de tipo.
RESERVADAS_JS = {"await", "break", "case", "catch", "class", "const", "continue", "debugger", "default", "delete", "do",
                 "else", "enum", "export", "extends", "false", "finally", "for", "function", "if", "import", "in",
                 "instanceof", "new", "null", "return", "super", "switch", "this", "throw", "true", "try", "typeof",
                 "var", "void", "while", "with", "yield",
                 "implements", "interface", "let", "package", "private", "protected", "public", "static",
                 "arguments", "eval"}
# Globais que podem ser LIDOS; e, de cada um, o que pode ser chamado
GLOBAIS = {"Number": "chamavel", "decodeURIComponent": "chamavel", "Math": "objeto"}
MEMBROS_MATH = {"abs", "min", "max", "round", "floor", "ceil"}
# Métodos permitidos em valores (strings, arrays, regex) e propriedades de leitura
METODOS = {"trim", "match", "toLowerCase", "toUpperCase", "startsWith", "endsWith", "includes", "slice", "test"}
PROPRIEDADES = {"length"}
# A19-01/A19-02 (20ª etapa): métodos permitidos só dentro do trecho revisado (retornos_exigidos) de um arquivo da lista
_SO_NO_TRECHO = {"match", "test", "toUpperCase", "toLowerCase"}
# A20-01 (21ª etapa): buscas permitidas fora do trecho revisado só com um texto literal como argumento
_BUSCAS = {"includes", "startsWith", "endsWith"}
# A20-01: diretivas que desligam a conferência de tipos ou o lint (TypeScript e ESLint), em qualquer comentário
_DIRETIVA = re.compile(r"@ts|eslint", re.ASCII | re.IGNORECASE)
PONTUACAO = ["===", "!==", "<=", ">=", "&&", "||", "=>", "(", ")", "{", "}", "[", "]", ",", ";", ":", ".", "?", "|", "=", "!",
             "<", ">", "+", "-", "*", "/", "%"]
# A25-01 (26ª etapa): todos os punctuators de várias letras do ECMAScript (2024), do mais longo ao mais curto. O
# JavaScript lê o MAIS LONGO que casa (maior correspondência); se ele não está em PONTUACAO, o texto é recusado em vez
# de ser repartido em símbolos menores ("--" não vira "-", "-"). "?." seguido de dígito é "?" e ".5" no JavaScript.
PONTUADORES_JS = sorted([
    ">>>=",
    "===", "!==", "**=", "...", "<<=", ">>=", ">>>", "&&=", "||=", "??=",
    "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
    "<<", ">>", "**",
], key=len, reverse=True)
ANTES_DE_REGEX = {"(", ",", "=", "[", ":", "!", "&&", "||", "{", ";", "return", "?", "===", "!==", "<", ">", "<=", ">="}
_BANIDO_EM_TEXTO = re.compile(r"\b(" + "|".join(sorted(re.escape(b) for b in BANIDOS if len(b) > 3)) + r")\b", re.ASCII)


class Recusa(Exception):
    pass


# ------------------------------------------------------------------------------------------------- expressões regulares
# A16-05 (17ª etapa). O motor que executa estas expressões é o do V8 (backtracking). A gramática do nível 1 só aceita um
# SUBCONJUNTO deliberadamente pequeno, conferido por uma análise da própria expressão (não por outra regex):
#   - sintaxe: literais ASCII, classes [..] (com faixas e negação), ".", "^", "$", \d \D \s \S \w \W e escapes de
#     pontuação; grupos (..) e (?:..); alternativa "|"; quantificadores ? * + {n} {n,} {n,m} (n, m <= 20), sem a forma
#     preguiçosa; flags: nenhuma ou "i". Fora disso (referência \1, lookaround, grupos nomeados, \p, \b, \u, \x,
#     flags g/y/m/s/u/d) → recusa.
#   - grupo repetido: só "?" num grupo (opcional).
#   - semântica Unicode (A16-05): o modelo é o do JavaScript, não o do Python. Cada conjunto de caracteres é o ASCII
#     exato mais um símbolo "algum caractere fora do ASCII" (_OUTRO). \s, \S, ".", \D, \W, toda classe negada e todo
#     átomo com a flag i incluem _OUTRO: no JavaScript eles casam com espaços Unicode (U+00A0, U+1680, U+2000–U+200A,
#     U+2028, U+2029, U+202F, U+205F, U+3000, U+FEFF) ou com outros caracteres não ASCII. Na dúvida, o conjunto é
#     maior do que o real (a sobreposição só pode ser superestimada, nunca escondida).
#   - análise de ambiguidade (construção de Glushkov, com as repetições finitas EXPANDIDAS em cópias, até 100
#     posições): uma posição que pode se repetir (dentro de *, + ou {n,}) precisa ter os sucessores com conjuntos
#     disjuntos (determinismo dentro de repetição); e o produto das escolhas ambíguas nas demais posições (cada uma
#     visitada no máximo uma vez por caminho) fica em até 4. Assim, por posição inicial da busca, o número de
#     caminhos que o backtracking percorre é no máximo 4 e cada caminho tem no máximo o tamanho do texto: custo
#     O(4 · n · m) por posição inicial e O(4 · n² · m) na busca inteira (n = tamanho do texto, m = posições). Isso é
#     um limite teórico do subconjunto, não uma promessa de tempo; o tamanho do texto é limitado no próprio código
#     (garantia funcional de geo.ts: text.length <= 2048 antes de qualquer expressão regular).
#   - tamanho: corpo com até 200 caracteres, até 12 quantificadores e até 100 posições depois de expandir.
_ASCII = 128
_OUTRO = 128            # algum caractere fora do ASCII (o conjunto modela "pode casar com algum não ASCII")
_TODOS = frozenset(range(_ASCII + 1))
_DIGITOS = frozenset(range(48, 58))
_PALAVRA = frozenset(list(range(48, 58)) + list(range(65, 91)) + list(range(97, 123)) + [95])
_ESPACO = frozenset([9, 10, 11, 12, 13, 32, _OUTRO])
_ESCAPE_CLASSE = {"d": _DIGITOS, "D": _TODOS - _DIGITOS, "w": _PALAVRA, "W": _TODOS - _PALAVRA, "s": _ESPACO,
                  "S": (_TODOS - _ESPACO) | {_OUTRO}}
_PONTUACAO_RX = set("\\/.-+*?()[]{}|^$!:,;=@#&%~'\"<> ")
_MAX_RX = 200
_MAX_QUANT = 12
_MAX_REP = 20
_MAX_POSICOES = 100
_MAX_AMBIGUIDADE = 4


def _dobra(conj):
    """flag i: maiúsculas e minúsculas ASCII se equivalem; com letra, conta também como 'pode casar fora do ASCII'."""
    out = set(conj)
    for c in conj:
        if 65 <= c <= 90:
            out.add(c + 32)
            out.add(_OUTRO)
        elif 97 <= c <= 122:
            out.add(c - 32)
            out.add(_OUTRO)
    return frozenset(out)


class _Regex:
    """Análise da expressão regular literal (corpo sem as barras). Nós: ("atomo", conjunto, min, max),
    ("seq", [..]), ("alt", [..]), ("opc", nó). max None = ilimitado."""

    def __init__(self, corpo, linha, dobrar):
        self.c, self.i, self.linha, self.dobrar = corpo, 0, linha, dobrar
        self.quant = 0
        self.pos = []           # conjunto de cada posição de Glushkov
        self.repete = []        # True se a posição pode se repetir (cópia ilimitada)
        self.follow = []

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
        return ("atomo", _dobra(conj) if self.dobrar else conj, q[0], q[1])

    def atomo(self):
        ch = self.ver()
        if ch == "[":
            return self.classe()
        if ch == "\\":
            return self.escape()
        if ch in "?*+{":
            self.erro("com quantificador sem átomo")
        if ch in "])}":
            self.erro(f"com '{ch}' sem par")
        if not (32 <= ord(ch) < 127):
            self.erro(f"com caractere fora do ASCII visível (U+{ord(ch):04X})")
        self.i += 1
        if ch == ".":
            return _TODOS - frozenset([10, 13])
        return frozenset([ord(ch)])

    def escape(self):
        if self.i + 1 >= len(self.c):
            self.erro("com escape no fim")
        e = self.c[self.i + 1]
        self.i += 2
        if e in _ESCAPE_CLASSE:
            return _ESCAPE_CLASSE[e]
        if e in _PONTUACAO_RX:
            return frozenset([ord(e)])
        self.erro(f"com escape não permitido (\\{e})")

    def classe(self):
        self.i += 1
        neg = self.ver() == "^"
        if neg:
            self.i += 1
        if self.ver() == "]":
            # A17-01 (18ª etapa): no JavaScript, "]" logo depois de "[" ou "[^" FECHA a classe: [] não casa nada e [^]
            # casa qualquer caractere (no Python, é um "]" literal). A semântica é recusada, não reinterpretada.
            self.erro("com classe vazia ou [^] (no JavaScript, [] não casa nada e [^] casa qualquer caractere)")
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
                conj |= self.escape()
                primeiro = False
                # A18-01 (19ª etapa): no JavaScript, "\X-Y" dentro de classe é uma FAIXA (ou erro), não "\X", "-" e "Y"
                if self.ver() == "-" and self.i + 1 < len(self.c) and self.c[self.i + 1] != "]":
                    self.erro("com faixa cujo extremo é um escape (a leitura do JavaScript, anexo B, não é a do modelo)")
                continue
            if not (32 <= ord(ch) < 127):
                self.erro(f"com caractere fora do ASCII visível (U+{ord(ch):04X})")
            self.i += 1
            if self.ver() == "-" and self.i + 1 < len(self.c) and self.c[self.i + 1] == "\\":
                # A18-01/A18-02: "X-\Y" é uma faixa até o caractere escapado no JavaScript (e pode ser inválida no V8)
                self.erro("com faixa cujo extremo é um escape (a leitura do JavaScript, anexo B, não é a do modelo)")
            if self.ver() == "-" and self.i + 1 < len(self.c) and self.c[self.i + 1] not in "]\\":
                fim = self.c[self.i + 1]
                self.i += 2
                if not (32 <= ord(fim) < 127):
                    self.erro(f"com caractere fora do ASCII visível (U+{ord(fim):04X})")
                if ord(fim) < ord(ch):
                    self.erro("com faixa invertida em classe")
                conj |= set(range(ord(ch), ord(fim) + 1))
            else:
                conj.add(ord(ch))
            primeiro = False
        conj = frozenset(conj)
        if neg and self.dobrar:
            # A18 (19ª etapa, regressão diferencial contra o V8): com a flag i, o JavaScript compara as formas
            # canônicas, então [^z]/i não casa nem z nem Z. A dobra vem ANTES da negação (depois, fica sem efeito)
            conj = _dobra(conj)
        # A16-05: a negação de um conjunto modelado nunca cobre TODO o não ASCII, então continua podendo casar fora dele
        return ((_TODOS - conj) | {_OUTRO}) if neg else conj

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

    # ------------------------------------------------ construção de Glushkov com as repetições expandidas
    def _posicao(self, conj, repete):
        if len(self.pos) >= _MAX_POSICOES:
            self.erro(f"com mais de {_MAX_POSICOES} posições depois de expandir as repetições")
        self.pos.append(conj)
        self.repete.append(repete)
        self.follow.append(set())
        k = len(self.pos) - 1
        return False, {k}, {k}

    def _seq(self, partes):
        n, f, l = True, set(), set()
        for parte in partes:
            pn, pf, pl = parte()
            for x in l:
                self.follow[x] |= pf
            if n:
                f |= pf
            l = (l | pl) if pn else set(pl)
            n = n and pn
        return n, f, l

    def _opc(self, parte):
        _n, f, l = parte()
        return True, f, l

    def _cadeia_opcional(self, conj, k):
        """k cópias opcionais aninhadas: (a(a(a)?)?)?"""
        if k == 0:
            return True, set(), set()
        return self._opc(lambda: self._seq([lambda: self._posicao(conj, False), lambda: self._cadeia_opcional(conj, k - 1)]))

    def _estrela(self, conj):
        n, f, l = self._posicao(conj, True)
        for x in l:
            self.follow[x] |= f
        return True, f, l

    def expandir(self, no):
        tipo = no[0]
        if tipo == "atomo":
            _t, conj, lo, hi = no
            partes = [(lambda: self._posicao(conj, False)) for _ in range(lo)]
            if hi is None:
                partes.append(lambda: self._estrela(conj))
            elif hi > lo:
                partes.append(lambda: self._cadeia_opcional(conj, hi - lo))
            return self._seq(partes)
        if tipo == "opc":
            return self._opc(lambda: self.expandir(no[1]))
        if tipo == "alt":
            n, f, l = False, set(), set()
            for r in no[1]:
                rn, rf, rl = self.expandir(r)
                n, f, l = n or rn, f | rf, l | rl
            return n, f, l
        return self._seq([(lambda p=p: self.expandir(p)) for p in no[1]])

    def ramificacao(self, sucessores):
        """Maior número de sucessores que casam com um mesmo caractere."""
        maior = 1 if sucessores else 0
        for c in _TODOS:
            k = sum(1 for y in sucessores if c in self.pos[y])
            maior = max(maior, k)
        return maior


def conferir_regex(literal, linha):
    """A16-05: recusa (Recusa) a expressão regular literal /corpo/flags fora do subconjunto de custo previsível."""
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
    _n, primeiros, _l = r.expandir(raiz)
    produto = max(1, r.ramificacao(primeiros))
    for x in range(len(r.pos)):
        b = r.ramificacao(r.follow[x])
        if r.repete[x]:
            if b > 1:
                _erro(linha, "expressão regular ambígua dentro de repetição (risco de backtracking)")
        else:
            produto *= max(1, b)
            if produto > _MAX_AMBIGUIDADE:
                _erro(linha, f"expressão regular com ambiguidade acumulada acima de {_MAX_AMBIGUIDADE} (risco de backtracking)")


def modelo_classe(classe, dobrar=False):
    """A18 (19ª etapa), para a regressão diferencial contra o V8: (motivo, conjunto) do modelo para UMA classe "[...]"
    isolada, sem flags. motivo None → aceita, com o conjunto modelado (ASCII exato + _OUTRO = "pode casar fora do
    ASCII"); senão, a recusa e conjunto None. Mesma função em politica.ts (analisarClasseRegex)."""
    r = _Regex(classe, 1, dobrar)
    try:
        if not classe.startswith("["):
            r.erro("sem classe")
        conj = r.classe()
        if not r.fim():
            r.erro(f"com '{r.ver()}' fora de lugar")
        return None, sorted(_dobra(conj) if dobrar else conj)
    except Recusa as e:
        return str(e), None


def _erro(linha, motivo):
    raise Recusa(f"linha {linha}: {motivo}")


# ------------------------------------------------------------------------------------------------- análise léxica
# A16-07 (17ª etapa): os terminadores de linha do ECMAScript são LF, CR, U+2028 e U+2029 (CRLF conta como um só). Um
# comentário // termina em QUALQUER um deles, e o código depois é executado. O nível 1 recusa CR solto, U+2028 e U+2029
# em qualquer lugar do arquivo (inclusive em comentário e string), recusa os comentários de HTML do anexo B (<!-- e
# -->, que o JavaScript em modo script trata como comentário de linha) e não aceita nenhum caractere fora do ASCII
# visível fora de comentários (o que inclui os espaços Unicode, que o JavaScript trataria como espaço). A análise roda
# sobre o texto BRUTO do arquivo, nunca sobre o texto normalizado (que troca esses caracteres por espaço).
_TERMINADORES_PROIBIDOS = re.compile("\r(?!\n)|[\u2028\u2029]")
_MAX_TOKENS = 3000
_MAX_REGEX = 16
_MAX_LISTA = 16
# A17-02 (18ª etapa): limites do módulo inteiro, conferidos antes de qualquer análise. O arquivo é medido em bytes
# UTF-8 do texto (como está no disco); cada texto entre aspas, em caracteres (o nível 1 só aceita ASCII nele).
_MAX_BYTES = 8192
_MAX_TEXTO = 200


def _conferir_bruto(texto):
    m = _TERMINADORES_PROIBIDOS.search(texto)
    if m:
        linha = 1 + len(re.findall("\r\n|\n", texto[:m.start()]))
        _erro(linha, f"terminador de linha não permitido no nível 1 (U+{ord(m.group(0)):04X})")
    for marca in ("<!--", "-->"):
        k = texto.find(marca)
        if k >= 0:
            linha = 1 + len(re.findall("\r\n|\n", texto[:k]))
            _erro(linha, f"comentário de HTML não permitido ({marca})")


def _conferir_comentario(corpo, linha, de_linha):
    """A20-01 (21ª etapa): // @ts-expect-error, @ts-ignore e @ts-nocheck desligam a conferência de tipos, e
    eslint-disable desliga o lint: foi um @ts-expect-error que deixou o ataque A20-01 compilar. O nível 1 recusa
    qualquer comentário com "@ts" ou "eslint" (letras ASCII, maiúsculas ou minúsculas, em qualquer posição).
    A21-01 (22ª etapa): e todo comentário de linha que comece com /// (três barras ou mais), seja qual for o resto:
    o TypeScript lê diretivas /// <...> com qualquer espaço do JavaScript entre as barras e o <, inclusive VT, FF e
    espaços Unicode, então a regra não tenta reconhecer a diretiva, recusa a forma inteira."""
    if _DIRETIVA.search(corpo) or (de_linha and corpo.startswith("/")):
        _erro(linha, "comentário com diretiva do TypeScript ou do ESLint não permitido (@ts..., eslint..., ///)")


def _visivel(ch):
    return 32 <= ord(ch) < 127


def tokens(texto):
    """[(tipo, valor, linha)] — tipos: nome, num, str, regex, pont."""
    _conferir_bruto(texto)
    out = []
    i, n, linha = 0, len(texto), 1
    regexes = 0
    while i < n:
        if len(out) > _MAX_TOKENS:
            _erro(linha, f"arquivo com mais de {_MAX_TOKENS} símbolos (grande demais para o nível 1)")
        c = texto[i]
        if c == "\n":
            linha += 1
            i += 1
            continue
        if c == "\r":           # só sobra CR seguido de LF (CRLF): um terminador só
            i += 1
            continue
        if c in " \t":
            i += 1
            continue
        if texto.startswith("//", i):
            j = i
            while j < n and texto[j] not in "\n\r":
                j += 1
            _conferir_comentario(texto[i + 2:j], linha, True)
            i = j
            continue
        if texto.startswith("/*", i):
            j = texto.find("*/", i + 2)
            if j < 0:
                _erro(linha, "comentário sem fim")
            _conferir_comentario(texto[i + 2:j], linha, False)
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
            # A26-OBS-01 (27ª etapa): no módulo do JavaScript (modo estrito) 010, 007 e 08 são erro de sintaxe (octal
            # legado); só 0 ou um dígito de 1 a 9 começam a parte inteira
            inteira = m.group(0) if m.group(1) is None else m.group(0)[:-len(m.group(1))]
            if len(inteira) > 1 and c == "0":
                _erro(linha, "número com zero à esquerda não permitido (no módulo do JavaScript é erro de sintaxe)")
            out.append(("num", m.group(0), linha))
            i += len(m.group(0))
            if i < n and re.match(r"[A-Za-z_$0-9]", texto[i]):
                _erro(linha, "número em formato não permitido")
            # A26-OBS-01: em "1.length" o JavaScript lê "1." como o número (e "length" fica solto); a gramática lia o
            # número 1 seguido de .length. Ponto logo depois de um número inteiro é recusado ("1.5.length" e "1 .x"
            # continuam lidos igual nos dois lados).
            if m.group(1) is None and i < n and texto[i] == ".":
                _erro(linha, "ponto logo depois de número inteiro não permitido (o JavaScript lê o ponto como parte do número)")
            continue
        if c in "\"'":
            j = i + 1
            while j < n and texto[j] != c:
                if texto[j] in "\n\r":
                    _erro(linha, "string sem fim")
                if not _visivel(texto[j]):
                    _erro(linha, f"caractere não permitido em string (U+{ord(texto[j]):04X})")
                if texto[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                _erro(linha, "string sem fim")
            valor = texto[i + 1:j]
            if len(valor) > _MAX_TEXTO:
                _erro(linha, f"texto com mais de {_MAX_TEXTO} caracteres (grande demais para o nível 1)")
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
                if ch in "\n\r":
                    _erro(linha, "expressão regular sem fim")
                if not _visivel(ch):
                    _erro(linha, f"caractere não permitido em expressão regular (U+{ord(ch):04X})")
                if ch == "\\":
                    if j + 1 < n and not _visivel(texto[j + 1]):
                        _erro(linha, f"caractere não permitido em expressão regular (U+{ord(texto[j + 1]):04X})")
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
            regexes += 1
            if regexes > _MAX_REGEX:
                _erro(linha, f"mais de {_MAX_REGEX} expressões regulares no arquivo")
            conferir_regex(corpo, linha)   # A16-05
            out.append(("regex", corpo, linha))
            i = k
            continue
        maior = _maior_pontuador(texto, i)
        if maior is not None and maior not in PONTUACAO:
            _erro(linha, f"operador {maior} não permitido no nível 1 (o JavaScript lê {maior} como um símbolo só)")
        for p in PONTUACAO:
            if texto.startswith(p, i):
                if maior is not None and p != maior:      # defesa: o símbolo tomado é o que o JavaScript leria
                    _erro(linha, f"operador {maior} não permitido no nível 1 (o JavaScript lê {maior} como um símbolo só)")
                out.append(("pont", p, linha))
                i += len(p)
                break
        else:
            _erro(linha, f"caractere não permitido (U+{ord(c):04X})")
    return out


def _maior_pontuador(texto, i):
    """A25-01: o punctuator de várias letras mais longo do JavaScript que começa em i (ou None)."""
    for p in PONTUADORES_JS:
        if texto.startswith(p, i):
            if p == "?." and i + 2 < len(texto) and texto[i + 2] in "0123456789":
                continue
            return p
    return None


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
        self.prof_for = 0       # A16-05 (custo): profundidade de for na função atual
        self.com_for = set()    # funções que têm for
        self.chamadas_em_for = set()   # (quem chama, função local chamada) dentro de um for
        self.topo = False       # A17-02: declarando uma const no topo do módulo (roda na importação)
        self.faixas = []        # A20-01: (nome, primeiro símbolo, depois do último, linha) de cada função, na ordem do arquivo
        self.chamadas_lista = []   # A20-01: (quem chama, função local chamada), uma entrada por chamada escrita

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

    def nome_de_ligacao(self):
        """A26-OBS-01 (27ª etapa): nome que o código declara (função, parâmetro, const, variável do for) não pode ser
        palavra reservada do JavaScript do projeto (RESERVADAS_JS)."""
        x = self.nome_livre()
        if x[1] in RESERVADAS_JS:
            _erro(x[2], f"palavra reservada do JavaScript como nome ({x[1]})")
        return x

    def nome_novo(self):
        """A21-02 (22ª etapa): parâmetro, const ou variável do for não usa o nome de uma função do arquivo (a gramática
        resolve o nome como a função; o JavaScript usaria o valor)."""
        x = self.nome_de_ligacao()
        if x[1] in self.funcoes:
            _erro(x[2], f"nome {x[1]} já é de uma função do arquivo")
        # A22-01 (23ª etapa): dentro de uma função, cada nome local (parâmetro, const, variável do for) é declarado uma
        # vez só, mesmo em blocos diferentes (mais restrito que o JavaScript; o escopo da gramática é um por função)
        if not self.topo and x[1] in self.escopo:
            _erro(x[2], f"nome {x[1]} declarado mais de uma vez na função")
        return x

    # ---------------------------------------------------------------- programa
    def programa(self):
        # funções podem ser chamadas antes da declaração (hoisting): coleta os nomes primeiro
        for k in range(len(self.t) - 1):
            if self.t[k][:2] == ("nome", "function") and self.t[k + 1][0] == "nome":
                if self.t[k + 1][1] in self.funcoes:     # A21-02 (22ª etapa): cada função é declarada uma vez só
                    _erro(self.t[k + 1][2], f"função {self.t[k + 1][1]} declarada mais de uma vez")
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
                self.topo = True
                self.declaracao()
                self.topo = False
                globais_const.update(self.escopo)
            else:
                x = self.ver()
                _erro(x[2], f"declaração não permitida no topo ({x[1]})")
        return self.exportados

    def funcao(self, exportada, globais=None):
        inicio = self.i
        x0 = self.come("nome", "function")
        nome = self.nome_de_ligacao()[1]
        ini = self.i
        self.escopo = {}
        self.atual = nome
        self.come("pont", "(")
        if not self.eh("pont", ")"):
            while True:
                self.escopo[self.nome_novo()[1]] = "valor"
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
        self.faixas.append((nome, inicio, self.i, x0[2]))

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
            chaves = set()
            while not self.eh("pont", "}"):
                k = self.nome_livre()
                if k[1] in chaves:      # A23-01 (24ª etapa): chave de tipo objeto declarada uma vez só
                    _erro(k[2], f"chave {k[1]} repetida no tipo objeto")
                chaves.add(k[1])
                if self.eh("pont", "?"):
                    self.come("pont", "?")
                self.come("pont", ":")
                self.tipo()
                if self.eh("pont", ";") or self.eh("pont", ","):
                    self.i += 1
                elif not self.eh("pont", "}"):    # A24-02 (25ª etapa): membros separados por ; ou ,
                    _erro(self.ver()[2], "membro de tipo objeto sem separador (use ; ou , entre os membros)")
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

    _LITERAL_TOPO = {"num", "str", "regex"}

    def literal_de_topo(self, ini, fim):
        """A17-02 (18ª etapa): o que roda na importação do módulo é só dado literal. Uma const de topo só pode ser
        inicializada com número, texto, expressão regular literal, null, true, false, sinal de menos e listas deles
        (lista positiva): nada de chamada, acesso a membro, nome de outra const, operador ou objeto."""
        for k, (tp, v, linha) in enumerate(self.t[ini:fim]):
            if tp == "pont" and v == "-" and k > 0 and self.t[ini + k - 1][:2] not in (("pont", "["), ("pont", ",")):
                _erro(linha, "inicializador no topo do módulo com operador (-): o topo roda na importação")
            if tp in self._LITERAL_TOPO or (tp == "nome" and v in ("null", "true", "false")) or (tp == "pont" and v in ("[", "]", ",", "-")):
                continue
            _erro(linha, f"inicializador no topo do módulo que não é dado literal ({v}): o topo roda na importação")

    def custo(self):
        """A16-05 (custo do nível 1): sem cadeia de funções locais (uma função chamada por outra não chama funções
        locais) e sem função com for chamada dentro de for. Com a recursão já recusada, o número de execuções de cada
        instrução fica limitado pelo tamanho do arquivo vezes o tamanho de uma lista (até 16)."""
        chamam = {a for a, _b in self.chamadas}
        for a, b in sorted(self.chamadas):
            if b in chamam:
                return f"função local {b} chama outra função local e é chamada por {a} (custo multiplicado)"
        for a, b in sorted(self.chamadas_em_for):
            if b in self.com_for:
                return f"função {b}, que tem for, chamada dentro de for em {a} (custo multiplicado)"
        # A20-01 (21ª etapa): uma função com for não é chamada por outra função do arquivo (o trecho revisado, que tem o
        # único for permitido, roda uma vez por chamada vinda de fora)
        for a, b in sorted(self.chamadas):
            if b in self.com_for:
                return f"função {b}, que tem for, chamada por {a} (custo multiplicado)"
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
            x = self.nome_novo()
            nome = x[1]
            if self.topo and nome in self.escopo:    # A21-02: const de topo declarada uma vez só
                _erro(x[2], f"const {nome} declarada mais de uma vez no topo do módulo")
            if self.eh("pont", ":"):
                self.come("pont", ":")
                self.tipo()
            self.come("pont", "=")
            ini = self.i
            self.expr()
            if self.topo:
                self.literal_de_topo(ini, self.i)
            self.escopo[nome] = self.tipo_valor(ini, self.i)
            if not self.eh("pont", ","):
                break
            self.come("pont", ",")
        self.come("pont", ";")

    def corpo(self, de):
        """A23-01 (24ª etapa): o corpo de if, else ou for sem chaves é uma única instrução, e uma declaração const ali é
        erro de sintaxe no JavaScript; a gramática recusa (o resto — return, if, bloco — continua permitido)."""
        if self.eh("nome", "const"):
            _erro(self.ver()[2], f"declaração const como corpo de {de} sem chaves (use um bloco {{ }})")
        self.instrucao()

    def instrucao(self):
        if self.eh("nome", "const"):
            self.declaracao()
        elif self.eh("nome", "if"):
            self.come("nome", "if")
            self.come("pont", "(")
            self.expr()
            self.come("pont", ")")
            self.corpo("if")
            if self.eh("nome", "else"):
                self.come("nome", "else")
                self.corpo("else")
        elif self.eh("nome", "for"):
            x = self.come("nome", "for")
            if self.prof_for:
                _erro(x[2], "for dentro de for não permitido (custo multiplicado)")
            if self.atual is not None:
                self.com_for.add(self.atual)
            self.come("pont", "(")
            self.come("nome", "const")
            nome = self.nome_novo()[1]
            self.come("nome", "of")
            ini = self.i
            self.expr()
            self.come("pont", ")")
            fonte = self.t[ini:self.i - 1]
            self.escopo[nome] = "regex" if len(fonte) == 1 and fonte[0][0] == "nome" and self.escopo.get(fonte[0][1]) == "regexes" else "valor"
            self.prof_for += 1
            self.corpo("for")
            self.prof_for -= 1
        elif self.eh("nome", "return"):
            x = self.come("nome", "return")
            # A24-01 (25ª etapa): o JavaScript insere ";" numa quebra de linha logo depois de return (produção restrita),
            # e "return⏎ expr;" devolve undefined; a gramática, que descarta as quebras de linha, lia "return expr;".
            # A linha de cada símbolo já conta LF, CRLF e as quebras dentro de comentários de bloco.
            if self.ver()[2] != x[2]:
                _erro(self.ver()[2], "quebra de linha logo depois de return (o JavaScript encerraria o return ali e devolveria undefined)")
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
            if self.ver()[1] == "+":
                _erro(self.ver()[2], "operador + não permitido no nível 1 (concatenação pode multiplicar o tamanho do texto)")
            # A26-OBS-01 (27ª etapa): o TypeScript lê "a < T > (x)" como chamada genérica, e prefere ler "< … >" como
            # argumentos de tipo quando o ">" é seguido de "(" ou de quebra de linha; a gramática, que não tem genéricos,
            # lia duas comparações. Um ">" de comparação seguido de "(" ou de outra linha é recusado.
            if self.ver()[1] == ">" and (self.eh("pont", "(", 1) or self.ver(1)[2] != self.ver()[2]):
                _erro(self.ver()[2], "comparação com > seguida de ( ou de quebra de linha (o TypeScript lê < … > como argumentos de tipo)")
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
                    self.chamadas_lista.append((self.atual, x[1]))
                    if self.prof_for:
                        self.chamadas_em_for.add((self.atual, x[1]))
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
            x = self.come("pont", "[")
            elementos = 0
            if not self.eh("pont", "]"):
                while True:
                    self.expr()
                    elementos += 1
                    if elementos > _MAX_LISTA:
                        _erro(x[2], f"lista com mais de {_MAX_LISTA} elementos (custo multiplicado)")
                    if not self.eh("pont", ","):
                        break
                    self.come("pont", ",")
            self.come("pont", "]")
            return "valor"
        if self.eh("pont", "{"):
            self.objetos.append(self.i)
            self.come("pont", "{")
            chaves = set()
            while not self.eh("pont", "}"):
                k = self.come("nome")
                if k[1] in PALAVRAS:
                    _erro(k[2], f"chave não permitida ({k[1]})")
                if k[1] in chaves:      # A24-03 (25ª etapa): chave do objeto literal uma vez só
                    _erro(k[2], f"chave {k[1]} repetida no objeto literal")
                chaves.add(k[1])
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
    """Garantias funcionais de um arquivo da lista do nível 1 (politica.json, retornos_exigidos): cada trecho exigido
    precisa aparecer exatamente uma vez, token a token (tipo e valor), e TODO objeto literal do arquivo precisa estar
    dentro de um deles. A16-05 (17ª etapa): em geo.ts o trecho exigido é a função parseCoords inteira, da assinatura até
    o fim do for: o limite de tamanho do texto como primeira instrução, a extração (m[1] → latitude, m[2] → longitude),
    as expressões regulares, a conversão e a conferência de faixa. Nada pode ser inserido no meio; uma troca de campos,
    uma saturação ou um caso de borda exige mudar o trecho e vira nível 3 (revisão humana). Sem objeto literal fora
    dele, a função não tem como devolver um objeto que não passou pela conferência.

    Desde a 20ª/21ª etapa as garantias valem SEMPRE (A20-04): sem trecho revisado (lista vazia), as regras abaixo valem
    para o arquivo inteiro."""
    valores = [(tp, v) for tp, v, _ in toks]     # A16-05: tipo e valor (um texto "m" não substitui o nome m)
    cobertos = set()
    for ordem, trecho in enumerate(exigidos, 1):
        seq = [(tp, v) for tp, v, _ in tokens(trecho)]
        achados = [k for k in range(len(valores) - len(seq) + 1) if valores[k:k + len(seq)] == seq]
        if not achados:
            raise Recusa(f"garantia funcional ausente ou alterada (trecho exigido {ordem} de {len(exigidos)})")
        if len(achados) > 1:    # A20-02 (21ª etapa): o trecho revisado é único no arquivo
            raise Recusa(f"trecho exigido {ordem} de {len(exigidos)} repetido no arquivo ({len(achados)} vezes)")
        cobertos.update(range(achados[0], achados[0] + len(seq)))
    for k in parser.objetos:
        if k not in cobertos:
            _erro(toks[k][2], "objeto literal fora do retorno validado exigido")
    # Fora do trecho revisado (lista positiva por símbolo; a gramática já garante que métodos só são chamados
    # diretamente, nome.método(...), sem acesso calculado, alias, desestruturação ou optional chaining):
    #   A19-01/A19-02 (20ª etapa): nenhuma expressão regular nem match, test, toUpperCase, toLowerCase.
    #   A20-01 (21ª etapa): nenhum for (nada se repete), nenhum decodeURIComponent, nenhuma lista nem tipo de lista (uma
    #   lista convertida em texto, por decodeURIComponent, Number, Math ou uma busca, multiplica o tamanho do texto;
    #   "[" só como índice numérico literal de um valor), e includes, startsWith e endsWith só com um texto literal
    #   (até 200 caracteres) como argumento. Com isso nenhuma operação fora do trecho produz texto maior do que os
    #   operandos, e todo texto ali tem no máximo 2048 unidades (o limite de geo.ts) ou é um literal.
    for k, (tp, v, linha) in enumerate(toks):
        if k in cobertos:
            continue
        ant = toks[k - 1][:2] if k > 0 else None
        if tp == "regex":
            _erro(linha, "expressão regular fora do trecho revisado (o código novo do nível 1 não executa expressão regular)")
        if tp == "nome" and v in _SO_NO_TRECHO and ant == ("pont", "."):
            _erro(linha, f"{v} fora do trecho revisado (o código novo do nível 1 não executa expressão regular nem converte maiúsculas e minúsculas)")
        if tp == "nome" and v == "for":
            _erro(linha, "for fora do trecho revisado (o código novo do nível 1 não repete instruções)")
        if tp == "nome" and v == "decodeURIComponent":
            _erro(linha, "decodeURIComponent fora do trecho revisado (o código novo do nível 1 não decodifica nem converte listas em texto)")
        if tp == "pont" and v == "[":
            indice = (ant is not None and (ant[0] == "nome" and ant[1] not in PALAVRAS or ant in (("pont", ")"), ("pont", "]")))
                      and k + 2 < len(toks) and toks[k + 1][0] == "num" and toks[k + 2][:2] == ("pont", "]"))
            if not indice:
                _erro(linha, "lista fora do trecho revisado (o código novo do nível 1 não cria listas: uma lista convertida em texto multiplica o tamanho)")
        if tp == "nome" and v in _BUSCAS and ant == ("pont", "."):
            if not (k + 3 < len(toks) and toks[k + 1][:2] == ("pont", "(") and toks[k + 2][0] == "str" and toks[k + 3][:2] == ("pont", ")")):
                _erro(linha, f"{v} fora do trecho revisado só com um texto literal como argumento (limita o que cada busca processa)")
    # A20-01: orçamento por chamada. Sem for fora do trecho, sem recursão e sem cadeia de funções locais, cada símbolo
    # fora do trecho roda no máximo uma vez por execução da função em que está; uma chamada a uma função local executa
    # os símbolos dela. O total por chamada de cada função (os próprios mais os das funções chamadas, uma vez por
    # chamada escrita) fica em até _MAX_TOKENS.
    fora = {nome: sum(1 for k in range(ini, fim) if k not in cobertos) for nome, ini, fim, _ in parser.faixas}
    for nome, _ini, _fim, linha in parser.faixas:
        total = fora[nome] + sum(fora.get(b, 0) for a, b in parser.chamadas_lista if a == nome)
        if total > _MAX_TOKENS:
            _erro(linha, f"função {nome} executa {total} símbolos fora do trecho revisado por chamada (limite {_MAX_TOKENS}: custo multiplicado)")


def verificar(texto, exigidos=None):
    """(None, exportados) se o arquivo cabe na gramática; (motivo, {}) caso contrário. exigidos (A15-03): os
    retornos_exigidos do arquivo na lista do nível 1. A20-03/A20-04 (21ª etapa) e A21-03 (22ª etapa): garantias
    sempre aplicadas; argumento omitido ou None vale como lista vazia, como no TypeScript (o arquivo inteiro fica sob as regras de fora do trecho revisado) e
    qualquer outra coisa que não seja lista de textos é recusada."""
    try:
        if exigidos is None:
            exigidos = []
        if not isinstance(exigidos, list) or not all(isinstance(x, str) for x in exigidos):
            raise Recusa("retornos_exigidos inválido (precisa ser uma lista de textos)")
        if len(texto.encode("utf-8", "surrogatepass")) > _MAX_BYTES:
            raise Recusa(f"arquivo com mais de {_MAX_BYTES} bytes (UTF-8): grande demais para o nível 1")
        toks = tokens(texto)
        parser = _Parser(toks)
        exportados = parser.programa()
        ciclo = parser.ciclo()
        if ciclo:
            raise Recusa(f"recursão não permitida ({' → '.join(ciclo)})")
        motivo = parser.custo()
        if motivo:
            raise Recusa(motivo)
        garantias(parser, toks, exigidos)
        return None, exportados
    except Recusa as e:
        return str(e), {}
