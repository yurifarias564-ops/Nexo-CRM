"""PyYAML fixado para o mecanismo de segurança (auditoria 10, A10-09).

Antes, o pacote fixado (requisitos-ci.txt) só era instalado se `import yaml` falhasse: no runner o PyYAML do sistema
existia e era ele que lia os workflows, sem versão nem hash conferidos. Agora quem precisa de YAML chama carregar():

  - a roda (wheel) baixada pela CI (pip download --require-hashes, sem instalar nada no sistema) é procurada na pasta
    PASTA_PADRAO (ou em `pasta`); só vale um arquivo cujo sha256 está em requisitos-ci.txt;
  - a roda é COPIADA para uma pasta privada (0700) e o hash é conferido de novo NA CÓPIA, que é a que é importada
    (zipimport, só a parte em Python: a extensão em C não carrega de dentro do zip) — nada muda entre a conferência e
    o uso;
  - o caminho da cópia entra na frente de tudo: o PyYAML do sistema, um PYTHONPATH ou um `yaml` com outro nome de
    origem nunca ganham; um `yaml` já importado de outro lugar é recusado;
  - versão diferente da fixada, arquivo ausente, hash diferente, importação de outro caminho: ImportError (falha
    fechada, nunca o pacote do sistema como alternativa).

A pasta pode ser compartilhada: o conteúdo é conferido pelo hash antes do uso; um arquivo plantado só faz falhar.
"""
import atexit
import hashlib
import os
import re
import shutil
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
REQUISITOS = os.path.join(AQUI, "requisitos-ci.txt")
PASTA_PADRAO = "/tmp/nexo-pyyaml"
_MARCA = "_nexo_yaml_fixado"


def fixacao(caminho=REQUISITOS):
    """(versão, {sha256}) do PyYAML em requisitos-ci.txt."""
    texto = open(caminho, encoding="utf-8").read()
    m = re.search(r"^PyYAML==([0-9][0-9A-Za-z.]*)", texto, re.M)
    hashes = set(re.findall(r"--hash=sha256:([0-9a-f]{64})", texto))
    if not m or not hashes:
        raise ImportError("requisitos-ci.txt sem a versão ou os hashes do PyYAML")
    return m.group(1), hashes


def _sha256(caminho):
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def carregar(pasta=None):
    """O módulo yaml da versão fixada (conferido). ImportError em qualquer divergência."""
    ja = sys.modules.get("yaml")
    if ja is not None:
        if getattr(ja, _MARCA, False):
            return ja
        raise ImportError(f"yaml já importado de fora da roda fixada ({getattr(ja, '__file__', '?')}): recusado")
    versao, hashes = fixacao()
    pasta = pasta or PASTA_PADRAO
    try:
        nomes = sorted(n for n in os.listdir(pasta) if n.startswith(f"PyYAML-{versao}-") and n.endswith(".whl"))
    except OSError as e:
        raise ImportError(f"roda fixada do PyYAML ausente ({pasta}: {e.strerror})")
    origem = next((os.path.join(pasta, n) for n in nomes if os.path.isfile(os.path.join(pasta, n)) and not os.path.islink(os.path.join(pasta, n))
                   and _sha256(os.path.join(pasta, n)) in hashes), None)
    if not origem:
        raise ImportError(f"nenhuma roda do PyYAML {versao} com sha256 fixado em {pasta} ({len(nomes)} candidata(s))")
    privada = tempfile.mkdtemp(prefix="pyyaml-fixado-")
    os.chmod(privada, 0o700)
    atexit.register(shutil.rmtree, privada, True)
    copia = os.path.join(privada, os.path.basename(origem))
    shutil.copyfile(origem, copia)
    if _sha256(copia) not in hashes:
        raise ImportError("a cópia da roda do PyYAML não confere com o sha256 fixado")
    sys.path.insert(0, copia)
    try:
        import importlib
        importlib.invalidate_caches()
        import yaml  # noqa: E402
    finally:
        sys.path.remove(copia)
    if not os.path.abspath(getattr(yaml, "__file__", "")).startswith(copia + os.sep) or getattr(yaml, "__version__", "") != versao:
        sys.modules.pop("yaml", None)
        raise ImportError(f"yaml carregado de outro lugar ou versão diferente ({getattr(yaml, '__file__', '?')}, {getattr(yaml, '__version__', '?')})")
    setattr(yaml, _MARCA, True)
    return yaml
