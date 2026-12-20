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
        self.escopo = set()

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
        globais_const = set()
        while not self.eh("fim"):
            if self.eh("nome", "export"):
                self.come("nome", "export")
                self.funcao(exportada=True)
            elif self.eh("nome", "function"):
                self.funcao(exportada=False)
            elif self.eh("nome", "const"):
                self.escopo = set(globais_const)
                self.declaracao()
                globais_const |= self.escopo
            else:
                x = self.ver()
                _erro(x[2], f"declaração não permitida no topo ({x[1]})")
        return self.exportados

    def funcao(self, exportada):
        self.come("nome", "function")
        nome = self.nome_livre()[1]
        ini = self.i
        self.escopo = set()
        self.come("pont", "(")
        if not self.eh("pont", ")"):
            while True:
                self.escopo.add(self.nome_livre()[1])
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
            self.expr()
            self.escopo.add(nome)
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
            self.expr()
            self.come("pont", ")")
            self.escopo.add(nome)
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
                if x[1] in METODOS:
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


def verificar(texto):
    """(None, exportados) se o arquivo cabe na gramática; (motivo, {}) caso contrário."""
    try:
        toks = tokens(texto)
        exportados = _Parser(toks).programa()
        return None, exportados
    except Recusa as e:
        return str(e), {}
