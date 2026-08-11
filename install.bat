@echo off
REM ===========================================================================
REM  UNFLIP Book Downloader - instalador para Windows
REM
REM  O que ele faz, em ordem:
REM    1. procura um Python 3.10+ na maquina
REM    2. se nao achar, instala pelo winget
REM    3. confere se o tkinter veio junto (a GUI depende dele)
REM    4. cria a pasta venv\ com um ambiente isolado
REM    5. instala requests, Pillow e img2pdf dentro dessa venv
REM    6. avisa se o Node.js estiver faltando (o Passo 1 precisa dele)
REM    7. gera o start.bat, que abre a GUI usando a venv
REM
REM  Sem acentos de proposito: o console do Windows costuma exibir errado.
REM ===========================================================================

setlocal EnableDelayedExpansion
title UNFLIP Book Downloader - Instalacao
cd /d "%~dp0"

set "PY="
set "VENV=%~dp0venv"
set "ERROS=0"

echo.
echo ===========================================================
echo    UNFLIP Book Downloader - Instalacao
echo ===========================================================
echo.
echo Pasta do projeto: %~dp0
echo.

REM --------------------------------------------------------------- 1) PYTHON
echo [1/6] Procurando Python 3.10 ou superior...

REM o lancador "py" e' o jeito mais confiavel no Windows; "python" e' o plano B.
REM Testar a versao com o proprio Python evita comparar numero em batch, que e'
REM historicamente uma fonte de bugs.
for %%C in ("py -3" "python" "python3") do (
    if not defined PY (
        %%~C -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
        if !errorlevel! equ 0 set "PY=%%~C"
    )
)

if defined PY (
    for /f "tokens=*" %%V in ('!PY! -c "import sys;print(sys.version.split()[0])"') do set "VERSAO=%%V"
    echo       encontrado: !PY!  ^(versao !VERSAO!^)
) else (
    echo       nao encontrado. Tentando instalar pelo winget...
    echo.
    where winget >nul 2>&1
    if !errorlevel! neq 0 (
        echo   ---------------------------------------------------------
        echo    Nao foi possivel instalar automaticamente.
        echo.
        echo    Esta maquina nao tem o winget. Instale o Python na mao:
        echo      1. abra  https://www.python.org/downloads/
        echo      2. baixe a versao 3.12 ou superior
        echo      3. MARQUE a caixa "Add python.exe to PATH" no instalador
        echo      4. feche esta janela e rode o install.bat de novo
        echo   ---------------------------------------------------------
        start "" "https://www.python.org/downloads/"
        goto :fim_erro
    )

    winget install --id Python.Python.3.12 -e --source winget ^
        --accept-package-agreements --accept-source-agreements
    echo.

    REM o PATH da janela atual nao enxerga o que acabou de ser instalado
    for %%C in ("py -3" "python") do (
        if not defined PY (
            %%~C -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
            if !errorlevel! equ 0 set "PY=%%~C"
        )
    )

    if not defined PY (
        echo   ---------------------------------------------------------
        echo    O Python foi instalado, mas esta janela ainda nao o enxerga.
        echo    Isso e' normal: o PATH so' vale para janelas novas.
        echo.
        echo    FECHE esta janela e rode o install.bat de novo.
        echo   ---------------------------------------------------------
        goto :fim_erro
    )
    echo       instalado com sucesso.
)

REM -------------------------------------------------------------- 2) TKINTER
echo.
echo [2/6] Conferindo o tkinter ^(a interface grafica depende dele^)...
!PY! -c "import tkinter" >nul 2>&1
if !errorlevel! neq 0 (
    echo   ---------------------------------------------------------
    echo    Este Python nao tem tkinter.
    echo.
    echo    Costuma acontecer com o Python da Microsoft Store.
    echo    Instale o do site oficial, que ja vem com tkinter:
    echo      https://www.python.org/downloads/
    echo   ---------------------------------------------------------
    goto :fim_erro
)
echo       ok.

REM ----------------------------------------------------------------- 3) VENV
echo.
echo [3/6] Criando o ambiente isolado em venv\ ...
if exist "%VENV%\Scripts\python.exe" (
    echo       ja existe, reaproveitando.
) else (
    !PY! -m venv "%VENV%"
    if !errorlevel! neq 0 (
        echo   ERRO: nao consegui criar a venv.
        goto :fim_erro
    )
    echo       criado.
)

