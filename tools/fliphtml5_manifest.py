"""
fliphtml5_manifest.py - extrai o manifesto de paginas de um flipbook FlipHTML5.

Voce da a URL do livro, ele devolve um JSON com o endereco da capa e de todas as
paginas (versao grande e miniatura). Nao abre navegador: baixa os dois arquivos
estaticos do proprio site (config.js e deString.js) e roda o decodificador WASM
oficial do FlipHTML5 em Node.

    python fliphtml5_manifest.py https://online.fliphtml5.com/lmajd/tbdc/
    python fliphtml5_manifest.py <url> -o livro.json
    python fliphtml5_manifest.py <url> -o livro.json --simples

Requisitos: Python + requests, e Node.js instalado (o decodificador e' WASM).

Formato padrao:
    {"capa": {...}, "paginas": {"1": {...}, "2": {...}}, ...}
Formato --simples (so' a URL grande de cada pagina):
    {"capa": "https://...", "1": "https://...", "2": "https://..."}

OBS: a pagina 1 E' a capa. As chaves "capa" e "1" apontam para o mesmo endereco,
e a numeracao 1..N corresponde ao #p=N da URL do flipbook.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urljoin, urlsplit

try:
    import requests
except ImportError:
    sys.exit("falta a dependencia: pip install requests")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")
DESTRING_FALLBACK = "https://static.fliphtml5.com/resourceFiles/html5_templates/js/deString.js"

# ---------------------------------------------------------------------------
# Decodificador em Node, embutido para o script ser um arquivo so'.
#
# O deString.js e' um modulo Emscripten single-file (o .wasm vem em base64
# dentro dele). Quatro armadilhas justificam cada linha estranha abaixo:
#   1. runInThisContext nao enxerga require/__dirname -> expomos antes
#   2. sob Node o Emscripten trata o data-URI do wasm como caminho de arquivo
#      (ENAMETOOLONG) -> passamos Module.wasmBinary ja decodificado
#   3. a promise da WebAssembly.instantiate assincrona nao segura o event loop
#      do Node, o processo morre antes de inicializar -> hook instantiateWasm,
#      que instancia de forma sincrona
#   4. este build NUNCA chama Module.onRuntimeInitialized; esperar por ele trava
#      para sempre -> a prova de vida e' calledRun + um malloc de teste
# ---------------------------------------------------------------------------
DECODER_JS = r"""
const fs = require("fs");
const vm = require("vm");

const [, , pConfig, pDestring, pOut] = process.argv;
const configJs = fs.readFileSync(pConfig, "utf8");
const destringJs = fs.readFileSync(pDestring, "utf8");

const m = configJs.match(/^\s*var\s+htmlConfig\s*=\s*([\s\S]*?);?\s*$/);
if (!m) throw new Error("nao achei 'var htmlConfig =' no config.js");
const htmlConfig = JSON.parse(m[1]);

