"""
montar_pdf.py - junta as imagens baixadas num unico PDF, em ordem numerica.

Por padrao NAO recomprime: cada pagina entra no PDF em Flate (lossless), pixel
por pixel igual ao WebP baixado. As imagens de origem ja sao lossy (vieram de um
PDF comprimido), entao recomprimir em JPEG somaria uma segunda geracao de perda.

    python montar_pdf.py downloads/<pasta>
    python montar_pdf.py downloads/<pasta> --jpeg 95      # menor, com perda
    python montar_pdf.py downloads/<pasta> -o saida.pdf

O nome do arquivo sai do metadado do livro (meta.title, via livro.json).

O miolo esta em monta_pdf(), que aceita callbacks de log e progresso para ser
reaproveitado pela interface grafica (unflip_gui.py).
"""

import argparse
import glob
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime

import nomes

try:
    import img2pdf
    from PIL import Image
except ImportError as e:
    sys.exit(f"falta dependencia ({e.name}): pip install img2pdf Pillow")

Image.MAX_IMAGE_PIXELS = None  # paginas grandes nao sao ataque de descompressao

# Niveis pre-definidos de compressao, do maior pro menor arquivo. "escala" reduz
# a resolucao da pagina (a fisica, em pt, se mantem igual: o DPI efetivo que cai).
NIVEIS_COMPRESSAO = {
    "original": {"jpeg": None, "escala": 1.0,  "rotulo": "Original / sem perda"},
    "alta":     {"jpeg": 85,   "escala": 1.0,  "rotulo": "Alta (JPEG 85)"},
    "media":    {"jpeg": 70,   "escala": 0.85, "rotulo": "Media (JPEG 70, 85% da resolucao)"},
    "leve":     {"jpeg": 55,   "escala": 0.6,  "rotulo": "Leve / web (JPEG 55, 60% da resolucao)"},
}


def numero_da(caminho: str) -> int:
    """Ordena por numero de verdade: 2_large vem antes de 10_large."""
    m = re.match(r"(\d+)", os.path.basename(caminho))
    return int(m.group(1)) if m else 10**9


def lista_imagens(pasta: str, tipo: str = "large") -> list[str]:
    return sorted(
        (p for p in glob.glob(os.path.join(pasta, "*"))
         if re.search(rf"\d+_{re.escape(tipo)}\.", os.path.basename(p))),
        key=numero_da,
    )


def carrega_meta(pasta: str, manifesto: str | None):
    """
    Devolve (titulo, largura_pt, altura_pt, origem) do manifesto, se houver.

    A ordem importa: o livro.json DENTRO da pasta de imagens vem primeiro porque
    e' o unico que com certeza descreve aquelas imagens. Os de fora (cwd e pasta
    pai) sao compartilhados e vao sendo sobrescritos a cada livro processado --
    usa-los primeiro faz o PDF de um livro sair com o titulo e o tamanho de
    pagina de outro.
    """
    candidatos = [manifesto] if manifesto else [
        os.path.join(pasta, "livro.json"),
        os.path.join(os.getcwd(), "livro.json"),
        os.path.join(os.path.dirname(pasta.rstrip("/\\")), "livro.json"),
    ]
    for c in candidatos:
        if c and os.path.exists(c):
            with open(c, encoding="utf-8") as f:
                d = json.load(f)
            pt = d.get("pagina_pt") or {}
            return d.get("titulo"), pt.get("largura"), pt.get("altura"), c
    return None, None, None, None


def confere_meta(pasta: str, titulo: str | None, origem: str | None) -> str | None:
    """
    Avisa quando o manifesto encontrado parece ser de outro livro: a pasta de
    imagens e' nomeada com o slug do titulo, entao os dois tem que casar.
    Devolve a mensagem de aviso, ou None se estiver tudo certo.
    """
    if not titulo or not origem:
        return None
    if os.path.dirname(os.path.abspath(origem)) == os.path.abspath(pasta):
        return None  # veio de dentro da propria pasta: confiavel
    nome = os.path.basename(os.path.abspath(pasta.rstrip("/\\"))).lower()
    esperado = nomes.slug(titulo, limite=40, padrao="")
    if esperado and not nome.startswith(esperado[:20]):
        return (f"o manifesto {os.path.basename(origem)} descreve '{titulo}', que "
                f"nao casa com a pasta '{os.path.basename(pasta)}'. Use -m para "
                f"apontar o livro.json certo.")
    return None


def nome_pdf(titulo: str, nivel: str | None = None, jpeg: int | None = None,
             limite: int = 80) -> str:
    """
    Nome do arquivo com o nivel de compressao embutido, para as versoes de um
    mesmo livro nao se sobrescreverem: 'meu-livro_alta.pdf', '..._original.pdf'.
    """
    if nivel:
        sufixo = nivel
    elif jpeg:
        sufixo = f"jpeg{jpeg}"          # --jpeg 85 avulso, sem nivel nomeado
    else:
        sufixo = "original"
    return f"{nomes.slug(titulo, limite=limite)}_{sufixo}.pdf"


