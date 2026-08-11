"""
UNFLIP Book Downloader - interface grafica para o pipeline de extracao.

Passo 1: cola a URL do livro -> baixa o JSON e carrega os metadados.
Passo 2: so' habilita depois do passo 1 -> baixa as imagens e/ou monta o PDF.

Tudo que acontece e' registrado no terminal embutido, com cor por severidade.
O trabalho pesado roda em thread separada; a interface nunca congela.

    python unflip_gui.py
"""

import json
import os
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

AQUI = os.path.dirname(os.path.abspath(__file__))
if AQUI not in sys.path:
    sys.path.insert(0, AQUI)

import baixar_paginas
import fliphtml5_manifest
import montar_pdf
import nomes

PASTA_SAIDA = "downloads"

CORES = {
    "fundo_log": "#0c0c0c",
    "normal": "#b8b8b8",     # cinza
    "andamento": "#e6c84a",  # amarelo
    "ok": "#4ec94e",         # verde
    "erro": "#f2544b",       # vermelho
    "destaque": "#6fb7ff",   # azul, para caminhos de arquivo
}


class Unflip:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.fila = queue.Queue()
        self.dados = None          # manifesto carregado no passo 1
        self.trabalhando = False
        self._geracao_estimativa = 0  # invalida estimativas antigas quando o nivel muda de novo

        root.title("UNFLIP Book Downloader")
        root.geometry("1024x620")
        root.minsize(860, 560)

        self._monta_ui()
        self.root.after(50, self._drena_fila)

        self.log("Iniciando aplicacao...", "normal")
        self.log(f"Pasta de trabalho: {os.path.abspath(os.getcwd())}", "normal")
        self._checa_dependencias()

    # ------------------------------------------------------------------ UI --
    def _monta_ui(self):
        pad = {"padx": 8, "pady": 4}

        # ---------------------------------------------------------- passo 1 --
        self.frame1 = ttk.LabelFrame(self.root, text="  PASSO 1: URL & Metadados  ")
        self.frame1.pack(fill="x", padx=10, pady=(10, 4))

        linha = ttk.Frame(self.frame1)
        linha.pack(fill="x", **pad)
        ttk.Label(linha, text="URL do Livro:", width=14).pack(side="left")
        self.var_url = tk.StringVar()
        self.entrada_url = ttk.Entry(linha, textvariable=self.var_url)
        self.entrada_url.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.entrada_url.insert(0, "https://online.fliphtml5.com/")
        self.entrada_url.bind("<Return>", lambda e: self.baixar_json())
        self.btn_json = ttk.Button(linha, text="▶  Baixar JSON",
                                   command=self.baixar_json)
        self.btn_json.pack(side="left")

        ttk.Label(self.frame1, text="Metadados Carregados:",
                  foreground="#555").pack(anchor="w", padx=8)
        meta = ttk.Frame(self.frame1)
        meta.pack(fill="x", **pad)
        ttk.Label(meta, text="Titulo do Livro:", width=14).pack(side="left")
        self.var_titulo = tk.StringVar()
        e1 = ttk.Entry(meta, textvariable=self.var_titulo, state="readonly")
        e1.pack(side="left", fill="x", expand=True, padx=(0, 14))
        ttk.Label(meta, text="Numero de Paginas:").pack(side="left")
        self.var_paginas = tk.StringVar()
        ttk.Entry(meta, textvariable=self.var_paginas, state="readonly",
                  width=10).pack(side="left", padx=(6, 0))

        # ---------------------------------------------------------- passo 2 --
        self.frame2 = ttk.LabelFrame(self.root, text="  PASSO 2: Processamento  ")
        self.frame2.pack(fill="x", padx=10, pady=4)

        opc = ttk.Frame(self.frame2)
        opc.pack(fill="x", **pad)
        ttk.Label(opc, text="Opcoes:", width=14).pack(side="left")
        self.var_fotos = tk.BooleanVar(value=True)
        self.var_pdf = tk.BooleanVar(value=False)
        self.chk_fotos = ttk.Checkbutton(opc, text="Manter fotos salvas (extraidas)",
                                         variable=self.var_fotos,
                                         command=self._avalia_botao_processar)
        self.chk_fotos.pack(side="left", padx=(0, 24))
        self.chk_pdf = ttk.Checkbutton(opc, text="Gerar PDF final",
                                       variable=self.var_pdf,
                                       command=self._ao_mudar_pdf)
        self.chk_pdf.pack(side="left")

        # Pausa entre as requisicoes de imagem. 0 = sem espera (mais rapido).
        # Valores maiores aliviam o servidor quando se baixa muita coisa seguida.
        ttk.Label(opc, text="Pausa entre downloads (s):").pack(side="left", padx=(28, 6))
        self.var_pausa = tk.StringVar(value="0")
        self.entrada_pausa = ttk.Entry(opc, textvariable=self.var_pausa, width=7)
        self.entrada_pausa.pack(side="left")
        # aceita virgula ou ponto; revalida a cada tecla
        self.var_pausa.trace_add("write", lambda *_: self._avalia_botao_processar())

        # ------------------------------------------------ compressao do pdf --
        comp = ttk.Frame(self.frame2)
        comp.pack(fill="x", **pad)
        ttk.Label(comp, text="Compressao do PDF:", width=14).pack(side="left")
        self._rotulo_por_nivel = {chave: cfg["rotulo"]
                                  for chave, cfg in montar_pdf.NIVEIS_COMPRESSAO.items()}
        self._nivel_por_rotulo = {rotulo: chave
                                  for chave, rotulo in self._rotulo_por_nivel.items()}
        self.var_nivel_rotulo = tk.StringVar(value=self._rotulo_por_nivel["original"])
        self.combo_nivel = ttk.Combobox(comp, textvariable=self.var_nivel_rotulo,
                                        values=list(self._rotulo_por_nivel.values()),
                                        state="disabled", width=34)
        self.combo_nivel.pack(side="left")
        self.combo_nivel.bind("<<ComboboxSelected>>", lambda e: self._agenda_estimativa())
        self.var_estimativa = tk.StringVar(value="")
        ttk.Label(comp, textvariable=self.var_estimativa,
                  foreground="#555").pack(side="left", padx=(10, 0))

        acao = ttk.Frame(self.frame2)
        acao.pack(fill="x", **pad)
        self.btn_processar = ttk.Button(acao, text="Processar Livro",
                                        command=self.processar)
        self.btn_processar.pack(fill="x", padx=60)
        self.lbl_dica = ttk.Label(self.frame2, text="Aguardando download do JSON...",
                                  foreground="#777")
        self.lbl_dica.pack(pady=(0, 6))

        # --------------------------------------------------------- terminal --
        frame3 = ttk.LabelFrame(self.root, text="  LOG DE EXECUCAO (Terminal)  ")
        frame3.pack(fill="both", expand=True, padx=10, pady=4)
        caixa = ttk.Frame(frame3)
        caixa.pack(fill="both", expand=True, padx=6, pady=6)
        barra = ttk.Scrollbar(caixa)
        barra.pack(side="right", fill="y")
        self.terminal = tk.Text(caixa, bg=CORES["fundo_log"], fg=CORES["normal"],
                                font=("Consolas", 9), wrap="word", height=12,
                                yscrollcommand=barra.set, state="disabled",
                                relief="flat", padx=8, pady=6)
        self.terminal.pack(fill="both", expand=True)
        barra.config(command=self.terminal.yview)
        for nivel, cor in CORES.items():
            if nivel != "fundo_log":
                self.terminal.tag_config(nivel, foreground=cor)
        self.terminal.tag_config("hora", foreground="#6a6a6a")

        # ------------------------------------------------------- rodape ------
        rodape = ttk.Frame(self.root)
        rodape.pack(fill="x", padx=10, pady=(0, 8))
        self.var_status = tk.StringVar(value="Status: Aguardando Passo 1")
        ttk.Label(rodape, textvariable=self.var_status).pack(side="left")
        self.var_pct = tk.StringVar(value="0%")
        ttk.Label(rodape, textvariable=self.var_pct, width=6,
                  anchor="e").pack(side="right")
        self.barra = ttk.Progressbar(rodape, mode="determinate", maximum=100)
        self.barra.pack(side="right", fill="x", expand=True, padx=10)

        self._trava_passo2(True)

    # -------------------------------------------------------------- estado --
    def _trava_passo2(self, travado: bool):
        estado = "disabled" if travado else "normal"
        for w in (self.chk_fotos, self.chk_pdf, self.entrada_pausa):
            w.config(state=estado)
        self.btn_processar.config(state="disabled" if travado else "normal")
        if not travado:
            self._avalia_botao_processar()
        self._sincroniza_nivel_pdf()

    def _ao_mudar_pdf(self):
        self._avalia_botao_processar()
        self._sincroniza_nivel_pdf()

    def _sincroniza_nivel_pdf(self):
        """O seletor de compressao so' fica ativo com 'Gerar PDF final' marcado."""
        habilita = (not self.trabalhando) and self.dados is not None and self.var_pdf.get()
        self.combo_nivel.config(state="readonly" if habilita else "disabled")
        if habilita:
            self._agenda_estimativa()
        else:
            self.var_estimativa.set("")

    def _nivel_atual(self) -> str:
        return self._nivel_por_rotulo.get(self.var_nivel_rotulo.get(), "original")

    # ------------------------------------------------- estimativa de tamanho --
    def _agenda_estimativa(self):
        """Dispara o calculo da estimativa em background. Um contador de geracao
        garante que so' o resultado do nivel escolhido por ultimo atualiza a tela,
        mesmo se o usuario trocar de nivel varias vezes seguidas."""
        if self.dados is None or not self.var_pdf.get():
            return
        nivel = self._nivel_atual()
        self._geracao_estimativa += 1
        geracao = self._geracao_estimativa
        self.var_estimativa.set("calculando estimativa...")
        threading.Thread(target=self._worker_estimativa, args=(nivel, geracao),
                         daemon=True).start()

    def _worker_estimativa(self, nivel: str, geracao: int):
        try:
            dados = self.dados
            paginas, base, titulo = baixar_paginas.manifesto_de_dados(dados)
            total = dados.get("total_paginas") or len(paginas)
            indices = montar_pdf.indices_espalhados(total, 8)
            amostra_paginas = {n: paginas[n] for n in indices if n in paginas}
            if not amostra_paginas:
                raise RuntimeError("manifesto sem paginas para amostrar")

            self.log(f"Estimando tamanho do PDF (nivel: {nivel}, "
                     f"{len(amostra_paginas)} paginas de amostra)...", "normal")
            r = baixar_paginas.baixa_colecao(
                amostra_paginas, base, titulo, saida_base=PASTA_SAIDA, tipos=("large",),
                pad=True, workers=4, pausa=0, forcar=False, salvar_relatorio=False,
                log=lambda m, n="normal": None)  # amostra: nao poluir o terminal
            caminhos = [os.path.join(r["pasta"], it["arquivo"])
                       for it in r["itens"] if it["status"] in ("baixado", "pulado")]
            if not caminhos:
                raise RuntimeError("nao consegui baixar nenhuma pagina de amostra")

            estimado = montar_pdf.estima_tamanho(caminhos, nivel, total)
            self.fila.put(("estimativa", (geracao, estimado, len(caminhos))))
        except Exception as e:
            self.fila.put(("estimativa", (geracao, None, str(e))))

    def _recebe_estimativa(self, geracao: int, estimado, extra):
        if geracao != self._geracao_estimativa:
            return  # o usuario ja trocou de nivel de novo; essa resposta esta obsoleta
        if estimado is None:
            self.var_estimativa.set("estimativa indisponivel")
            self.log(f"Falha ao estimar tamanho do PDF: {extra}", "erro")
        else:
            mb = estimado / 1048576
            self.var_estimativa.set(f"~{mb:.0f} MB (estimado, {extra} amostras)")

    def _pausa_atual(self):
        """
        Le o campo de pausa. Aceita virgula ou ponto ('1,5' e '1.5' valem 1.5) e
        trata vazio como 0. Devolve None se o texto nao for um numero >= 0, para
        o chamador poder travar o botao em vez de estourar na hora de baixar.
        """
        txt = (self.var_pausa.get() or "").strip().replace(",", ".")
        if not txt:
            return 0.0
        try:
            valor = float(txt)
        except ValueError:
            return None
        return valor if valor >= 0 else None

    def _avalia_botao_processar(self):
        """O botao so' funciona com pelo menos uma opcao marcada e pausa valida."""
        if self.dados is None or self.trabalhando:
            return
        algum = self.var_fotos.get() or self.var_pdf.get()
        pausa = self._pausa_atual()

        self.btn_processar.config(state="normal" if (algum and pausa is not None)
                                  else "disabled")
        if not algum:
            self.lbl_dica.config(text="Marque ao menos uma opcao para continuar.",
                                 foreground="#b23")
        elif pausa is None:
            self.lbl_dica.config(
                text="Pausa invalida: use um numero maior ou igual a 0 (ex: 0, 1, 1.5).",
                foreground="#b23")
        else:
            partes = []
            if self.var_fotos.get():
                partes.append("manter fotos")
            if self.var_pdf.get():
                partes.append("gerar PDF")
            texto = "Pronto para processar: " + " + ".join(partes)
            if pausa:
                total = self.dados.get("total_paginas") or 0
                # a pausa e' por download, mas com 4 downloads em paralelo o
                # custo real no relogio e' aproximadamente 1/4 disso
                extra = pausa * total / 4
                texto += f"  |  pausa de {pausa:g}s (~+{extra:.0f}s no total)"
            else:
                texto += "  |  sem pausa"
            self.lbl_dica.config(text=texto, foreground="#2e7d32")

    def _checa_dependencias(self):
        if shutil.which("node"):
            self.log("Node.js encontrado (necessario para o decodificador WASM).", "ok")
        else:
            self.log("Node.js NAO encontrado no PATH. O Passo 1 vai falhar.", "erro")

    # ----------------------------------------------------------------- log --
    def log(self, msg: str, nivel: str = "normal"):
        """Thread-safe: qualquer thread pode chamar; a fila entrega na principal."""
        self.fila.put(("log", (msg, nivel)))

    def _progresso(self, feitos: int, total: int):
        self.fila.put(("progresso", (feitos, total)))

    def _status(self, texto: str):
        self.fila.put(("status", texto))

    def _drena_fila(self, reagendar: bool = True):
        try:
            while True:
                tipo, carga = self.fila.get_nowait()
                if tipo == "log":
                    self._escreve(*carga)
                elif tipo == "progresso":
                    feitos, total = carga
                    pct = (feitos / total * 100) if total else 0
                    self.barra["value"] = pct
                    self.var_pct.set(f"{pct:.0f}%")
                elif tipo == "status":
                    self.var_status.set(f"Status: {carga}")
                elif tipo == "fim":
                    self._finaliza(*carga)
                elif tipo == "estimativa":
                    self._recebe_estimativa(*carga)
        except queue.Empty:
            pass
        if reagendar:
            self.root.after(50, self._drena_fila)

    def _escreve(self, msg: str, nivel: str):
        marca = {"ok": " ✓", "erro": " ✗"}.get(nivel, "")
        self.terminal.config(state="normal")
        self.terminal.insert("end", f"[{time.strftime('%H:%M:%S')}] ", "hora")
        self.terminal.insert("end", f"{msg}{marca}\n", nivel)
        self.terminal.see("end")
        self.terminal.config(state="disabled")

    # ------------------------------------------------------------- passo 1 --
    def baixar_json(self):
        if self.trabalhando:
            return
        url = self.var_url.get().strip()
        if not url or url.rstrip("/") == "https://online.fliphtml5.com":
            self.log("Informe a URL do livro antes de continuar.", "erro")
            messagebox.showerror("URL vazia",
                                 "Cole a URL do livro.\n\n"
                                 "Exemplo: https://online.fliphtml5.com/XXXX/XXXX/")
            return

        self.trabalhando = True
        self.btn_json.config(state="disabled")
        self.entrada_url.config(state="disabled")
        self._trava_passo2(True)
        self.var_titulo.set("")
        self.var_paginas.set("")
        self.dados = None
        self._status("Baixando JSON...")
        self.log(f"URL recebida: {url}", "normal")
        self.log("Iniciando download do JSON...", "andamento")
        threading.Thread(target=self._worker_json, args=(url,), daemon=True).start()

    def _worker_json(self, url: str):
        try:
            t = time.time()
            dados = fliphtml5_manifest.extrai(
                url, verbose=False,
                log=lambda m: self.log(f"  {m}", "normal"))
            self.log(f"Download concluido com sucesso ({time.time()-t:.1f}s).", "ok")

            self.log("Extraindo metadados...", "andamento")
            titulo = dados.get("titulo") or "(sem titulo)"
            total = dados.get("total_paginas") or 0
            if not total:
                raise RuntimeError("o manifesto veio sem paginas")

            os.makedirs(PASTA_SAIDA, exist_ok=True)
            caminho = os.path.join(PASTA_SAIDA, "livro.json")
            with open(caminho, "w", encoding="utf-8") as f:
                json.dump(dados, f, ensure_ascii=False, indent=2)

            self.log(f"Titulo: {titulo}", "normal")
            self.log(f"Paginas: {total}", "normal")
            self.log(f"JSON salvo em: {os.path.abspath(caminho)}", "destaque")
            self.fila.put(("fim", ("json", True, dados, None)))
        except Exception as e:
            self.log(f"Erro ao carregar o livro: {e}", "erro")
            self.fila.put(("fim", ("json", False, None, str(e))))

    # ------------------------------------------------------------- passo 2 --
    def processar(self):
        if self.trabalhando or self.dados is None:
            return
        manter, pdf = self.var_fotos.get(), self.var_pdf.get()
        if not (manter or pdf):
            return

        pausa = self._pausa_atual()
        if pausa is None:
            self.log(f"Pausa invalida: {self.var_pausa.get()!r}. "
                     f"Use um numero maior ou igual a 0 (ex: 0, 1, 1.5).", "erro")
            messagebox.showerror("Pausa invalida",
                                 "O campo de pausa precisa de um numero maior ou "
                                 "igual a 0.\n\nExemplos validos: 0, 1, 1.5, 0,5")
            return

        nivel_pdf = self._nivel_atual()

        self.trabalhando = True
        self.btn_json.config(state="disabled")
        self.entrada_url.config(state="disabled")
        self._trava_passo2(True)
        self.barra["value"] = 0
        self.var_pct.set("0%")
        self.log(f"Iniciando processamento (Fotos: {'Sim' if manter else 'Nao'}, "
                 f"PDF: {'Sim' if pdf else 'Nao'}, Pausa: {pausa:g}s)...", "andamento")
        threading.Thread(target=self._worker_processa,
                         args=(manter, pdf, nivel_pdf, pausa), daemon=True).start()

    def _worker_processa(self, manter_fotos: bool, gerar_pdf: bool, nivel_pdf: str,
                         pausa: float):
        pasta = None
        try:
            dados = self.dados
            paginas, base, titulo = baixar_paginas.manifesto_de_dados(dados)

            # --------------------------------------------------- download --
            self._status("Baixando imagens...")
            self.log(f"Baixando {len(paginas)} paginas em alta resolucao "
                     f"(pausa de {pausa:g}s entre requisicoes)...", "andamento")
            r = baixar_paginas.baixa_colecao(
                paginas, base, titulo, saida_base=PASTA_SAIDA, tipos=("large",),
                pad=True, workers=4, pausa=pausa,
                log=self.log, progresso=self._progresso)
            pasta = r["pasta"]
            c = r["contagem"]
            self.log(f"Download: {c['baixado']} baixadas, {c['pulado']} ja existiam, "
                     f"{c['erro']} erros. {r['bytes']/1048576:.1f} MB em "
                     f"{r['segundos']:.1f}s", "ok" if not c["erro"] else "erro")

            if c["erro"]:
                falhas = [i for i in r["itens"] if i["status"] == "erro"]
                for i in falhas[:5]:
                    self.log(f"  Falha na pagina {i['pagina']}: {i['detalhe']}", "erro")
                raise RuntimeError(
                    f"{c['erro']} pagina(s) falharam. Processamento cancelado; "
                    f"as fotos baixadas foram mantidas em {pasta}")

            self.log(f"Fotos salvas em: {os.path.abspath(pasta)}", "destaque")

            # O manifesto vai junto das imagens. O livro.json de downloads/ e'
            # compartilhado e some a cada livro novo; a copia local garante que
            # essa pasta sempre saiba de que livro ela e', mesmo meses depois.
            manifesto_local = os.path.join(pasta, "livro.json")
            with open(manifesto_local, "w", encoding="utf-8") as f:
                json.dump(dados, f, ensure_ascii=False, indent=2)
            self.log(f"Manifesto copiado para a pasta do livro: "
                     f"{os.path.basename(manifesto_local)}", "normal")

            # -------------------------------------------------------- pdf --
            caminho_pdf = None
            if gerar_pdf:
                self._status("Gerando PDF...")
                self.barra["value"] = 0
                cfg = montar_pdf.NIVEIS_COMPRESSAO[nivel_pdf]
                self.log(f"Montando o PDF (nivel: {cfg['rotulo']})...", "andamento")
                imagens = montar_pdf.lista_imagens(pasta, "large")
                if not imagens:
                    raise RuntimeError(f"nenhuma imagem encontrada em {pasta}")
                pt = dados.get("pagina_pt") or {}
                dpi = montar_pdf.calcula_dpi(imagens[0], pt.get("largura"))
                self.log(f"Resolucao calculada: {dpi:.1f} dpi "
                         f"(pagina {pt.get('largura', 0):.1f}x{pt.get('altura', 0):.1f} pt)",
                         "normal")
                # arquivo em ASCII (seguro no Windows, Linux e Git); o titulo
                # acentuado vai no metadado interno do PDF, para leitura humana
                destino = os.path.join(PASTA_SAIDA,
                                       montar_pdf.nome_pdf(titulo, nivel_pdf))
                rp = montar_pdf.monta_pdf(imagens, destino,
                                          nomes.titulo_legivel(titulo), dpi,
                                          cfg["jpeg"], cfg["escala"],
                                          log=self.log, progresso=self._progresso)
                caminho_pdf = rp["saida"]
                self.log(f"PDF gerado: {rp['paginas']} paginas, "
                         f"{rp['bytes']/1048576:.1f} MB em {rp['segundos']:.1f}s", "ok")
                self.log(f"PDF salvo em: {caminho_pdf}", "destaque")

            # ------------------------------------------------ limpeza -----
            if not manter_fotos:
                self._status("Removendo fotos temporarias...")
                qtd = len(montar_pdf.lista_imagens(pasta, "large"))
                self.log(f"Opcao 'manter fotos' desmarcada: apagando {qtd} imagens "
                         f"de {os.path.abspath(pasta)}...", "andamento")
                shutil.rmtree(pasta, ignore_errors=True)
                if os.path.exists(pasta):
                    self.log(f"Nao consegui remover completamente {pasta}", "erro")
                else:
                    self.log("Pasta de imagens removida.", "ok")

            self.fila.put(("fim", ("processa", True,
                                   {"pasta": pasta if manter_fotos else None,
                                    "pdf": caminho_pdf}, None)))
        except Exception as e:
            self.log(f"Erro: {e}", "erro")
            self.log("Processamento cancelado devido a erro.", "erro")
            self.fila.put(("fim", ("processa", False, None, str(e))))

    # -------------------------------------------------------------- fim ----
    def _finaliza(self, etapa, sucesso, carga, erro):
        # roda na thread principal (vem do _drena_fila), entao mexe nos widgets
        # direto -- passar o status pela fila so' atrasaria o texto em 50ms.
        self.trabalhando = False
        self.btn_json.config(state="normal")
        self.entrada_url.config(state="normal")
        marca_status = lambda t: self.var_status.set(f"Status: {t}")

        if etapa == "json":
            if sucesso:
                self.dados = carga
                self.var_titulo.set(carga.get("titulo") or "")
                self.var_paginas.set(str(carga.get("total_paginas") or ""))
                self.frame1.config(text="  ✓ PASSO 1: URL & Metadados  ")
                self._trava_passo2(False)
                self.log("Passo 2 habilitado.", "ok")
                marca_status("Aguardando Passo 2")
            else:
                self.frame1.config(text="  PASSO 1: URL & Metadados  ")
                self._trava_passo2(True)
                self.lbl_dica.config(text="Aguardando download do JSON...",
                                     foreground="#777")
                marca_status("Falha no Passo 1")
                messagebox.showerror("Falha no Passo 1", f"Nao foi possivel carregar "
                                                         f"o livro.\n\n{erro}")
            return

        # etapa de processamento
        self._trava_passo2(False)
        if sucesso:
            self.barra["value"] = 100
            self.var_pct.set("100%")
            marca_status("Concluido")
            linhas = ["Processamento concluido com sucesso!", ""]
            if carga.get("pdf"):
                linhas.append(f"PDF: {carga['pdf']}")
            if carga.get("pasta"):
                linhas.append(f"Fotos: {os.path.abspath(carga['pasta'])}")
            if not carga.get("pasta"):
                linhas.append("As fotos temporarias foram removidas.")
            self.log("Tudo pronto.", "ok")
            messagebox.showinfo("UNFLIP - Concluido", "\n".join(linhas))
        else:
            marca_status("Falha no processamento")
            messagebox.showerror("Falha no processamento", erro)


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if os.name == "nt" else "clam")
    except tk.TclError:
        pass
    Unflip(root)
    root.mainloop()


if __name__ == "__main__":
    main()
