"""
nomes.py - normalizacao de titulos para nomes de arquivo e pasta.

Sem dependencias externas, para poder ser usado por qualquer parte do projeto.

Dois problemas distintos sao tratados aqui:

1. Mojibake na origem. O titulo vem do metadado do flipbook, que por sua vez veio
   do nome do PDF que alguem subiu. Nao raro esse nome ja chega corrompido: os
   bytes UTF-8 de um acento foram lidos como latin-1 em algum passo anterior.
   Ex.: "Decouvertes" com acento combinante (bytes CC 81) vira 'Ì' + U+0081.

2. Acentuacao legitima. Mesmo com o titulo correto, nome de arquivo e pasta fica
   mais seguro em ASCII puro -- especialmente para versionar em Git, onde o
   mesmo nome pode normalizar diferente entre Windows, Linux e macOS.
"""

import re
import unicodedata

# Nomes reservados pelo Windows: nao podem virar arquivo nem pasta, com ou sem
# extensao. Um livro chamado "Aux" quebraria a gravacao sem esse desvio.
RESERVADOS_WINDOWS = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _tem_controle_c1(texto: str) -> bool:
    """C1 (U+0080-U+009F) nao ocorre em texto real: e' sinal de mojibake."""
    return any(0x80 <= ord(c) <= 0x9F for c in texto)


def repara_mojibake(texto: str) -> str:
    """
    Desfaz texto UTF-8 que foi decodificado como latin-1/cp1252.

    So' age quando ha' caractere de controle C1, que e' assinatura confiavel do
    problema -- assim texto acentuado legitimo ("Ubungen") passa intacto, sem
    risco de "consertar" o que estava certo.
    """
    if not texto or not _tem_controle_c1(texto):
        return texto
    for codec in ("latin-1", "cp1252"):
        try:
            curado = texto.encode(codec).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if not _tem_controle_c1(curado):
            return curado
    return texto


def sem_acentos(texto: str) -> str:
    """
    'Ubungen fur Anfanger' <- 'Übungen für Anfänger'.

    NFKD separa a letra do acento; descartamos as marcas combinantes e depois o
    que ainda nao for ASCII. Feito nessa ordem, 'ç' vira 'c' em vez de sumir.
    """
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return texto.encode("ascii", "ignore").decode("ascii")


def slug(texto: str, limite: int = 60, padrao: str = "flipbook") -> str:
    """
    Titulo -> nome seguro para arquivo/pasta: ASCII, minusculo, sem espacos.

        'Découvertes rando club 2022'  ->  'decouvertes-rando-club-2022'
    """
    texto = sem_acentos(repara_mojibake(texto or ""))
    texto = re.sub(r"[^\w\s-]", "", texto)          # fora pontuacao e simbolos
    texto = re.sub(r"[-\s]+", "-", texto.strip())   # espacos viram hifen
    texto = texto.strip("-_.").lower()[:limite].strip("-_.")
    if not texto:
        return padrao
    # "aux" viraria arquivo impossivel no Windows; "aux-livro" nao tem problema
    if texto.split(".")[0] in RESERVADOS_WINDOWS:
        texto = f"{texto}-livro"
    return texto


def titulo_legivel(texto: str) -> str:
    """
    Versao humana do titulo: conserta o mojibake mas PRESERVA a acentuacao.

    Serve para o que e' lido por pessoas (metadado do PDF, texto na tela), ao
    contrario do slug(), que e' para o sistema de arquivos.
    """
    texto = repara_mojibake(texto or "").strip()
    # recompoe letra+acento num unico caractere, para nao exibir 'e' + acento solto
    return unicodedata.normalize("NFC", texto)
