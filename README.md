# UNFLIP Book Downloader

Baixa as páginas de um flipbook do FlipHTML5 em alta resolução e, se você quiser, junta tudo num PDF.

![Interface do UNFLIP Book Downloader](docs/screenshot.png)

Isto é um estudo: uma abordagem diferente da tradicional para o mesmo problema. Não pretendo manter o repositório ativo nem dar continuidade ao projeto — pegue o código e faça o que quiser com ele.

## Instalação (Windows)

Duplo clique em `install.bat`, depois em `start.bat`.

O instalador procura o Python 3.10+, instala pelo winget se não achar, cria a `venv/` e põe as bibliotecas lá dentro. O Python do sistema não é tocado.

### Node.js

Também é preciso ter o [Node.js](https://nodejs.org) instalado. O decodificador do FlipHTML5 é WebAssembly e roda nele; sem isso o Passo 1 falha.

Baixe a versão **LTS** em [nodejs.org](https://nodejs.org), rode o instalador e vá clicando em Next — as opções padrão servem, só não desmarque "Add to PATH". Depois feche e reabra o terminal (ou rode o `install.bat` de novo) para que o PATH atualize.

Para conferir se deu certo, abra o Prompt de Comando e digite `node --version`. Se aparecer algo como `v22.x.x`, está pronto. O `install.bat` também avisa se estiver faltando.

## Usando

Cola a URL do livro e clica em Baixar JSON. Título e número de páginas aparecem, o Passo 2 libera.

O endereço que funciona é o do leitor, no formato `https://online.fliphtml5.com/XXXX/XXXX/`. Se você pegou o link na página pública do livro, ele vem mais comprido, assim:

```
https://fliphtml5.com/ahbvx/dymd/9_Free_Content_Marketing_Examples...
                      ^^^^^^^^^^
```

Os dois códigos no começo do caminho (`ahbvx/dymd`) são o que importa — o resto é o título e pode ser ignorado. O programa faz essa conversão sozinho, então pode colar o link inteiro do jeito que veio. Se quiser montar na mão, fica `https://online.fliphtml5.com/ahbvx/dymd/`.

Também aceita com ou sem barra no fim, com `#p=42`, com `index.html` ou sem o `https://`.

No Passo 2 você marca se quer as imagens, o PDF, ou os dois. Marcando só o PDF, a pasta de imagens é apagada no fim.

As páginas saem em `downloads/<titulo>_<data>/` como `001_large.webp`, `002_large.webp`, na ordem do livro. O PDF vai para `downloads/`, com o tamanho de página do original. Tem um campo de pausa entre requisições, em segundos — começa em 0, aumente se for baixar vários livros seguidos.

## Por que não usa navegador

O jeito comum de raspar flipbook é subir Selenium ou Playwright, folhear página por página e capturar as imagens da tela.

Explorando um caminho alternativo, descobriu-se que o leitor já conhece o livro inteiro no primeiro carregamento — o `javascript/config.js` traz o hash de todas as páginas de uma vez, ofuscado, e o leitor apenas busca as imagens da página visível. O `deString.js` desfaz a ofuscação. Não é JavaScript comum, é C++ compilado para WebAssembly, com o `.wasm` embutido em base64. Ele roda sem DOM, então o UNFLIP baixa esses dois arquivos estáticos e chama o decodificador oficial do próprio FlipHTML5. 

Resultado identico ao que o navegador monta em memória. Ganha-se alguns segundos não utilizando um navegador. Dependencia doformato interno do fliphtml5, se mudarem o `config.js` ou o build do `deString.js`, o código precisa de ajuste.

## PDF

O padrão é sem perda. As imagens já vêm comprimidas do PDF original, então recodificar em JPEG somaria uma segunda geração de perda.

Se ficar grande demais, há quatro níveis. Medido num livro de 214 páginas em 1650×2200 (60 MB de WebP):

| Nível | Tamanho | Tempo |
|---|---|---|
| Original / sem perda | 353,2 MB | 66s |
| Alta (JPEG 85) | 77,5 MB | 24s |
| Média (JPEG 70, 85% da resolução) | 44,3 MB | 35s |
| Leve (JPEG 55, 60% da resolução) | 21,5 MB | 29s |

Segundo teste, com o material de marketing usado como exemplo aqui: 7 páginas em 1920×1080 (0,9 MB de WebP).

| Nível | Tamanho | Tempo |
|---|---|---|
| Original / sem perda | 5,76 MB | 1,5s |
| Alta (JPEG 85) | 1,47 MB | 0,8s |
| Média (JPEG 70, 85% da resolução) | 0,85 MB | 1,0s |
| Leve (JPEG 55, 60% da resolução) | 0,43 MB | 0,9s |

Esses quatro PDFs e as 7 imagens estão em `downloads/` neste repositório, se quiser conferir o resultado sem rodar nada.

Cada PDF sai nomeado pelo nível (`..._original.pdf`, `..._alta.pdf`), então dá para gerar as quatro versões do mesmo livro sem uma sobrescrever a outra.

A GUI estima o tamanho do seu livro antes de processar, amostrando páginas espalhadas.

## Detalhes que ajudam

O download é retomável — rodar de novo pula o que já baixou, e arquivo incompleto ou corrompido é detectado e baixado novamente. Nomes de arquivo são normalizados para ASCII, sem acento do metadado.

Os módulos em `tools/` também funcionam sozinhos:

```bash
python tools/fliphtml5_manifest.py https://online.fliphtml5.com/XXXX/XXXX/ -o livro.json
python tools/baixar_paginas.py livro.json --pad
python tools/montar_pdf.py downloads/<pasta> --jpeg 85
```

## Bibliotecas

São três dependências externas, instaladas na `venv/` pelo `install.bat`:

| Biblioteca | Para que serve aqui |
|---|---|
| [requests](https://pypi.org/project/requests/) | Todo o tráfego HTTP: baixa o `config.js`, o `deString.js` e as imagens das páginas. Mantém uma sessão só, com cabeçalhos de navegador. |
| [Pillow](https://pypi.org/project/Pillow/) | Abre as páginas em WebP, converte para o formato que o PDF aceita e redimensiona nos níveis de compressão. Também valida se o arquivo baixado é mesmo uma imagem. |
| [img2pdf](https://pypi.org/project/img2pdf/) | Monta o PDF embutindo as imagens sem recomprimir, e fixa o DPI para a página sair no tamanho físico do livro original. Puxa o `pikepdf` junto. |

O resto vem com o Python. Vale citar dois: **tkinter** faz toda a interface gráfica, e **concurrent.futures** cuida dos downloads paralelos.

O decodificador do FlipHTML5 não é biblioteca instalada. É o `deString.js` do próprio site, baixado na hora e executado em Node.

## Aviso

Isto automatiza o que o navegador já faria página por página; não quebra proteção, senha nem DRM. Ainda assim, boa parte dos flipbooks publicados é material comercial protegido. Uso pessoal é uma coisa, redistribuir é outra — a responsabilidade é de quem usa.
