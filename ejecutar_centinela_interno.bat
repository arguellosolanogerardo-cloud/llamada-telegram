@echo off
cd /d "E:\DEVELOPER\AI\FACTORY SOFTWARE\TESTING\bot_llamadas_telegram"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
echo [%date% %time%] === Iniciando ciclo CentinelaYouTube (oculto) === > "centinela_oculto.log"
"C:\Users\INGENIERO\AppData\Local\Programs\Python\Python314\python.exe" "centinela_youtube.py" >> "centinela_oculto.log" 2>&1
echo [%date% %time%] === Fin de ciclo (codigo %errorlevel%) === >> "centinela_oculto.log"
