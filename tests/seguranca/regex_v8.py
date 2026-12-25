"""A18-01/A18-02 (19ª etapa): regressão diferencial PERMANENTE das classes de expressão regular do nível 1.

Compara, para cada classe "[...]" de um corpus determinístico (sementes fixas, nada lido de fora do repositório):
  1. o analisador Python (gramatica_nivel1.modelo_classe): aceita com um conjunto modelado, ou recusa;
  2. o analisador TypeScript (politica.ts, analisarClasseRegex), pelo node e tsx do projeto;
  3. o V8 desse mesmo node: /^classe$/flags dá erro de sintaxe ou casa um conjunto real de caracteres.

Regras (tabela da 19ª etapa):
  - Python e TypeScript precisam dar a MESMA decisão, a mesma mensagem e o mesmo conjunto (senão: paridade);
  - aceita pelos dois e o V8 dá erro de sintaxe → falha (sintaxe);
  - aceita pelos dois e o conjunto ASCII real difere do modelado, ou o V8 casa algum caractere fora do ASCII que o
    modelo não prevê (_OUTRO) → falha (semântica). O modelo pode prever MAIS fora do ASCII (é conservador);
  - recusada pelos dois → recusa conservadora, permitida, qualquer que seja o V8.
O node roda num processo próprio, com memória e tempo limitados; tempo esgotado é falha, nunca aprovação. Só são
testados textos de UM caractere contra /^classe$/, então nenhuma expressão regular longa é executada.
"""
import hashlib
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

RAIZ = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(RAIZ, ".github", "ops"))
import gramatica_nivel1 as G  # noqa: E402

TEMPO_NODE = 600        # segundos para o lado TypeScript + V8 inteiro (o corpus leva poucos segundos)
MEMORIA_NODE_MB = 512

# casos mínimos dos achados (permanentes): A17-01, A18-01 e A18-02 e vizinhos
REGRESSOES = [
    "[]", "[^]", "[]a]", "[^]a]",                                   # A17-01
    "[\\--z]", "[!-\\/]", "[\\]-a]", "[A-\\]z]", "[\\$-/]",         # A18-01 (os padrões da 18ª auditoria)
    "[\\d-z]", "[a-\\d]", "[\\w-\\s]", "[\\--\\-]", "[\\.-\\/]",     # extremo inicial, final e os dois escapados
    "[a-\\$]", "[z-\\a]", "[b-a]", "[\\^-a]",                        # A18-02 (inválidas no V8) e invertidas
    "[\\-]", "[\\]]", "[\\-a]", "[a\\-]", "[a-]", "[-a]", "[--z]", "[a-b-c]", "[a-b--z]", "[^\\-a-z]",
    "[\\--]", "[a-z\\--]", "[\\[-\\]]", "[!-/]", "[0-9a-fA-F]", "[^,]", "[,;]", "[?&]", "[a-z\\d_]",
]

# alfabetos dos geradores: o da 18ª auditoria (semente 18) e um maior (semente 19)
ALFABETO_18 = ["a", "z", "A", "-", "]", "\\]", "\\-", "\\/", "\\\\", "^", "\\d", "\\w", "\\s", "\\D", "\\W", "\\S", "0", "9", "!", "/",
               "\\.", "_", "#", "\\^", "\\[", "[", "b", "\\b", "$", "\\$"]
ALFABETO_19 = ALFABETO_18 + ["Z", "~", " ", ",", ";", "?", "&", "@", "(", ")", "{", "}", "|", "*", "+", "'", "\"", "<", ">",
                             "\\(", "\\)", "\\{", "\\}", "\\|", "\\*", "\\+", "\\?", "\\!", "\\,", "\\=", "\\:", "\\@", "\\#", "\\&",
                             "\\%", "\\~", "\\'", "\\\"", "\\<", "\\>", "\\ ", "\\;", "--", "a-z", "0-9", "!-/", "z-a"]


