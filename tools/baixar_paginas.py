"""
baixar_paginas.py - baixa as imagens listadas num manifesto do fliphtml5_manifest.py.

Le o JSON gerado antes, baixa a versao grande de cada pagina e salva numa pasta
com a data de hoje, nomeando pelo numero da pagina: 1_large.webp, 2_large.webp...

    python baixar_paginas.py livro.json
    python baixar_paginas.py livro.json --de 1 --ate 10
    python baixar_paginas.py livro.json --tipo ambos --pad
    python baixar_paginas.py livro.json --saida D:/meus_downloads

E' retomavel: rodar de novo pula o que ja baixou e valida o que esta em disco,
entao interromper no meio nao perde progresso.

O miolo esta em baixa_colecao(), que aceita callbacks de log e progresso para ser
reaproveitado pela interface grafica (unflip_gui.py).
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from threading import Lock
from urllib.parse import urljoin, urlsplit

import nomes

try:
    import requests
except ImportError:
    sys.exit("falta a dependencia: pip install requests")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

# assinaturas de arquivo, para detectar pagina de erro salva como se fosse imagem
ASSINATURAS = {
    b"RIFF": "webp",       # RIFF....WEBP
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG": "png",
    b"GIF8": "gif",
}


def eh_imagem(dados: bytes) -> bool:
    if len(dados) < 12:
        return False
    if dados[:4] == b"RIFF":
        return dados[8:12] == b"WEBP"
    return any(dados.startswith(a) for a in ASSINATURAS)


# reexportado por compatibilidade: a implementacao vive em nomes.py, usada
# tambem pelo montar_pdf.py e pela GUI
slug = nomes.slug


def carrega_manifesto(caminho: str) -> tuple[dict, str, str]:
    """Aceita o formato completo e o --simples. Devolve (paginas, base, titulo)."""
    with open(caminho, encoding="utf-8") as f:
        d = json.load(f)
    return manifesto_de_dados(d)


def manifesto_de_dados(d: dict) -> tuple[dict, str, str]:
    """Mesma leitura, mas a partir do dicionario ja carregado em memoria."""
    base = d.get("url") or ""
    titulo = d.get("titulo") or ""

    if isinstance(d.get("paginas"), dict):          # formato completo
        paginas = {}
        for num, item in d["paginas"].items():
            paginas[int(num)] = {"large": item.get("large"), "thumb": item.get("thumb")}
        return paginas, base, titulo

    # formato --simples: {"capa": url, "1": url, ...}. "capa" e' alias da 1.
    paginas = {}
    for chave, url in d.items():
        if chave.isdigit():
            paginas[int(chave)] = {"large": url, "thumb": None}
    if not paginas:
        raise ValueError("formato do JSON nao reconhecido "
                         "(esperava 'paginas' ou chaves numericas)")
    if not base:
        alguma = next(iter(paginas.values()))["large"]
        p = urlsplit(alguma)
        base = f"{p.scheme}://{p.netloc}{p.path.rsplit('/files/', 1)[0]}/"
    return paginas, base, titulo


def extensao(url: str) -> str:
    ext = os.path.splitext(urlsplit(url).path)[1]
    return ext if ext else ".webp"


def baixa_um(sessao, url, destino, tentativas, pausa, forcar) -> tuple[str, str]:
    """Devolve (status, detalhe). status: baixado | pulado | erro"""
    if not forcar and os.path.exists(destino) and os.path.getsize(destino) > 0:
        with open(destino, "rb") as f:
            if eh_imagem(f.read(16)):
                return "pulado", f"ja existe ({os.path.getsize(destino)} bytes)"

    erro = ""
    for tentativa in range(1, tentativas + 1):
        try:
            r = sessao.get(url, timeout=60)
            if r.status_code != 200:
                erro = f"HTTP {r.status_code}"
            elif not eh_imagem(r.content):
                erro = f"resposta nao e' imagem ({len(r.content)} bytes)"
            else:
                tmp = destino + ".parcial"
                with open(tmp, "wb") as f:
                    f.write(r.content)
                os.replace(tmp, destino)   # so' vira arquivo final se completou
                if pausa:
                    time.sleep(pausa)
                return "baixado", f"{len(r.content)} bytes"
        except requests.RequestException as e:
            erro = type(e).__name__
        if tentativa < tentativas:
            time.sleep(min(2 ** tentativa, 8))
    return "erro", erro


def baixa_colecao(paginas, base, titulo, saida_base="downloads", tipos=("large",),
                  de=1, ate=None, pad=False, workers=4, pausa=0.1, forcar=False,
                  salvar_relatorio=True, log=None, progresso=None) -> dict:
    """
    Baixa as paginas pedidas. `log(msg, nivel)` recebe o andamento e
    `progresso(feitos, total)` o avanco. Devolve dict com pasta/contagem/itens.

    `salvar_relatorio=False` pula a escrita do _relatorio.json -- usar quando a
    chamada e' so' uma amostra parcial (ex: estimativa de tamanho), pra nao
    sobrescrever o relatorio completo de um download anterior na mesma pasta.
    """
    fala = log or (lambda m, n="normal": None)

    ultima = ate or max(paginas)
    numeros = [n for n in sorted(paginas) if de <= n <= ultima]
    if not numeros:
        raise ValueError(f"nenhuma pagina no intervalo {de}..{ultima}")

    # a largura vem do TOTAL de paginas do livro, nao do intervalo pedido: senao
    # "--de 5 --ate 7" geraria 5_large e a rodada completa geraria 005_large.
    largura = len(str(max(paginas))) if pad else 0

    pasta = os.path.join(saida_base, f"{slug(titulo)}_{date.today():%Y-%m-%d}")
    os.makedirs(pasta, exist_ok=True)

    tarefas = []
    for n in numeros:
        for tipo in tipos:
            url = paginas[n].get(tipo)
            if not url:
                continue
            url = urljoin(base, url) if not url.startswith("http") else url
            nome = f"{str(n).zfill(largura)}_{tipo}{extensao(url)}"
            tarefas.append((n, tipo, url, os.path.join(pasta, nome), nome))

    fala(f"Pasta de destino: {os.path.abspath(pasta)}", "normal")
    fala(f"Baixando {len(tarefas)} arquivos (paginas {numeros[0]}..{numeros[-1]})",
         "andamento")

    sessao = requests.Session()
    sessao.headers.update({"User-Agent": UA, "Referer": base})
    trava = Lock()
    contagem = {"baixado": 0, "pulado": 0, "erro": 0}
    relatorio = []
    inicio = time.time()

    def trabalha(t):
        n, tipo, url, destino, nome = t
        status, detalhe = baixa_um(sessao, url, destino, 3, pausa, forcar)
        with trava:
            contagem[status] += 1
            feitos = sum(contagem.values())
            if progresso:
                progresso(feitos, len(tarefas))
            if status == "erro":
                fala(f"[{feitos}/{len(tarefas)}] FALHOU {nome}: {detalhe}", "erro")
            elif feitos % 10 == 0 or feitos == len(tarefas):
                fala(f"[{feitos}/{len(tarefas)}] {nome} ({detalhe})", "normal")
        return {"pagina": n, "tipo": tipo, "url": url,
                "arquivo": nome, "status": status, "detalhe": detalhe}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futuros = [pool.submit(trabalha, t) for t in tarefas]
        for fut in as_completed(futuros):
            relatorio.append(fut.result())

    relatorio.sort(key=lambda r: (r["pagina"], r["tipo"]))
    caminho_rel = None
    if salvar_relatorio:
        caminho_rel = os.path.join(pasta, "_relatorio.json")
        with open(caminho_rel, "w", encoding="utf-8") as f:
            json.dump({"livro": titulo, "base": base,
                       "quando": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "resumo": contagem, "itens": relatorio}, f,
                      ensure_ascii=False, indent=2)

    total_bytes = sum(os.path.getsize(os.path.join(pasta, f))
                      for f in os.listdir(pasta) if not f.endswith(".json"))
    return {"pasta": pasta, "contagem": contagem, "itens": relatorio,
            "bytes": total_bytes, "segundos": time.time() - inicio,
            "relatorio": caminho_rel, "total": len(tarefas)}


def main():
    ap = argparse.ArgumentParser(
        description="Baixa as imagens de um manifesto do fliphtml5_manifest.py.")
    ap.add_argument("manifesto", help="arquivo JSON gerado pelo fliphtml5_manifest.py")
    ap.add_argument("-s", "--saida", default="downloads",
                    help="pasta base (padrao: ./downloads)")
    ap.add_argument("--tipo", choices=["large", "thumb", "ambos"], default="large",
                    help="qual versao baixar (padrao: large)")
    ap.add_argument("--de", type=int, default=1, help="primeira pagina")
    ap.add_argument("--ate", type=int, help="ultima pagina (padrao: todas)")
    ap.add_argument("--pad", action="store_true",
                    help="zera a esquerda (001_large) para ordenar certo no explorador")
    ap.add_argument("--workers", type=int, default=4, help="downloads simultaneos (padrao: 4)")
    ap.add_argument("--pausa", type=float, default=0.1,
                    help="pausa em segundos apos cada download (padrao: 0.1)")
    ap.add_argument("--forcar", action="store_true", help="rebaixa o que ja existe")
    args = ap.parse_args()

    try:
        paginas, base, titulo = carrega_manifesto(args.manifesto)
    except (OSError, ValueError, json.JSONDecodeError) as e:
        sys.exit(f"erro ao ler o manifesto: {e}")

    print(f"livro   : {titulo or '(sem titulo)'}", file=sys.stderr)
    tipos = ("large", "thumb") if args.tipo == "ambos" else (args.tipo,)

    def fala(msg, nivel="normal"):
        print(msg, file=sys.stderr)

    try:
        r = baixa_colecao(paginas, base, titulo, args.saida, tipos, args.de, args.ate,
                          args.pad, args.workers, args.pausa, args.forcar, log=fala)
    except ValueError as e:
        sys.exit(str(e))

    # o manifesto vai junto das imagens: o de fora e' compartilhado e some no
    # proximo livro, entao a pasta precisa carregar o proprio (mesma logica da GUI)
    destino_meta = os.path.join(r["pasta"], "livro.json")
    if os.path.abspath(args.manifesto) != os.path.abspath(destino_meta):
        shutil.copyfile(args.manifesto, destino_meta)

    c = r["contagem"]
    print(f"\nbaixados {c['baixado']} | pulados {c['pulado']} | erros {c['erro']}",
          file=sys.stderr)
    print(f"{r['bytes']/1048576:.1f} MB em {r['segundos']:.1f}s -> {r['pasta']}",
          file=sys.stderr)
    print(f"relatorio: {r['relatorio']}", file=sys.stderr)

    falhas = [i for i in r["itens"] if i["status"] == "erro"]
    if falhas:
        print(f"\n{len(falhas)} falharam. Rode o mesmo comando de novo para "
              f"tentar so' elas:", file=sys.stderr)
        for i in falhas[:10]:
            print(f"  pagina {i['pagina']} ({i['tipo']}): {i['detalhe']}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