def calcula_dpi(primeira_imagem: str, largura_pt: float | None) -> float:
    """
    O DPI define o tamanho da pagina no PDF. Derivado do manifesto, a pagina sai
    com as medidas originais do livro (aqui, 210x280 mm). O aspecto de cada
    imagem e' preservado porque cada pagina e' dimensionada pelos proprios pixels.
    """
    if largura_pt:
        with Image.open(primeira_imagem) as im:
            return im.width / (largura_pt / 72.0)
    return 200.0


def processa_pagina(caminho, jpeg=None, escala=1.0, destino=None):
    """
    Abre uma pagina, funde transparencia em branco, redimensiona (se escala != 1)
    e codifica em JPEG ou PNG.

    Se `destino` for um caminho, salva ali e devolve o tamanho em bytes do
    arquivo. Se `destino` for None, codifica em memoria e devolve o tamanho em
    bytes sem tocar o disco -- e' o que a estimativa de tamanho usa pra nao
    precisar escrever nada.
    """
    with Image.open(caminho) as im:
        im.load()
        if im.mode in ("RGBA", "LA", "P"):
            fundo = Image.new("RGB", im.size, "white")
            fundo.paste(im, mask=im.convert("RGBA").split()[-1])
            im = fundo
        elif im.mode not in ("RGB", "L"):
            im = im.convert("RGB")

        if escala and abs(escala - 1.0) > 1e-6:
            novo_tam = (max(1, round(im.width * escala)), max(1, round(im.height * escala)))
            im = im.resize(novo_tam, Image.Resampling.LANCZOS)

        parametros = (dict(format="JPEG", quality=jpeg, subsampling=0, optimize=True)
                      if jpeg else dict(format="PNG", compress_level=6))
        if destino:
            im.save(destino, **parametros)
            return os.path.getsize(destino)
        buf = io.BytesIO()
        im.save(buf, **parametros)
        return buf.getbuffer().nbytes


def indices_espalhados(total: int, qtd: int = 8) -> list[int]:
    """Devolve ate' `qtd` numeros de pagina (1-based) espalhados uniformemente
    em 1..total. Usado pra amostrar o livro inteiro sem baixar/comprimir tudo."""
    if total <= 0:
        return []
    qtd = min(qtd, total)
    if qtd <= 1:
        return [1]
    return sorted({round(1 + i * (total - 1) / (qtd - 1)) for i in range(qtd)})


def estima_tamanho(caminhos_amostra, nivel: str, total_paginas: int) -> int:
    """
    Estima o tamanho do PDF final por amostragem: comprime cada imagem de
    `caminhos_amostra` no `nivel` pedido, tira a media de bytes por pagina e
    extrapola para `total_paginas`. Devolve bytes estimados (0 se nao houver
    amostra).
    """
    if not caminhos_amostra:
        return 0
    cfg = NIVEIS_COMPRESSAO[nivel]
    total = sum(processa_pagina(p, jpeg=cfg["jpeg"], escala=cfg["escala"])
                for p in caminhos_amostra)
    media = total / len(caminhos_amostra)
    return round(media * total_paginas)


def monta_pdf(imagens, saida, titulo, dpi=200.0, jpeg=None, escala=1.0,
              log=None, progresso=None) -> dict:
    """
    Constroi o PDF. `log(msg, nivel)` e `progresso(feitos, total)` opcionais.

    `escala` reduz a resolucao de cada pagina (usado pelos niveis "media" e
    "leve" de NIVEIS_COMPRESSAO). O DPI passado pro layout do PDF e' ajustado
    na mesma proporcao (dpi * escala), entao a pagina sai com o mesmo tamanho
    fisico de sempre (ex: A4) -- so' a nitidez cai, nao o tamanho impresso.
    """
    fala = log or (lambda m, n="normal": None)
    inicio = time.time()

    tmp = tempfile.mkdtemp(prefix="pdf_paginas_")
    try:
        preparadas = []
        for i, p in enumerate(imagens, 1):
            destino = os.path.join(tmp, f"{i:05d}.{'jpg' if jpeg else 'png'}")
            processa_pagina(p, jpeg=jpeg, escala=escala, destino=destino)
            preparadas.append(destino)
            if progresso:
                progresso(i, len(imagens))
            if i % 25 == 0 or i == len(imagens):
                fala(f"Preparadas {i}/{len(imagens)} paginas", "normal")

        fala("Escrevendo o arquivo PDF...", "andamento")
        dpi_layout = dpi * escala
        pdf = img2pdf.convert(
            preparadas,
            layout_fun=img2pdf.get_fixed_dpi_layout_fun((dpi_layout, dpi_layout)),
            title=titulo,
            creationdate=datetime.now(),
        )
        os.makedirs(os.path.dirname(os.path.abspath(saida)), exist_ok=True)
        with open(saida, "wb") as f:
            f.write(pdf)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return {"saida": os.path.abspath(saida), "bytes": os.path.getsize(saida),
            "paginas": len(imagens), "segundos": time.time() - inicio}