const b64 = destringJs.match(
  /wasmBinaryFile\s*=\s*['"]data:application\/octet-stream;base64,([A-Za-z0-9+/=]+)['"]/
);
if (!b64) throw new Error("nao achei o wasm embutido no deString.js");
const wasmBinary = Buffer.from(b64[1], "base64");

globalThis.require = require;
globalThis.__dirname = __dirname;
globalThis.__filename = __filename;
globalThis.module = module;
globalThis.exports = exports;
globalThis.Module = {
  wasmBinary,
  locateFile: (p) => p,
  noExitRuntime: true,
  instantiateWasm: (imports, cb) => {
    const mod = new WebAssembly.Module(wasmBinary);
    const inst = new WebAssembly.Instance(mod, imports);
    cb(inst, mod);
    return inst.exports;
  },
  print: () => {},
  printErr: () => {},
};

vm.runInThisContext(destringJs, { filename: "deString.js" });

if (globalThis.calledRun !== true) throw new Error("runtime WASM nao inicializou");
const smoke = globalThis._malloc(8);
if (!smoke) throw new Error("malloc falhou: runtime WASM inutilizavel");
globalThis._free(smoke);

const { allocateUTF8, UTF8ToString, _DeString, _FreeMemory, _free,
        _DeConfig_Parse, _DeConfig_Get } = globalThis;

const decode = (s) => {
  const p = allocateUTF8(s);
  const q = _DeString(p);
  const out = UTF8ToString(q);
  _FreeMemory(q);
  _free(p);
  return out;
};

const keyIndex = _DeConfig_Parse(allocateUTF8(htmlConfig.bookConfig));
const getConfig = (k) => {
  const v = UTF8ToString(_DeConfig_Get(keyIndex, allocateUTF8(k)));
  return v === "undefined" ? undefined : v;
};
const createdTime = getConfig("CreatedTime") || "";
const qs = createdTime ? "?" + createdTime : "";

let paginas = htmlConfig.fliphtml5_pages;
if (typeof paginas === "string") {
  const bruto = decode(paginas);
  const fim = bruto.lastIndexOf("]");
  paginas = JSON.parse(fim > 0 ? bruto.substring(0, fim + 1) : bruto);
}

// o WASM devolve o manifesto CRU (n = array so' com o nome do arquivo).
// quem monta as URLs finais e' o book.min.js; replicamos aqui.
const pages = paginas.map((p, i) => {
  const nome = String(Array.isArray(p.n) ? p.n[0] : p.n).replace(/^.*\//, "");
  const thumb = String(p.t || "").replace(/\?.*$/, "");
  return {
    n: "files/large/" + nome + qs,
    t: thumb + qs,
    l: "files/large/" + (i + 1) + ".jpg" + qs,
    w: p.w,
    h: p.h,
  };
});

fs.writeFileSync(
  pOut,
  JSON.stringify({ meta: htmlConfig.meta, createdTime, pages }),
  "utf8"
);
"""


def normaliza_base(url: str) -> str:
    """
    Reduz qualquer forma de endereco a' pasta onde vive o leitor.

        https://online.fliphtml5.com/lmajd/tbdc/#p=1        -> .../lmajd/tbdc/
        https://fliphtml5.com/ahbvx/dymd/9_Free_Cont.../    -> online.../ahbvx/dymd/

    A pagina publica de um livro fica em fliphtml5.com/<conta>/<livro>/<titulo>/,
    mas o leitor (e o config.js) so' existem em online.fliphtml5.com/<conta>/<livro>/.
    Copiar a URL da barra do navegador daria 404 sem essa conversao.
    """
    partes = urlsplit(url.strip())
    if not partes.scheme:
        return normaliza_base("https://" + url.strip())

    host = partes.netloc.lower()
    caminho = partes.path or "/"
    if caminho.endswith(".html"):
        caminho = caminho.rsplit("/", 1)[0] + "/"

    # So' mexemos em dominios do proprio FlipHTML5: livros em dominio proprio
    # podem ter estrutura de caminho diferente e nao devem ser truncados.
    if host == "fliphtml5.com" or host.endswith(".fliphtml5.com"):
        trechos = [t for t in caminho.split("/") if t]
        if len(trechos) >= 2:
            host = "online.fliphtml5.com"
            caminho = f"/{trechos[0]}/{trechos[1]}/"

    if not caminho.endswith("/"):
        caminho += "/"
    return f"{partes.scheme}://{host}{caminho}"


def extrai(url_livro: str, verbose: bool = True, log=None) -> dict:
    """
    Levanta RuntimeError em caso de falha (nunca sys.exit: isso fecharia a GUI).
    `log(msg)` substitui a impressao em stderr quando fornecido.
    """
    if not shutil.which("node"):
        raise RuntimeError(
            "Node.js nao encontrado no PATH. O decodificador do FlipHTML5 e' "
            "WebAssembly e precisa do Node para rodar."
        )

    base = normaliza_base(url_livro)
    if log:
        fala = log
    elif verbose:
        fala = lambda m: print(m, file=sys.stderr)
    else:
        fala = lambda m: None
    fala(f"livro : {base}")

    sessao = requests.Session()
    sessao.headers.update({"User-Agent": UA, "Referer": base})

    def baixa(u: str) -> str:
        r = sessao.get(u, timeout=30)
        r.raise_for_status()
        return r.text

    html = baixa(base)
    # a URL do deString.js carrega um ?version que muda entre releases
    m = re.search(r'src=["\']([^"\']*deString\.js[^"\']*)["\']', html)
    url_destring = urljoin(base, m.group(1)) if m else DESTRING_FALLBACK
    url_config = urljoin(base, "javascript/config.js")

    tmp = tempfile.mkdtemp(prefix="fliphtml5_")
    try:
        caminhos = {}
        for nome, u in (("config.js", url_config), ("deString.js", url_destring)):
            p = os.path.join(tmp, nome)
            with open(p, "w", encoding="utf-8") as f:
                f.write(baixa(u))
            caminhos[nome] = p
            fala(f"baixado: {nome} ({os.path.getsize(p)} bytes)")

        p_js = os.path.join(tmp, "decoder.js")
        p_out = os.path.join(tmp, "out.json")
        with open(p_js, "w", encoding="utf-8") as f:
            f.write(DECODER_JS)

        r = subprocess.run(
            ["node", p_js, caminhos["config.js"], caminhos["deString.js"], p_out],
            capture_output=True, text=True,
            shell=os.name == "nt",  # no Windows o 'node' resolve via .cmd
        )
        if r.returncode != 0 or not os.path.exists(p_out):
            raise RuntimeError(
                f"decodificador falhou (exit {r.returncode}).\n{r.stderr.strip()}"
            )
        with open(p_out, encoding="utf-8") as f:
            bruto = json.load(f)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    meta = bruto.get("meta") or {}
    pages = bruto["pages"]
    absolutiza = lambda c: urljoin(base, str(c).lstrip("./"))

    paginas = {}
    for i, p in enumerate(pages, start=1):
        item = {"large": absolutiza(p["n"]), "thumb": absolutiza(p["t"])}
        if p.get("w") and p.get("h"):
            item["largura_pt"] = p["w"]
            item["altura_pt"] = p["h"]
        paginas[str(i)] = item

    esperado = meta.get("pageCount")
    if esperado and esperado != len(pages):
        fala(f"AVISO: manifesto diz {esperado} paginas, decodifiquei {len(pages)}")

    fala(f"ok    : {len(pages)} paginas")
    return {
        "url": base,
        "titulo": meta.get("title"),
        "total_paginas": len(pages),
        "created_time": bruto.get("createdTime"),
        "pagina_pt": {"largura": meta.get("pageWidth"), "altura": meta.get("pageHeight")},
        "capa": paginas["1"],          # a pagina 1 E' a capa
        "paginas": paginas,
    }


def para_simples(d: dict) -> dict:
    """{"capa": url, "1": url, "2": url, ...} - so' a versao grande."""
    saida = {"capa": d["capa"]["large"]}
    for num, p in d["paginas"].items():
        saida[num] = p["large"]
    return saida


def main():
    ap = argparse.ArgumentParser(
        description="Extrai o manifesto de paginas de um flipbook FlipHTML5.",
        epilog="exemplo: python fliphtml5_manifest.py https://online.fliphtml5.com/lmajd/tbdc/",
    )
    ap.add_argument("url", help="URL do flipbook")
    ap.add_argument("-o", "--out", help="arquivo JSON de saida (padrao: imprime na tela)")
    ap.add_argument("--simples", action="store_true",
                    help='formato achatado: {"capa": url, "1": url, "2": url, ...}')
    ap.add_argument("-q", "--quiet", action="store_true", help="sem mensagens de progresso")
    args = ap.parse_args()

    try:
        dados = extrai(args.url, verbose=not args.quiet)
    except requests.HTTPError as e:
        sys.exit(f"erro HTTP ao baixar: {e}")
    except Exception as e:
        sys.exit(f"erro: {e}")

    if args.simples:
        dados = para_simples(dados)
    texto = json.dumps(dados, ensure_ascii=False, indent=2)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(texto)
        if not args.quiet:
            print(f"gravado: {args.out}", file=sys.stderr)
    else:
        print(texto)


if __name__ == "__main__":
    main()
