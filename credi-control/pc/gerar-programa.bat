@echo off
chcp 65001 >nul
title Gerar o Credi Control (programa)
cd /d "%~dp0"
echo ================================================
echo  Gerando o Credi Control como programa (.exe)
echo ================================================
echo.
echo Passo 1 de 2: instalando o necessario (so na primeira vez)...
python -m pip install --upgrade pywebview pyinstaller
if errorlevel 1 (
  echo.
  echo ERRO: nao consegui instalar.
  echo Confira se o Python esta instalado e se a opcao
  echo "Add Python to PATH" foi marcada na instalacao dele.
  echo Depois feche esta janela e clique de novo neste arquivo.
  pause
  exit /b 1
)
echo.
echo Passo 2 de 2: criando o programa (pode demorar 1 ou 2 minutos)...
python -m PyInstaller --onefile --noconsole --name "Credi Control" --icon icone.ico --add-data "interface.html;." --add-data "icone.ico;." --add-data "icone.png;." credi_control_app.py
if errorlevel 1 (
  echo.
  echo ERRO ao gerar o programa. Tire uma foto desta tela e mande pro Muse.
  pause
  exit /b 1
)
echo.
echo ================================================
echo  PRONTO! O programa esta na pasta "dist":
echo.
echo     dist\Credi Control.exe
echo.
echo  Copie esse arquivo para a Area de Trabalho (ou
echo  passe pro computador do seu tio) e abra com dois
echo  cliques. Abre em janela propria, sem navegador.
echo.
echo  Os dados ficam no arquivo credi_control.db,
echo  criado ao lado do programa. Nao apague esse
echo  arquivo: e nele que ficam os emprestimos.
echo ================================================
echo.
pause