def corpus():
    """Lista determinística de (classe, flags). Mesmo resultado em toda execução."""
    corpos = set()
    r18 = random.Random(18)               # mesmo gerador da 18ª auditoria (classes.py)
    for n in range(1, 5):
        for _ in range(4000):
            corpos.add(("^" if r18.random() < 0.3 else "") + "".join(r18.choice(ALFABETO_18) for _ in range(n)))
    for a, b in itertools.product(ALFABETO_19, repeat=2):   # exaustivo de 1 e 2 elementos
        corpos.update({a, a + b, "^" + a, "^" + a + b})
    r19 = random.Random(19)
    for _ in range(12000):
        n = r19.randint(3, 6)
        corpos.add(("^" if r19.random() < 0.3 else "") + "".join(r19.choice(ALFABETO_19) for _ in range(n)))
    classes = sorted({"[" + c + "]" for c in corpos} | set(REGRESSOES))
    casos = [(c, "") for c in classes] + [(c, "i") for c in classes if c in REGRESSOES or hash_estavel(c) % 4 == 0]
    return casos


def hash_estavel(t):
    return int(hashlib.sha256(t.encode("utf-8", "surrogatepass")).hexdigest()[:8], 16)


def comando_node():
    node = shutil.which("node")
    tsx = os.path.join(RAIZ, "node_modules", "tsx", "dist", "cli.mjs")
    if not node:
        return None, "node não encontrado no PATH (a regressão diferencial contra o V8 exige o node do projeto)"
    if not os.path.isfile(tsx):
        return None, f"tsx não encontrado em {tsx} (rode npm ci)"
    return [node, f"--max-old-space-size={MEMORIA_NODE_MB}", tsx, "--tsconfig", os.path.join(RAIZ, "tsconfig.json"),
            os.path.join(RAIZ, "tests", "seguranca", "regex_v8.ts")], None


def rodar():
    """{'casos', 'sha256_corpus', 'node', 'v8', 'aceitos', 'divergencias': [...], 'erro'}"""
    casos = corpus()
    sha = hashlib.sha256(json.dumps(casos).encode()).hexdigest()
    rel = {"casos": len(casos), "sha256_corpus": sha, "divergencias": [], "aceitos": 0, "erro": None}
    cmd, erro = comando_node()
    if erro:
        rel["erro"] = erro
        return rel
    pasta = tempfile.mkdtemp(prefix="regex-v8-")
    try:
        ent, sai = os.path.join(pasta, "casos.json"), os.path.join(pasta, "saida.json")
        with open(ent, "w") as f:
            json.dump([{"classe": c, "flags": fl} for c, fl in casos], f)
        try:
            r = subprocess.run([*cmd, ent, sai], cwd=RAIZ, capture_output=True, text=True, timeout=TEMPO_NODE)
        except subprocess.TimeoutExpired:
            rel["erro"] = f"tempo esgotado ({TEMPO_NODE} s) no lado TypeScript/V8: conta como falha"
            return rel
        if r.returncode != 0 or not os.path.isfile(sai):
            rel["erro"] = f"lado TypeScript/V8 falhou (rc={r.returncode}): {r.stderr[-400:]}"
            return rel
        dados = json.load(open(sai))
    finally:
        shutil.rmtree(pasta, ignore_errors=True)
    rel["node"], rel["v8"] = dados.get("node"), dados.get("v8")
    res = dados.get("resultados") or []
    if len(res) != len(casos):
        rel["erro"] = f"lado TypeScript/V8 devolveu {len(res)} resultados para {len(casos)} casos"
        return rel
    for (classe, flags), x in zip(casos, res):
        py = list(G.modelo_classe(classe, flags == "i"))
        ts = x["ts"]
        base = {"classe": classe, "flags": flags}
        if py != ts:
            rel["divergencias"].append({**base, "tipo": "paridade", "python": py, "typescript": ts})
            continue
        motivo, conj = py
        if motivo is not None:
            continue                       # recusa conservadora dos dois lados: permitida
        rel["aceitos"] += 1
        if x["v8"] is None:
            rel["divergencias"].append({**base, "tipo": "sintaxe", "v8": x["erro_v8"]})
            continue
        modelo, real = set(conj), set(x["v8"])
        faltam = sorted(c for c in real - modelo)
        sobram_ascii = sorted(c for c in modelo - real if c < G._ASCII)
        if faltam or sobram_ascii:
            rel["divergencias"].append({**base, "tipo": "semântica", "v8_casa_e_o_modelo_nao": faltam, "modelo_casa_e_o_v8_nao": sobram_ascii})
    return rel


if __name__ == "__main__":
    rel = rodar()
    print(json.dumps({k: v for k, v in rel.items() if k != "divergencias"}, ensure_ascii=False))
    for d in rel["divergencias"][:40]:
        print(json.dumps(d, ensure_ascii=False))
    sys.exit(1 if rel["erro"] or rel["divergencias"] else 0)