def main():
    ap = argparse.ArgumentParser(description="Monta um PDF a partir das imagens baixadas.")
    ap.add_argument("pasta", help="pasta com as imagens (ex: downloads/<livro>_<data>)")
    ap.add_argument("-o", "--saida", help="caminho do PDF (padrao: <titulo>.pdf)")
    ap.add_argument("-m", "--manifesto", help="livro.json (para titulo e tamanho de pagina)")
    ap.add_argument("--jpeg", type=int, metavar="Q", nargs="?", const=95,
                    help="recomprime em JPEG qualidade Q (padrao 95). Menor, mas com perda")
    ap.add_argument("--dpi", type=float,
                    help="resolucao para calcular o tamanho da pagina (padrao: do manifesto, ou 200)")
    ap.add_argument("--tipo", default="large", help="sufixo dos arquivos (padrao: large)")
    ap.add_argument("--nivel", choices=list(NIVEIS_COMPRESSAO),
                    # "%%" pq o argparse faz '%'-format no texto de ajuda; "%" literal quebraria
                    help="nivel de compressao pre-definido (sobrepoe --jpeg): "
                         + ", ".join(f"{k} = {v['rotulo']}" for k, v in NIVEIS_COMPRESSAO.items())
                           .replace("%", "%%"))
    args = ap.parse_args()

    if not os.path.isdir(args.pasta):
        sys.exit(f"pasta nao encontrada: {args.pasta}")

    imagens = lista_imagens(args.pasta, args.tipo)
    if not imagens:
        sys.exit(f"nenhuma imagem '*_{args.tipo}.*' em {args.pasta}")

    numeros = [numero_da(p) for p in imagens]
    buracos = [n for n in range(numeros[0], numeros[-1] + 1) if n not in set(numeros)]
    if buracos:
        print(f"AVISO: faltam as paginas {buracos[:20]}"
              f"{'...' if len(buracos) > 20 else ''}", file=sys.stderr)

    titulo, larg_pt, alt_pt, origem_meta = carrega_meta(args.pasta, args.manifesto)
    aviso = confere_meta(args.pasta, titulo, origem_meta)
    if aviso:
        print(f"AVISO: {aviso}", file=sys.stderr)
    if titulo:
        print(f"titulo  : {titulo}  (de {os.path.basename(origem_meta)})", file=sys.stderr)
    else:
        titulo = os.path.basename(args.pasta.rstrip("/\\"))
        print(f"titulo  : {titulo}  (sem manifesto: usei o nome da pasta)", file=sys.stderr)

    # nome do arquivo em ASCII (seguro em qualquer sistema e no Git); o titulo
    # acentuado fica so' dentro do PDF, no metadado, onde pessoas o leem
    titulo_pdf = nomes.titulo_legivel(titulo)
    saida = args.saida or os.path.join(
        os.path.dirname(os.path.abspath(args.pasta.rstrip("/\\"))),
        nome_pdf(titulo, args.nivel, args.jpeg))
    dpi = args.dpi or calcula_dpi(imagens[0], larg_pt)

    if args.nivel:
        cfg = NIVEIS_COMPRESSAO[args.nivel]
        jpeg, escala = cfg["jpeg"], cfg["escala"]
        print(f"nivel   : {args.nivel} ({cfg['rotulo']})", file=sys.stderr)
    else:
        jpeg, escala = args.jpeg, 1.0

    print(f"paginas : {len(imagens)} ({numeros[0]}..{numeros[-1]})", file=sys.stderr)
    print(f"modo    : {'JPEG q=' + str(jpeg) if jpeg else 'lossless (Flate)'}"
          + (f", {escala:.0%} da resolucao" if escala != 1.0 else ""), file=sys.stderr)
    print(f"dpi     : {dpi:.1f}" + (f"  -> pagina {larg_pt:.1f}x{alt_pt:.1f} pt"
                                    if larg_pt else ""), file=sys.stderr)

    r = monta_pdf(imagens, saida, titulo_pdf, dpi, jpeg, escala,
                  log=lambda m, n="normal": print(f"  {m}", file=sys.stderr))

    origem = sum(os.path.getsize(p) for p in imagens)
    print(f"\nPDF: {r['saida']}", file=sys.stderr)
    print(f"{r['paginas']} paginas | {r['bytes']/1048576:.1f} MB "
          f"({r['bytes']/origem:.2f}x as imagens) | {r['segundos']:.1f}s", file=sys.stderr)


if __name__ == "__main__":
    main()
