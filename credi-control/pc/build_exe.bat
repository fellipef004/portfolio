@echo off
chcp 65001 >nul
title Gerar o Credi Control.exe
echo ============================================
echo  Gerando o programa Credi Control (.exe)
echo ============================================
echo.
echo Instalando o PyInstaller (so na primeira vez)...
python -m pip install pyinstaller
if errorlevel 1 (
  echo.
  echo ERRO: nao consegui instalar. Confira se o Python esta instalado
  echo e se a opcao "Add Python to PATH" foi marcada na instalacao.
  pause
  exit /b 1
)
echo.
echo Criando o executavel...
python -m PyInstaller --onefile --noconsole --name "Credi Control" credi_control.py
if errorlevel 1 (
  echo.
  echo ERRO ao gerar o executavel.
  pause
  exit /b 1
)
echo.
echo PRONTO! O programa esta na pasta "dist", com o nome:
echo    dist\Credi Control.exe
echo.
echo Copie esse arquivo para onde quiser (Area de Trabalho, por exemplo)
echo e abra com dois cliques. Os dados ficam no arquivo credi_control.db
echo criado ao lado do programa.
echo.
pause