set "VPY=%VENV%\Scripts\python.exe"
if not exist "%VPY%" (
    echo   ERRO: a venv ficou incompleta ^(sem python.exe^).
    goto :fim_erro
)

REM --------------------------------------------------------- 4) DEPENDENCIAS
echo.
echo [4/6] Instalando as bibliotecas dentro da venv...
echo       ^(requests, Pillow, img2pdf - pode demorar um pouco^)
echo.
"%VPY%" -m pip install --upgrade pip --quiet --disable-pip-version-check
if not exist "%~dp0requirements.txt" (
    echo   ERRO: requirements.txt nao encontrado ao lado do install.bat.
    goto :fim_erro
)
"%VPY%" -m pip install -r "%~dp0requirements.txt" --disable-pip-version-check
if !errorlevel! neq 0 (
    echo.
    echo   ERRO: falha ao instalar as bibliotecas. Verifique sua internet.
    goto :fim_erro
)

echo.
echo       conferindo se tudo importa...
"%VPY%" -c "import requests, img2pdf; from PIL import Image; print('       requests', requests.__version__, '| img2pdf', img2pdf.__version__, '| Pillow', Image.__version__)"
if !errorlevel! neq 0 (
    echo   ERRO: as bibliotecas foram instaladas mas nao importam.
    goto :fim_erro
)

REM ----------------------------------------------------------------- 5) NODE
echo.
echo [5/6] Procurando o Node.js...
where node >nul 2>&1
if !errorlevel! neq 0 (
    echo.
    echo   *** ATENCAO ***
    echo   O Node.js nao foi encontrado.
    echo.
    echo   O decodificador do FlipHTML5 e' WebAssembly e roda em Node.
    echo   Sem ele o Passo 1 da GUI vai falhar ao ler a URL do livro.
    echo.
    echo   Instale em https://nodejs.org  ^(versao LTS^) e reabra o programa.
    echo   O resto da instalacao continua normalmente.
    echo.
    set "ERROS=1"
    start "" "https://nodejs.org/"
) else (
    for /f "tokens=*" %%V in ('node --version') do echo       encontrado: Node %%V
)

REM ------------------------------------------------------------- 6) START.BAT
echo.
echo [6/6] Gerando o start.bat...

REM %%~dp0 aqui vira %~dp0 no arquivo gerado: o start.bat resolve o proprio
REM caminho, entao a pasta do projeto pode ser movida ou renomeada a vontade.
> "%~dp0start.bat" echo @echo off
>>"%~dp0start.bat" echo REM Gerado pelo install.bat - abre a GUI usando a venv do projeto.
>>"%~dp0start.bat" echo title UNFLIP Book Downloader
>>"%~dp0start.bat" echo cd /d "%%~dp0"
>>"%~dp0start.bat" echo if not exist "%%~dp0venv\Scripts\python.exe" (
>>"%~dp0start.bat" echo     echo A pasta venv nao existe. Rode o install.bat primeiro.
>>"%~dp0start.bat" echo     pause
>>"%~dp0start.bat" echo     exit /b 1
>>"%~dp0start.bat" echo ^)
>>"%~dp0start.bat" echo "%%~dp0venv\Scripts\python.exe" "%%~dp0tools\unflip_gui.py"
>>"%~dp0start.bat" echo if errorlevel 1 pause

if not exist "%~dp0start.bat" (
    echo   ERRO: nao consegui gerar o start.bat.
    goto :fim_erro
)
echo       criado: %~dp0start.bat

echo.
echo ===========================================================
if "!ERROS!"=="1" (
    echo    INSTALACAO CONCLUIDA - COM UM AVISO
    echo.
    echo    Instale o Node.js antes de usar, veja a mensagem acima.
) else (
    echo    INSTALACAO CONCLUIDA
)
echo.
echo    Para abrir o programa: clique duas vezes em  start.bat
echo ===========================================================
echo.
pause
exit /b 0

:fim_erro
echo.
echo ===========================================================
echo    INSTALACAO INTERROMPIDA
echo    Resolva o problema indicado acima e rode de novo.
echo ===========================================================
echo.
pause
exit /b 1
